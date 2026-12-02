"""Property test on the local cluster: random sequences of faults.

    .venv/bin/python -m drills.property [--sequences 4] [--steps 3] [--seed 1]

Property: every answer with status 200 either meets the per-query recall
threshold against exact ground truth, or is marked degraded.

Faults, each applied to a random Qdrant peer and then healed:
- crash: the pod is deleted with no grace period;
- freeze: the Qdrant process is stopped with SIGSTOP, so it holds
  connections open and answers nothing;
- partition: packets to and from the pod are dropped on every node;
- disk full: the peer's data disk is filled.
Traffic at 8 requests a second runs through the gateway the whole time;
half of the requests allow degraded answers.
"""

from __future__ import annotations

import argparse
import random
import sys
import time

from drills.lib import (
    CLUSTER,
    AlertWatcher,
    Drill,
    Traffic,
    all_qdrant_ready,
    common_checks,
    kjson,
    kubectl,
    now,
    sh,
    wait_for,
)


def nodes() -> list[str]:
    return sh("kind", "get", "nodes", "--name", CLUSTER).split()


def pod_ip(pod: str) -> str:
    return kjson("-n", "plumbline", "get", "pod", pod)["status"]["podIP"]


def pod_node(pod: str) -> str:
    return kjson("-n", "plumbline", "get", "pod", pod)["spec"]["nodeName"]


class Fault:
    def __init__(self, kind: str, pod: str):
        self.kind = kind
        self.pod = pod
        self.node = pod_node(pod)
        self.ip = pod_ip(pod)

    def inject(self) -> None:
        if self.kind == "crash":
            kubectl("-n", "plumbline", "delete", "pod", self.pod, "--grace-period=0", "--force", "--wait=false")
        elif self.kind == "freeze":
            sh("docker", "exec", self.node, "pkill", "-STOP", "-x", "qdrant")
        elif self.kind == "partition":
            for n in nodes():
                for chain in ("FORWARD", "OUTPUT", "INPUT"):
                    sh("docker", "exec", n, "iptables", "-I", chain, "-d", self.ip, "-j", "DROP")
                    sh("docker", "exec", n, "iptables", "-I", chain, "-s", self.ip, "-j", "DROP")
        elif self.kind == "disk-full":
            sh(
                "docker",
                "exec",
                self.node,
                "sh",
                "-c",
                "fallocate -l $(df --output=avail -B1 /mnt/plumbline-qdrant | tail -1) /mnt/plumbline-qdrant/property-fill || true",
            )
            # fallocate can fail after taking the space, so df decides whether the disk is full.
            free = int(
                sh("docker", "exec", self.node, "df", "-B1", "--output=avail", "/mnt/plumbline-qdrant").split()[-1]
            )
            if free > 1 << 20:
                raise RuntimeError(f"disk on {self.node} not filled: {free} bytes free")

    def heal(self) -> None:
        if self.kind == "freeze":
            sh("docker", "exec", self.node, "pkill", "-CONT", "-x", "qdrant", check=False)
        elif self.kind == "partition":
            for n in nodes():
                for chain in ("FORWARD", "OUTPUT", "INPUT"):
                    sh("docker", "exec", n, "iptables", "-D", chain, "-d", self.ip, "-j", "DROP", check=False)
                    sh("docker", "exec", n, "iptables", "-D", chain, "-s", self.ip, "-j", "DROP", check=False)
        elif self.kind == "disk-full":
            sh("docker", "exec", self.node, "rm", "-f", "/mnt/plumbline-qdrant/property-fill", check=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sequences", type=int, default=4)
    ap.add_argument("--steps", type=int, default=3)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    d = Drill(
        "property",
        "Property test: random fault sequences",
        f"{args.sequences} sequences of {args.steps} faults, seed {args.seed}. Each step picks a fault (crash, freeze, "
        "partition or full disk) and a Qdrant peer at random, holds it for 45 to 75 seconds, heals it, and waits for "
        "every Qdrant pod to be ready. Some steps stack a second fault on another peer before healing the first, so two "
        "peers can be faulty at once. Traffic ran at 8 requests a second through the gateway; half allowed degraded "
        "answers. Property: every 200 answer meets the per-query recall threshold of 0.8 against exact ground truth, or "
        "is marked degraded.",
    )
    alerts = AlertWatcher().start()
    traffic = Traffic(rate=8, degraded_share=0.5, seed=args.seed).start()
    kinds = ["crash", "freeze", "partition", "disk-full"]
    applied: list[str] = []
    try:
        for seq in range(args.sequences):
            for step in range(args.steps):
                wait_for(all_qdrant_ready, 900, interval=5, what="qdrant ready before the step")
                pods = sorted(f"qdrant-{i}" for i in range(3))
                first = Fault(rng.choice(kinds), rng.choice(pods))
                faults = [first]
                first.inject()
                d.event(f"sequence {seq + 1} step {step + 1}: {first.kind} on {first.pod} ({first.node})")
                if rng.random() < 0.3:
                    other = Fault(
                        rng.choice(["crash", "freeze", "partition"]), rng.choice([p for p in pods if p != first.pod])
                    )
                    time.sleep(rng.uniform(10, 25))
                    other.inject()
                    faults.append(other)
                    d.event(f"sequence {seq + 1} step {step + 1}: also {other.kind} on {other.pod} ({other.node})")
                applied += [f.kind for f in faults]
                time.sleep(rng.uniform(45, 75))
                for f in faults:
                    f.heal()
                d.event(f"sequence {seq + 1} step {step + 1}: healed")
        wait_for(all_qdrant_ready, 900, interval=5, what="qdrant ready at the end")
        t_end = now()
        rec = None
        try:
            wait_for(lambda: traffic.recovered_at(t_end, 30) is not None, 600, interval=5, what="final recovery")
            rec = traffic.recovered_at(t_end, 30)
        except TimeoutError:
            pass
        d.check("service recovered after the last fault", rec is not None, "")
    finally:
        traffic.stop()
        alerts.stop()
    s = common_checks(d, traffic)
    d.metrics["faults applied"] = {k: applied.count(k) for k in kinds}
    d.metrics["traffic"] = s
    d.check(
        "the property held: no 200 answer was marked complete below the recall threshold",
        s["complete_below_threshold"] == 0,
        f"{s['complete_scored']} complete answers scored, {s['degraded']} degraded",
    )
    d.check(
        "faults produced degraded or refused answers (the test exercised the rule)",
        s["degraded"] > 0 or s["error_ratio"],
        "",
    )
    d.write(alerts)
    print("PASSED" if d.passed else "FAILED")
    return 0 if d.passed else 1


if __name__ == "__main__":
    sys.exit(main())
