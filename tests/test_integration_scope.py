# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A pull request runs the integration jobs of the targets it can affect."""

from __future__ import annotations

import io

import pytest

from scripts.integration_scope import TARGETS, main, scope

NONE = dict.fromkeys(TARGETS, False)
ALL = dict.fromkeys(TARGETS, True)
CORE = "plugins/notification_core_transports/src/hegemony_notification_core_transports/"
SHOUTRRR_SERVERS = {"shoutrrr": True, "ntfy": True, "gotify": True, "mattermost": True}


@pytest.mark.parametrize(
    ("path", "targets"),
    [
        (f"{CORE}email.py", {"email": True}),
        ("tests/integration/test_email_integration.py", {"email": True}),
        (f"{CORE}outgoing_webhook.py", {"webhook": True}),
        ("plugins/notification_webhook_presets/src/x/presets.py", {"webhook": True}),
        ("plugins/notification_shoutrrr_presets/README.md", {"shoutrrr": True}),
        (f"{CORE}shoutrrr.py", SHOUTRRR_SERVERS),
        ("scripts/install_shoutrrr.py", SHOUTRRR_SERVERS),
        ("tests/integration/test_gotify_integration.py", {"gotify": True}),
        ("tests/integration/test_mattermost_integration.py", {"mattermost": True}),
    ],
)
def test_a_change_runs_only_the_targets_it_affects(path: str, targets: dict[str, bool]):
    assert scope([path]) == {**NONE, **targets}


@pytest.mark.parametrize(
    "path",
    [
        "packages/notification_sdk/src/hegemony_notification_sdk/services.py",
        f"{CORE}__init__.py",
        "plugins/notification_core_transports/pyproject.toml",
        "tests/integration/contract.py",
        "tests/integration/receiver.py",
        "scripts/run_integration.py",
        ".github/workflows/integration.yml",
        "uv.lock",
        "pyproject.toml",
    ],
)
def test_a_shared_change_runs_every_target(path: str):
    assert scope(["README.md", path]) == ALL


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "tests/test_core_transports.py",
        ".github/workflows/ci.yml",
        "plugins/notification_core_transports/README.md",
    ],
)
def test_anything_else_runs_nothing(path: str):
    assert scope([path]) == NONE


def test_main_prints_github_output_lines(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{CORE}email.py\n\n"))
    assert main([]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "email=true",
        "webhook=false",
        "shoutrrr=false",
        "ntfy=false",
        "gotify=false",
        "mattermost=false",
    ]


def test_all_runs_every_target(capsys):
    assert main(["--all"]) == 0
    assert all(line.endswith("=true") for line in capsys.readouterr().out.splitlines())
