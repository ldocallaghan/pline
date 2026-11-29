# Image scans

trivy v0.76.2, vulnerability database of 29 November 2026, images built from commit state of release 0.1.3.

| Image | Critical | High | Medium | Low | With a fixed version | CI gate (HIGH and CRITICAL with a fix, after `.trivyignore.yaml`) |
|---|---|---|---|---|---|---|
| plumbline-api:0.1.3-minilm-l6-v2 | 0 | 54 | 79 | 81 | 1 HIGH (libzstd1) | pass |
| plumbline-tools:0.1.3 | 0 | 54 | 79 | 81 | 1 HIGH (libzstd1) | pass |

Every finding is in a Debian 13 package of the base image. The Python packages installed by the service have none. Before pip and setuptools were removed from the images, they carried 5 HIGH findings (in pip's own copies of urllib3 and msgpack, and in setuptools).

The one finding with a listed fix, CVE-2026-124851 in libzstd1, is accepted until 31 December 2026 in `.trivyignore.yaml`: the fixed package was not yet in the Debian archive, and the build runs `apt-get upgrade`.

Re-run: `.tools/bin/trivy image --scanners vuln localhost:5001/plumbline-api:<tag>`.
