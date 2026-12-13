# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The shoutrrr transport against a real ntfy server.

Sends through the ``shoutrrr`` binary's ``ntfy://`` service and reads each
message back from ntfy's JSON API (title, message, priority, tags). The server
has access control on and nothing open to anonymous users, so every message
the tests read was published with the account in the URL.
``scripts/run_integration.py ntfy`` starts the server and sets the variables
below; without them the module is skipped.

- ``HEGEMONY_IT_NTFY_HTTP``: the server's address (plain HTTP, loopback)
- ``HEGEMONY_IT_NTFY_USER`` / ``HEGEMONY_IT_NTFY_PASSWORD``: its account
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from typing import Any
from urllib.parse import quote

import httpx
import pytest

from tests.integration.contract import (
    NotificationTargetContract,
    PluginHost,
    Received,
    new_marker,
    wait_for,
)

ADDRESS = os.environ.get("HEGEMONY_IT_NTFY_HTTP", "")
USER = os.environ.get("HEGEMONY_IT_NTFY_USER", "")
PASSWORD = os.environ.get("HEGEMONY_IT_NTFY_PASSWORD", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (ADDRESS and USER and shutil.which("shoutrrr")),
        reason="needs ntfy and the shoutrrr binary: run scripts/run_integration.py ntfy",
    ),
]


def ntfy_url(topic: str, *, password: str = PASSWORD, query: str = "") -> str:
    url = f"ntfy://{USER}:{quote(password, safe='')}@{ADDRESS}/{topic}?scheme=http"
    return url + (f"&{query}" if query else "")


async def messages(topic: str) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(trust_env=False, auth=(USER, PASSWORD)) as client:
        response = await client.get(f"http://{ADDRESS}/{topic}/json", params={"poll": "1"})
        response.raise_for_status()
    return [
        event
        for line in response.text.splitlines()
        if line.strip() and (event := json.loads(line))["event"] == "message"
    ]


class NtfyTopic:
    destination_type = "shoutrrr"

    def __init__(self, query: str = "") -> None:
        self.topic = f"hegemony-it-{uuid.uuid4().hex[:12]}"
        self.secrets = {"ntfy_url": ntfy_url(self.topic, query=query)}

    def config(self) -> dict[str, Any]:
        return {"url_secret": "{{ secret('ntfy_url') }}"}

    def rejected_config(self) -> dict[str, Any]:
        return {"url_secret": ntfy_url(self.topic, password="wrong-password")}

    def expected(self, title: str, body: str) -> Received:
        # An ntfy message has a title of its own: the transport passes it separately.
        return Received(title=title, text=body)

    async def received(self, marker: str) -> list[Received]:
        return [
            Received(title=m.get("title", ""), text=m["message"], raw=m)
            for m in await messages(self.topic)
            # The marker may be in the title alone, now a field of its own.
            if marker in m["message"] or marker in m.get("title", "")
        ]


class TestNtfy(NotificationTargetContract):
    @pytest.fixture
    def target(self) -> NtfyTopic:
        return NtfyTopic()


@pytest.fixture
def host() -> PluginHost:
    return PluginHost()


async def test_priority_tags_and_title_from_the_url(host: PluginHost):
    target = NtfyTopic(query="priority=high&tags=warning,hegemony&title=Hegemony%20alert")
    marker = new_marker()
    await host.send(
        "shoutrrr", target.config(), title=f"Run {marker}", body="failed", secrets=target.secrets
    )
    [message] = await wait_for(target, marker)
    assert message.raw["priority"] == 4
    assert message.raw["tags"] == ["warning", "hegemony"]
    assert message.title == "Hegemony alert"
    assert message.text == f"Run {marker}\n\nfailed"


async def test_default_priority(host: PluginHost):
    target = NtfyTopic()
    marker = new_marker()
    await host.send("shoutrrr", target.config(), title=marker, body="b", secrets=target.secrets)
    [message] = await wait_for(target, marker)
    # ntfy leaves out the default priority (3).
    assert message.raw.get("priority", 3) == 3
    assert "tags" not in message.raw


async def test_anonymous_publish_is_refused(host: PluginHost):
    """Without the account in the URL, the server refuses the message."""
    async with httpx.AsyncClient(trust_env=False) as client:
        anonymous = await client.post(f"http://{ADDRESS}/hegemony-it-anon", content=b"x")
    assert anonymous.status_code in (401, 403)
    marker = new_marker()
    with pytest.raises(RuntimeError, match="Shoutrrr failed"):
        await host.send(
            "shoutrrr",
            {"url_secret": f"ntfy://{ADDRESS}/hegemony-it-anon?scheme=http"},
            title=marker,
            body=marker,
        )
