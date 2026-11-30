"""Remove each correctness rule from the code, one at a time, and check that
a test fails.

    .venv/bin/python tests/rule_removal.py [--out docs/rule-removal.md]

Each removal is a text replacement applied in a scratch copy of the
repository. The script runs the unit tests against the copy and records
which tests fail. A removal that no test notices fails the script.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

REMOVALS = [
    (
        "1. Query and index must share a model fingerprint",
        "check_binding always reports a match",
        "plumbline/api.py",
        "        fp = self.embedder.fingerprint\n        if manifest.index_version",
        "        return None\n        fp = self.embedder.fingerprint\n        if manifest.index_version",
    ),
    (
        "2. A partial result is never marked complete",
        "missing shard keys are ignored when deciding completeness",
        "plumbline/search.py",
        "complete=not missing,",
        "complete=True,",
    ),
    (
        "2. A partial result is never marked complete",
        "the per-request count check is removed",
        "plumbline/search.py",
        "if self._count_each:",
        "if False:",
    ),
    (
        "2. A partial result is never marked complete",
        "the background count verification is ignored",
        "plumbline/search.py",
        "for key, reason in self._verifier.unverified().items():",
        "for key, reason in {}.items():",
    ),
    (
        "3. No promotion without recall and latency checks",
        "the recall gate passes every canary",
        "plumbline/checker.py",
        "    ok = (\n        not problems",
        "    ok = True or (\n        not problems",
    ),
    (
        "3. No promotion without recall and latency checks",
        "an index is registered whatever its probe recall",
        "plumbline/jobs.py",
        'return recall["n"] > 0 and recall["mean"] >= mean_min and recall["below_threshold"] == 0',
        "return True",
    ),
    (
        "3. No promotion without recall and latency checks",
        "the recall gate runs after promotion",
        "deploy/apps/plumbline/base/api.yaml",
        "        type: pre-rollout",
        "        type: post-rollout",
    ),
    (
        "3. No promotion without recall and latency checks",
        "the canary latency limit is raised to 10 s",
        "deploy/apps/plumbline/base/api.yaml",
        "          max: 150",
        "          max: 10000",
    ),
    (
        "2. A partial result is never marked complete",
        "the per-replica count check finds nothing",
        "plumbline/search.py",
        '                problems[r.shard_key] = f"replica: {r.points_count} != {expected} on {r.peer}"\n        return problems',
        '                problems[r.shard_key] = f"replica: {r.points_count} != {expected} on {r.peer}"\n        return {}',
    ),
    (
        "2. A partial result is never marked complete",
        "the load, restore and backup jobs skip the per-replica check",
        "plumbline/loader.py",
        "    if not peers:\n        return",
        "    if True:\n        return",
    ),
    (
        "2. A partial result is never marked complete",
        "the loader's count per shard key is not checked",
        "plumbline/loader.py",
        "        if n != manifest.shard_counts[key]:\n            raise RuntimeError",
        "        if False:\n            raise RuntimeError",
    ),
    (
        "3. No promotion without recall and latency checks",
        "an index that failed its probe recall is stored as ready",
        "plumbline/jobs.py",
        '        q.put_manifest(manifest, probe, status="failed")',
        '        q.put_manifest(manifest, probe, status="ready")',
    ),
    (
        "3. No promotion without recall and latency checks",
        "restore registers an index that fails the probe set",
        "plumbline/jobs.py",
        '    if not recall_ok(report.recall):\n        log.error("restored index fails the probe set',
        '    if False:\n        log.error("restored index fails the probe set',
    ),
    (
        "3. No promotion without recall and latency checks",
        "the gate accepts answers from two index versions",
        "plumbline/checker.py",
        "        and len(versions) == 1\n",
        "",
    ),
    (
        "3. No promotion without recall and latency checks",
        "recall is divided by the number of hits returned",
        "plumbline/recall.py",
        "    return hits / k",
        "    return hits / max(1, len(returned[:k]))",
    ),
    (
        "6. A backup counts only when it has been restored",
        "artefact and backup checksums are not checked",
        "plumbline/index.py",
        "    if checksums:",
        "    if False:",
    ),
    (
        "6. A backup counts only when it has been restored",
        "backup accepts an export shorter than the manifest",
        "plumbline/jobs.py",
        "            if len(rows) != manifest.shard_counts[key]:",
        "            if False:",
    ),
    (
        "4. Overload is refused with 429 and a retry time",
        "admission control is bypassed",
        "plumbline/api.py",
        "async with s.admission.slot():",
        "async with __import__('contextlib').nullcontext():",
    ),
    (
        "5. The status page shows gaps where the probe has no data",
        "hours with no probe runs are drawn as healthy",
        "probe/statuspage.py",
        '    if s is None:\n        return "gap"\n    if kind == "availability":',
        '    if s is None:\n        return "ok"\n    if kind == "availability":',
    ),
    (
        "6. A backup counts only when it has been restored",
        "restore verification records success whatever the recall",
        "plumbline/jobs.py",
        '        if ok:\n            values["plumbline_restore_last_success_timestamp_seconds"]',
        '        if True:\n            values["plumbline_restore_last_success_timestamp_seconds"]',
    ),
]


def copy_tree(dst: str) -> None:
    files = subprocess.run(["git", "-C", ROOT, "ls-files"], capture_output=True, text=True, check=True).stdout.split()
    for f in files:
        os.makedirs(os.path.join(dst, os.path.dirname(f)), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, f), os.path.join(dst, f))


def run_tests(cwd: str) -> tuple[int, list[str]]:
    env = dict(os.environ, PYTHONPATH=cwd, PYTHONDONTWRITEBYTECODE="1")
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=env,
    )
    failed = sorted(set(re.findall(r"^FAILED (\S+)", res.stdout, re.M)))
    return res.returncode, [f.split(" - ")[0] for f in failed]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="rules-")
    copy_tree(tmp)
    rc, failed = run_tests(tmp)
    if rc != 0:
        print("tests fail before any removal:", failed)
        return 1
    rows = []
    ok = True
    for rule, removal, path, old, new in REMOVALS:
        full = os.path.join(tmp, path)
        original = open(full).read()
        if original.count(old) != 1:
            print(f"cannot apply removal {removal!r}: text found {original.count(old)} times in {path}")
            return 1
        open(full, "w").write(original.replace(old, new))
        rc, failed = run_tests(tmp)
        open(full, "w").write(original)
        caught = rc != 0 and failed
        ok = ok and bool(caught)
        rows.append((rule, removal, path, failed))
        print(f"{'caught' if caught else 'MISSED'}: {removal}: {', '.join(failed) or 'no test failed'}", flush=True)
    shutil.rmtree(tmp)
    if args.out:
        lines = [
            "# Rule removal check",
            "",
            "Each correctness rule was removed from the code, one at a time, and the unit tests were run.",
            "Generated by `tests/rule_removal.py`.",
            "",
            "| Rule | Removal | File | Failing tests |",
            "|---|---|---|---|",
        ]
        for rule, removal, path, failed in rows:
            lines.append(f"| {rule} | {removal} | `{path}` | {'<br>'.join(f'`{f}`' for f in failed) or 'none'} |")
        os.makedirs(os.path.dirname(os.path.join(ROOT, args.out)), exist_ok=True)
        with open(os.path.join(ROOT, args.out), "w") as fh:
            fh.write("\n".join(lines) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
