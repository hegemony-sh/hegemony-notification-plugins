# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Decide which targets' integration jobs a change needs.

Reads the changed paths, one per line, on stdin and prints one ``<target>=true``
or ``<target>=false`` line per target, the format of ``$GITHUB_OUTPUT``. A
target's jobs run when the transport or preset it exercises, or its
integration test, changed, and every target's jobs run when something they all
use changed: the SDK, the core transports' registration, the shared contract
suite and receiver, the runner script, the workflow or the dependencies.
Anything else (documentation, unit tests) runs none.

Usage:
    git diff --name-only BASE HEAD | python3 scripts/integration_scope.py
    python3 scripts/integration_scope.py --all   # every target, e.g. nightly

Standard library only: the workflow runs it before installing anything.
"""

from __future__ import annotations

import sys

_CORE = "plugins/notification_core_transports/src/hegemony_notification_core_transports/"
# Everything a test through the shoutrrr binary depends on.
_SHOUTRRR = (f"{_CORE}shoutrrr.py", "scripts/install_shoutrrr.py")

# Target -> path prefixes whose change runs its jobs.
TARGETS: dict[str, tuple[str, ...]] = {
    "email": (
        f"{_CORE}email.py",
        "tests/integration/test_email_integration.py",
    ),
    "webhook": (
        f"{_CORE}outgoing_webhook.py",
        "plugins/notification_webhook_presets/",
        "tests/integration/test_webhook_integration.py",
    ),
    "shoutrrr": (
        *_SHOUTRRR,
        "plugins/notification_shoutrrr_presets/",
        "tests/integration/test_shoutrrr_integration.py",
    ),
    "ntfy": (*_SHOUTRRR, "tests/integration/test_ntfy_integration.py"),
    "gotify": (*_SHOUTRRR, "tests/integration/test_gotify_integration.py"),
    "mattermost": (*_SHOUTRRR, "tests/integration/test_mattermost_integration.py"),
}

# Paths every target's jobs depend on. A new target adds its jobs to the
# workflow, so its first pull request runs everything.
SHARED: tuple[str, ...] = (
    "packages/notification_sdk/",
    f"{_CORE}__init__.py",
    "plugins/notification_core_transports/pyproject.toml",
    "tests/integration/contract.py",
    "tests/integration/conftest.py",
    "tests/integration/receiver.py",
    "scripts/run_integration.py",
    "scripts/integration_scope.py",
    ".github/workflows/integration.yml",
    "pyproject.toml",
    "uv.lock",
)


def _matches(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in prefixes)


def scope(paths: list[str]) -> dict[str, bool]:
    """Which targets' integration jobs the changed ``paths`` need."""
    if any(_matches(path, SHARED) for path in paths):
        return dict.fromkeys(TARGETS, True)
    return {
        name: any(_matches(path, prefixes) for path in paths) for name, prefixes in TARGETS.items()
    }


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--all"]:
        result = dict.fromkeys(TARGETS, True)
    elif not argv:
        result = scope([line.strip() for line in sys.stdin if line.strip()])
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for name, needed in result.items():
        print(f"{name}={'true' if needed else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
