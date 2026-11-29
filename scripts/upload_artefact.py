"""Upload a local artefact directory to the artefact bucket.

python scripts/upload_artefact.py data/artefacts/<version> <version>
"""

import os
import sys

from boto3.s3.transfer import TransferConfig

sys.path.insert(0, os.path.dirname(__file__))
from buckets import client  # noqa: E402


def main() -> None:
    src, version = sys.argv[1], sys.argv[2]
    s3 = client()
    # Two parts in flight at a time keeps the store's memory use low.
    config = TransferConfig(max_concurrency=2, multipart_chunksize=16 * 1024 * 1024)
    for name in sorted(os.listdir(src)):
        s3.upload_file(os.path.join(src, name), "plumbline-artefacts", f"{version}/{name}", Config=config)
        print("uploaded", f"{version}/{name}")


if __name__ == "__main__":
    main()
