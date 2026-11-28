"""Print the kind cluster config, with patches for hosts that need them.

- Hosts that still use cgroup v1: the kubelet is told to accept it.
- Hosts where no process may lower its OOM score (some sandboxes drop
  CAP_SYS_RESOURCE): containerd clamps the scores it sets.
"""

import os
import sys

import yaml


def can_lower_oom_score() -> bool:
    try:
        with open("/proc/self/oom_score_adj", "w") as fh:
            fh.write("-1")
        with open("/proc/self/oom_score_adj", "w") as fh:
            fh.write("0")
        return True
    except OSError:
        return False


def main() -> None:
    with open(sys.argv[1]) as fh:
        cfg = yaml.safe_load(fh)
    if not os.path.exists("/sys/fs/cgroup/cgroup.controllers"):
        print("host uses cgroup v1: allowing it in the kubelet", file=sys.stderr)
        cfg.setdefault("kubeadmConfigPatches", []).append("kind: KubeletConfiguration\nfailCgroupV1: false\n")
    if not can_lower_oom_score():
        print("host cannot lower OOM scores: clamping them in containerd", file=sys.stderr)
        cfg.setdefault("containerdConfigPatches", []).append(
            '[plugins."io.containerd.grpc.v1.cri"]\n  restrict_oom_score_adj = true\n'
        )
    yaml.safe_dump(cfg, sys.stdout, sort_keys=False)


if __name__ == "__main__":
    main()
