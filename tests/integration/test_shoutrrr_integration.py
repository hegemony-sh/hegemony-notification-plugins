# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The shoutrrr transport and the Shoutrrr presets with the real ``shoutrrr`` binary.

The unit tests mock the subprocess; these run the binary the worker image
ships (``task shoutrrr:install`` puts the same release on ``PATH``):

- the transport sends through Shoutrrr's ``generic`` service to the recording
  receiver in ``tests/integration/receiver.py``, so the exact text the binary
  delivers, and how a failed delivery surfaces, are checked;
- every preset's URL, built from realistic (synthetic) credentials, is
  checked with ``shoutrrr verify``, which parses it with the service's own
  rules. The presets' services (Telegram, Discord, Slack, Pushover) are cloud
  only, so nothing is sent to them.

``scripts/run_integration.py shoutrrr`` sets ``HEGEMONY_IT_RECEIVER``; without
it, or without the binary, the module is skipped. The ntfy, Gotify and
Mattermost modules send through the same transport to real servers.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from collections.abc import Iterator
from typing import Any

import pytest

from tests.integration.contract import (
    SPECIAL_BODY,
    SPECIAL_TITLE,
    HostServices,
    NotificationTargetContract,
    PluginHost,
    Received,
)
from tests.integration.receiver import Receiver, running_receiver

SHOUTRRR = shutil.which("shoutrrr")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.environ.get("HEGEMONY_IT_RECEIVER") and SHOUTRRR),
        reason="needs the shoutrrr binary: run scripts/run_integration.py shoutrrr",
    ),
]


@pytest.fixture(scope="module")
def receiver() -> Iterator[Receiver]:
    with running_receiver() as receiver:
        yield receiver


@pytest.fixture
def host() -> PluginHost:
    return PluginHost()


def generic_url(receiver: Receiver, path: str) -> str:
    """Shoutrrr's generic webhook service, posting to the receiver over plain HTTP."""
    return f"generic://{receiver.base_url.removeprefix('http://')}{path}?disabletls=yes"


class GenericEndpoint:
    destination_type = "shoutrrr"

    def __init__(self, receiver: Receiver) -> None:
        self.receiver = receiver
        self.path, self.route = receiver.route()
        self.secrets = {"shoutrrr_url": generic_url(receiver, self.path)}

    def config(self) -> dict[str, Any]:
        return {"url_secret": "{{ secret('shoutrrr_url') }}"}

    def rejected_config(self) -> dict[str, Any] | None:
        return None

    def expected(self, title: str, body: str) -> Received:
        # The generic service's plain-text body has no title field: the transport
        # sends one message, the title, a blank line, then the body.
        return Received(title=None, text=f"{title}\n\n{body}")

    async def received(self, marker: str) -> list[Received]:
        return [
            Received(title=None, text=r.body.decode(), raw={"headers": r.headers})
            for r in self.route.requests
            if r.status == 200 and marker.encode() in r.body
        ]


class TestShoutrrrGeneric(NotificationTargetContract):
    @pytest.fixture
    def target(self, receiver: Receiver) -> GenericEndpoint:
        return GenericEndpoint(receiver)


async def test_message_is_plain_text(host: PluginHost, receiver: Receiver):
    target = GenericEndpoint(receiver)
    await host.send(
        "shoutrrr", target.config(), title=SPECIAL_TITLE, body=SPECIAL_BODY, secrets=target.secrets
    )
    [request] = target.route.requests
    assert request.method == "POST"
    assert request.header("Content-Type") == "text/plain"
    assert request.body.decode() == f"{SPECIAL_TITLE}\n\n{SPECIAL_BODY}"


async def test_json_template_escapes_the_message(host: PluginHost, receiver: Receiver):
    path, route = receiver.route()
    url = generic_url(receiver, path) + "&template=json"
    await host.send(
        "shoutrrr",
        {"url_secret": "{{ secret('u') }}"},
        title='a "b"',
        body="c\nd",
        secrets={"u": url},
    )
    [request] = route.requests
    assert request.header("Content-Type") == "application/json"
    # The JSON template has a title key: the title goes there, not into the message.
    assert json.loads(request.body) == {"message": "c\nd", "title": 'a "b"'}


async def test_failed_delivery_raises_with_shoutrrr_reason(host: PluginHost, receiver: Receiver):
    path, route = receiver.route(final=500)
    with pytest.raises(RuntimeError, match=r"Shoutrrr failed \(exit \d+\): .*500"):
        await host.send(
            "shoutrrr",
            {"url_secret": "{{ secret('u') }}"},
            title="T",
            body="B",
            secrets={"u": generic_url(receiver, path)},
        )
    assert [r.status for r in route.requests] == [500]


