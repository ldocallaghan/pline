"""Upload a local artefact directory to the artefact bucket.

    python scripts/upload_artefact.py data/artefacts/<version> <version>
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from buckets import client  # noqa: E402


def main() -> None:
    src, version = sys.argv[1], sys.argv[2]
    s3 = client()
    for name in sorted(os.listdir(src)):
        s3.upload_file(os.path.join(src, name), "plumbline-artefacts", f"{version}/{name}")
        print("uploaded", f"{version}/{name}")


if __name__ == "__main__":
    main()
