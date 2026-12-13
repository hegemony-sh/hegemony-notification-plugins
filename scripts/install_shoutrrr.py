# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Install the shoutrrr CLI the worker image ships, for the integration tests.

Builds the pinned release from source with ``go install``, so the module and
its dependencies are checked against the Go checksum database, and puts the
binary in the given directory (default ``.bin/``). Add that directory to
``PATH`` before running a shoutrrr-based target:

    uv run python scripts/install_shoutrrr.py
    PATH="$PWD/.bin:$PATH" uv run python scripts/run_integration.py ntfy

Keep ``SHOUTRRR_VERSION`` equal to the ``SHOUTRRR_VERSION`` build argument of
the platform's ``deploy/compose/Dockerfile.worker``: the tests are worth most
against the binary users run.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHOUTRRR_VERSION = "0.17.0"
MODULE = "github.com/nicholas-fedor/shoutrrr/shoutrrr"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install the pinned shoutrrr CLI.")
    parser.add_argument("--bin-dir", type=Path, default=ROOT / ".bin")
    args = parser.parse_args(argv)
    go = shutil.which("go")
    if go is None:
        print("go is not on PATH: install Go (https://go.dev/dl/) first", file=sys.stderr)
        return 2
    bin_dir = args.bin_dir.resolve()
    bin_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [go, "install", f"{MODULE}@v{SHOUTRRR_VERSION}"],
        check=True,
        env={**os.environ, "GOBIN": str(bin_dir), "CGO_ENABLED": "0"},
    )
    print(f"Installed shoutrrr {SHOUTRRR_VERSION} to {bin_dir / 'shoutrrr'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