async def test_failure_does_not_reveal_the_url_secret(host: PluginHost):
    """Shoutrrr's error names the URL it posted to; the token in it must not leak."""
    token = "it-webhook-token-0123456789"
    with running_receiver() as gone:
        url = generic_url(gone, f"/hooks/{token}")
    # The receiver is closed: the connection is refused.
    with pytest.raises(RuntimeError) as info:
        await host.send(
            "shoutrrr", {"url_secret": "{{ secret('u') }}"}, title="T", body="B", secrets={"u": url}
        )
    assert "connection refused" in str(info.value)
    assert token not in str(info.value)


async def test_invalid_url_is_rejected_by_shoutrrr(host: PluginHost):
    with pytest.raises(RuntimeError, match="Shoutrrr failed"):
        await host.send(
            "shoutrrr",
            {"url_secret": "{{ secret('u') }}"},
            title="T",
            body="B",
            secrets={"u": "nosuchservice://example.com/x"},
        )


# --- presets: the URL each one builds is one Shoutrrr accepts ------------------------------

# Synthetic credentials in each service's real shape (lengths and alphabets),
# built so that no secret scanner mistakes them for real ones.
TELEGRAM_TOKEN = "100000001:" + "itTelegramToken" + "X" * 20
DISCORD_WEBHOOK_ID = "1" * 18
DISCORD_TOKEN = "it-discord-token-" + "x" * 51
SLACK_TOKEN = "T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX"
PUSHOVER_TOKEN = "itPushoverToken" + "0" * 15
PUSHOVER_USER = "itPushoverUser" + "0" * 16


async def _verify(url: str) -> dict[str, str]:
    """``shoutrrr verify``: the lines of the fields Shoutrrr parsed from ``url``, by name."""
    assert SHOUTRRR is not None
    process = await asyncio.create_subprocess_exec(
        SHOUTRRR,
        "verify",
        "--url",
        url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, (stdout + stderr).decode()
    # One line per field: its name, its value, then the field's description.
    return {line.split(" ", 1)[0]: line for line in stdout.decode().splitlines() if line}


async def _preset_url(host: PluginHost, preset: str, config: dict, secrets: dict) -> str:
    transport, built = host.resolve(preset, config)
    assert transport == "shoutrrr"
    resolved = await HostServices(secrets).resolve_secret_ref(
        built["url_secret"], source="integration-test"
    )
    assert resolved is not None
    return resolved


@pytest.mark.parametrize(
    ("preset", "config", "expected"),
    [
        (
            "telegram",
            {"token": "{{ secret('tg') }}", "chats": "-1001234567890,@it_channel"},
            {"Token": TELEGRAM_TOKEN, "Chats": "[ -1001234567890, @it_channel ]"},
        ),
        (
            "discord",
            {"token": "{{ secret('discord') }}", "webhook_id": DISCORD_WEBHOOK_ID},
            {"Token": DISCORD_TOKEN, "WebhookID": DISCORD_WEBHOOK_ID},
        ),
        ("slack", {"token": "{{ secret('slack') }}"}, {"Channel": "webhook"}),
        (
            "slack",
            {"token": "{{ secret('slack') }}", "botname": "hegemony"},
            {"BotName": "hegemony", "Channel": "webhook"},
        ),
        (
            "pushover",
            {"token": "{{ secret('pushover') }}", "user_key": PUSHOVER_USER},
            {"Token": PUSHOVER_TOKEN, "User": PUSHOVER_USER, "Devices": "[  ]"},
        ),
        (
            "pushover",
            {"token": "{{ secret('pushover') }}", "user_key": PUSHOVER_USER, "devices": "a,b"},
            {"Token": PUSHOVER_TOKEN, "User": PUSHOVER_USER, "Devices": "[ a, b ]"},
        ),
    ],
)
async def test_preset_url_is_valid_for_shoutrrr(
    host: PluginHost, preset: str, config: dict, expected: dict[str, str]
):
    secrets = {
        "tg": TELEGRAM_TOKEN,
        "discord": DISCORD_TOKEN,
        "slack": SLACK_TOKEN,
        "pushover": PUSHOVER_TOKEN,
    }
    fields = await _verify(await _preset_url(host, preset, config, secrets))
    for name, value in expected.items():
        assert re.match(rf"^{name}\s+{re.escape(value)}(\s|$)", fields[name]), fields[name]


def test_every_shoutrrr_preset_is_covered(host: PluginHost):
    shoutrrr_presets = {
        name for name, preset in host.presets.items() if preset.base_transport == "shoutrrr"
    }
    assert shoutrrr_presets == {"telegram", "discord", "slack", "pushover"}
