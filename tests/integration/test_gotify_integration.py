# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The shoutrrr transport against a real Gotify server.

Each test creates a Gotify application with the admin account, sends through
the ``shoutrrr`` binary's ``gotify://`` service with the application's token,
and reads the messages back from the application's message list (title,
message, priority). ``scripts/run_integration.py gotify`` starts the server
and sets the variables below; without them the module is skipped.

- ``HEGEMONY_IT_GOTIFY_HTTP``: the server's address (plain HTTP, loopback)
- ``HEGEMONY_IT_GOTIFY_ADMIN`` / ``HEGEMONY_IT_GOTIFY_ADMIN_PASSWORD``: its
  first user, made at startup
"""

from __future__ import annotations

import os
import shutil
import uuid
from typing import Any

import httpx
import pytest

from tests.integration.contract import (
    NotificationTargetContract,
    PluginHost,
    Received,
    new_marker,
    wait_for,
)

ADDRESS = os.environ.get("HEGEMONY_IT_GOTIFY_HTTP", "")
ADMIN = os.environ.get("HEGEMONY_IT_GOTIFY_ADMIN", "")
ADMIN_PASSWORD = os.environ.get("HEGEMONY_IT_GOTIFY_ADMIN_PASSWORD", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (ADDRESS and ADMIN and shutil.which("shoutrrr")),
        reason="needs Gotify and the shoutrrr binary: run scripts/run_integration.py gotify",
    ),
]

# A token in Gotify's shape (A + 14 characters) that no application has.
UNKNOWN_TOKEN = "AnotAtokenXXXX"


def _admin() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=f"http://{ADDRESS}", auth=(ADMIN, ADMIN_PASSWORD), trust_env=False
    )


class GotifyApp:
    destination_type = "shoutrrr"

    def __init__(self, app_id: int, token: str, query: str = "") -> None:
        self.app_id = app_id
        url = f"gotify://{ADDRESS}/{token}?disabletls=yes"
        self.secrets = {"gotify_url": url + (f"&{query}" if query else "")}

    @classmethod
    async def create(cls, query: str = "") -> GotifyApp:
        async with _admin() as client:
            response = await client.post(
                "/application", json={"name": f"hegemony-it-{uuid.uuid4().hex[:8]}"}
            )
            response.raise_for_status()
            app = response.json()
        return cls(app["id"], app["token"], query)

    def config(self) -> dict[str, Any]:
        return {"url_secret": "{{ secret('gotify_url') }}"}

    def rejected_config(self) -> dict[str, Any]:
        return {"url_secret": f"gotify://{ADDRESS}/{UNKNOWN_TOKEN}?disabletls=yes"}

    def expected(self, title: str, body: str) -> Received:
        # A Gotify message has a title of its own: the transport passes it separately.
        return Received(title=title, text=body)

    async def received(self, marker: str) -> list[Received]:
        async with _admin() as client:
            response = await client.get(f"/application/{self.app_id}/message")
            response.raise_for_status()
        # Gotify lists the newest first.
        return [
            Received(title=m["title"], text=m["message"], raw=m)
            for m in reversed(response.json()["messages"])
            # The marker may be in the title alone, now a field of its own.
            if marker in m["message"] or marker in m["title"]
        ]


class TestGotify(NotificationTargetContract):
    @pytest.fixture
    async def target(self) -> GotifyApp:
        return await GotifyApp.create()


@pytest.fixture
def host() -> PluginHost:
    return PluginHost()


async def test_priority_and_title_from_the_url(host: PluginHost):
    target = await GotifyApp.create(query="priority=8&title=Hegemony%20alert")
    marker = new_marker()
    await host.send(
        "shoutrrr", target.config(), title=f"Run {marker}", body="failed", secrets=target.secrets
    )
    [message] = await wait_for(target, marker)
    assert message.raw["priority"] == 8
    assert message.title == "Hegemony alert"
    assert message.text == f"Run {marker}\n\nfailed"


async def test_default_priority_is_zero(host: PluginHost):
    target = await GotifyApp.create()
    marker = new_marker()
    await host.send("shoutrrr", target.config(), title=marker, body="b", secrets=target.secrets)
    [message] = await wait_for(target, marker)
    assert message.raw["priority"] == 0


async def test_unknown_token_error_does_not_reveal_it(host: PluginHost):
    target = await GotifyApp.create()
    with pytest.raises(RuntimeError, match="Shoutrrr failed") as info:
        await host.send("shoutrrr", target.rejected_config(), title="T", body="B")
    assert UNKNOWN_TOKEN not in str(info.value)
