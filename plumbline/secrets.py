"""Read secrets from mounted files.

A setting NAME is read from the file named by NAME_FILE when that is set,
otherwise from the NAME environment variable. The manifests mount secrets
as files, so their values do not sit in the process environment.
"""

from __future__ import annotations

import os


def read_secret(name: str) -> str | None:
    path = os.environ.get(name + "_FILE")
    if path:
        with open(path) as fh:
            return fh.read().strip() or None
    return os.environ.get(name) or None
