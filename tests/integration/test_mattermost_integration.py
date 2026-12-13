# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The shoutrrr transport against a real Mattermost server.

The module sets the server up through its REST API as an administrator would:
the first account (which becomes the system admin), a team, a channel per test
and an incoming webhook on it. It then sends through the ``shoutrrr`` binary's
``mattermost://`` service with the webhook's token and reads the channel's
posts back. ``scripts/run_integration.py mattermost`` starts the server and sets
the variable below; without it the module is skipped.

- ``HEGEMONY_IT_MATTERMOST_HTTP``: the server's address (plain HTTP, loopback)
"""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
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

ADDRESS = os.environ.get("HEGEMONY_IT_MATTERMOST_HTTP", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (ADDRESS and shutil.which("shoutrrr")),
        reason="needs Mattermost and the shoutrrr binary: run scripts/run_integration.py mattermost",
    ),
]

# The server lives only for the run, on loopback (CONTRIBUTING.md: synthetic credentials).
ADMIN = "hegemony-it-admin"
ADMIN_EMAIL = "hegemony-it-admin@example.com"
ADMIN_PASSWORD = "It-admin-Password-1!"
# A token in Mattermost's shape (26 lowercase letters and digits) that no webhook has.
UNKNOWN_TOKEN = "notawebhooktoken0000000000"


@dataclass(frozen=True)
class Admin:
    client: httpx.Client
    team_id: str


@pytest.fixture(scope="module")
def admin() -> Iterator[Admin]:
    """A client logged in as the system admin, with a team made for the run."""
    with httpx.Client(base_url=f"http://{ADDRESS}/api/v4", trust_env=False, timeout=30) as client:
        # The first account on a fresh server; a second run against the same
        # server finds it there already.
        created = client.post(
            "/users", json={"username": ADMIN, "email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
        )
        assert created.status_code in (201, 400), created.text
        login = client.post("/users/login", json={"login_id": ADMIN, "password": ADMIN_PASSWORD})
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.headers['Token']}"
        team = client.post(
            "/teams",
            json={"name": f"it-{uuid.uuid4().hex[:10]}", "display_name": "IT", "type": "O"},
        )
        team.raise_for_status()
        yield Admin(client, team.json()["id"])


class MattermostChannel:
    destination_type = "shoutrrr"

    def __init__(self, admin: Admin, query: str = "") -> None:
        self.admin = admin.client
        channel = self.admin.post(
            "/channels",
            json={
                "team_id": admin.team_id,
                "name": f"it-{uuid.uuid4().hex[:12]}",
                "display_name": "Hegemony IT",
                "type": "O",
            },
        )
        channel.raise_for_status()
        self.channel_id = channel.json()["id"]
        hook = self.admin.post(
            "/hooks/incoming",
            json={"channel_id": self.channel_id, "display_name": "hegemony-it"},
        )
        hook.raise_for_status()
        url = f"mattermost://{ADDRESS}/{hook.json()['id']}?disabletls=yes"
        self.secrets = {"mattermost_url": url + (f"&{query}" if query else "")}

    def config(self) -> dict[str, Any]:
        return {"url_secret": "{{ secret('mattermost_url') }}"}

    def rejected_config(self) -> dict[str, Any]:
        return {"url_secret": f"mattermost://{ADDRESS}/{UNKNOWN_TOKEN}?disabletls=yes"}

    def expected(self, title: str, body: str) -> Received:
        # A Mattermost post has no title; the transport puts it on the first line.
        return Received(title=None, text=f"{title}\n\n{body}")

    def posts(self) -> list[dict[str, Any]]:
        response = self.admin.get(f"/channels/{self.channel_id}/posts")
        response.raise_for_status()
        data = response.json()
        # "order" lists the newest first; system posts (the channel's own) have a type.
        return [data["posts"][i] for i in reversed(data["order"]) if not data["posts"][i]["type"]]

    async def received(self, marker: str) -> list[Received]:
        return [
            Received(title=None, text=p["message"], raw=p)
            for p in self.posts()
            if marker in p["message"]
        ]


class TestMattermost(NotificationTargetContract):
    @pytest.fixture
    def target(self, admin: Admin) -> MattermostChannel:
        return MattermostChannel(admin)


@pytest.fixture
def host() -> PluginHost:
    return PluginHost()


async def test_username_override_from_the_url(host: PluginHost, admin: Admin):
    # A webhook may override the poster's name only when the server allows it.
    config = admin.client.get("/config").json()
    config["ServiceSettings"]["EnablePostUsernameOverride"] = True
    admin.client.put("/config", json=config).raise_for_status()
    target = MattermostChannel(admin)
    url = target.secrets["mattermost_url"].replace("mattermost://", "mattermost://hegemony@")
    marker = new_marker()
    await host.send(
        "shoutrrr",
        target.config(),
        title=f"Run {marker}",
        body="failed",
        secrets={"mattermost_url": url},
    )
    [post] = await wait_for(target, marker)
    assert post.raw["props"]["override_username"] == "hegemony"
    assert post.raw["props"]["from_webhook"] == "true"
    assert post.text == f"Run {marker}\n\nfailed"


async def test_unknown_webhook_error_does_not_reveal_it(host: PluginHost, admin: Admin):
    target = MattermostChannel(admin)
    with pytest.raises(RuntimeError, match="Shoutrrr failed") as info:
        await host.send("shoutrrr", target.rejected_config(), title="T", body="B")
    assert UNKNOWN_TOKEN not in str(info.value)
