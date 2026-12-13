# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The outgoing_webhook transport and the webhook presets against a real HTTP(S) endpoint.

The unit tests in ``tests/test_core_transports.py`` replace httpx's client;
these let the transport make real requests, over plain HTTP and over TLS with
the run's CA, to the recording receiver in ``tests/integration/receiver.py``,
and check what arrived: method, body, headers, authentication, the HMAC
signature, and how the transport retries. ``scripts/run_integration.py webhook``
sets the variables below; without them the module is skipped.

- ``HEGEMONY_IT_RECEIVER``: set to run these tests
- ``HEGEMONY_IT_TLS_CA`` / ``_CERT`` / ``_KEY``: the run's CA and the
  receiver's certificate for ``localhost``

The Microsoft Teams preset posts to any workflow URL, so it runs against the
receiver as configured. The Webex preset always posts to Webex's own host, so
its config runs with only the URL swapped for the receiver's: that still
checks the payload the transport renders from the preset's template.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import certifi
import pytest

from tests.integration.contract import (
    SPECIAL_BODY,
    SPECIAL_TITLE,
    NotificationTargetContract,
    PluginHost,
    Received,
    new_marker,
)
from tests.integration.receiver import Receiver, Route, running_receiver

TLS_CA = os.environ.get("HEGEMONY_IT_TLS_CA", "")
TLS_CERT = os.environ.get("HEGEMONY_IT_TLS_CERT", "")
TLS_KEY = os.environ.get("HEGEMONY_IT_TLS_KEY", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.environ.get("HEGEMONY_IT_RECEIVER") and TLS_CA),
        reason="needs the run's certificates: run scripts/run_integration.py webhook",
    ),
]

TOKEN = "it-bearer-token"
SIGNING_SECRET = "it-signing-secret"


def _trust_public_roots_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The default trust store as on a stock host: public roots, not the run's CA."""
    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))


@pytest.fixture(scope="module")
def http_receiver() -> Iterator[Receiver]:
    with running_receiver() as receiver:
        yield receiver


@pytest.fixture(scope="module")
def https_receiver() -> Iterator[Receiver]:
    with running_receiver(cert_file=TLS_CERT, key_file=TLS_KEY) as receiver:
        yield receiver


@pytest.fixture
def host() -> PluginHost:
    return PluginHost()


def _accepted(route: Route) -> list[Any]:
    return [r for r in route.requests if 200 <= r.status < 300]


class Endpoint:
    """One receiver path as a contract target: a bearer-protected HTTPS webhook."""

    destination_type = "outgoing_webhook"

    def __init__(self, receiver: Receiver) -> None:
        self.path, self.route = receiver.route(authorization=f"Bearer {TOKEN}")
        # The URL and the token both come from the secret store.
        self.secrets = {"hook_url": receiver.url(self.path), "hook_token": TOKEN}

    def config(self) -> dict[str, Any]:
        return {
            "url": "{{ secret('hook_url') }}",
            "auth_type": "bearer",
            "auth_token_ref": "{{ secret('hook_token') }}",
            "custom_ca_bundle": Path(TLS_CA).read_text(),
            "retry_backoff_seconds": 0.05,
        }

    def rejected_config(self) -> dict[str, Any]:
        return {**self.config(), "auth_token_ref": "wrong-token"}

    def expected(self, title: str, body: str) -> Received:
        return Received(title=title, text=body)

    async def received(self, marker: str) -> list[Received]:
        found = []
        for request in _accepted(self.route):
            if marker.encode() in request.body:
                payload = json.loads(request.body)
                found.append(Received(title=payload["title"], text=payload["body"], raw=payload))
        return found


class TestOutgoingWebhook(NotificationTargetContract):
    @pytest.fixture
    def target(self, https_receiver: Receiver) -> Endpoint:
        return Endpoint(https_receiver)


def _base(receiver: Receiver, route_path: str, **config: Any) -> dict[str, Any]:
    return {"url": receiver.url(route_path), "retry_backoff_seconds": 0.05, **config}


async def test_default_request_shape(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route()
    title, body = f"{SPECIAL_TITLE} {new_marker()}", SPECIAL_BODY
    await host.send("outgoing_webhook", _base(http_receiver, path), title=title, body=body)
    [request] = route.requests
    assert request.method == "POST"
    assert request.header("Content-Type") == "application/json"
    assert json.loads(request.body) == {"title": title, "body": body}
    assert request.header("Authorization") is None


async def test_put_with_extra_headers(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route()
    config = _base(
        http_receiver,
        path,
        method="put",
        headers={"X-Hegemony-Run": "run-42", "Content-Type": "application/vnd.example+json"},
    )
    await host.send("outgoing_webhook", config, title="T", body="B")
    [request] = route.requests
    assert request.method == "PUT"
    assert request.header("X-Hegemony-Run") == "run-42"
    assert request.header("Content-Type") == "application/vnd.example+json"


async def test_basic_auth(host: PluginHost, http_receiver: Receiver):
    expected = "Basic " + base64.b64encode(b"hegemony:it-pass:word").decode()
    path, route = http_receiver.route(authorization=expected)
    config = _base(
        http_receiver,
        path,
        auth_type="basic",
        auth_username="hegemony",
        auth_password_ref="{{ secret('pw') }}",
    )
    await host.send("outgoing_webhook", config, title="T", body="B", secrets={"pw": "it-pass:word"})
    assert [r.status for r in route.requests] == [200]


async def test_custom_header_auth(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route()
    config = _base(
        http_receiver,
        path,
        auth_type="custom_header",
        auth_header_name="X-Api-Key",
        auth_header_value_ref="{{ secret('key') }}",
    )
    await host.send("outgoing_webhook", config, title="T", body="B", secrets={"key": "it-key"})
    [request] = route.requests
    assert request.header("X-Api-Key") == "it-key"


async def test_hmac_signature_over_body(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route()
    config = _base(
        http_receiver,
        path,
        signing={"secret_ref": "{{ secret('sig') }}", "prefix": "sha256="},
    )
    await host.send(
        "outgoing_webhook", config, title="Signed", body="Body", secrets={"sig": SIGNING_SECRET}
    )
    [request] = route.requests
    # What a receiver computes over the bytes it got.
    digest = hmac.new(SIGNING_SECRET.encode(), request.body, hashlib.sha256).hexdigest()
    assert request.header("X-Webhook-Signature") == f"sha256={digest}"


async def test_hmac_signature_over_timestamp_and_body(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route()
    config = _base(
        http_receiver,
        path,
        signing={
            "secret_ref": "{{ secret('sig') }}",
            "signature_header": "X-Signature",
            "timestamp_header": "X-Signature-Timestamp",
            "signed_content": "timestamp_dot_body",
        },
    )
    await host.send(
        "outgoing_webhook", config, title="Signed", body="Body", secrets={"sig": SIGNING_SECRET}
    )
    [request] = route.requests
    timestamp = request.header("X-Signature-Timestamp")
    assert timestamp is not None
    assert abs(int(timestamp) - time.time()) < 60
    signed = f"{timestamp}.".encode() + request.body
    digest = hmac.new(SIGNING_SECRET.encode(), signed, hashlib.sha256).hexdigest()
    assert request.header("X-Signature") == digest


async def test_json_payload_template_escapes_title_and_body(
    host: PluginHost, http_receiver: Receiver
):
    path, route = http_receiver.route()
    config = _base(
        http_receiver,
        path,
        payload_template='{"text": "*{{ title }}*", "detail": {"body": "{{body}}"}}',
    )
    await host.send("outgoing_webhook", config, title=SPECIAL_TITLE, body=SPECIAL_BODY)
    [request] = route.requests
    assert json.loads(request.body) == {
        "text": f"*{SPECIAL_TITLE}*",
        "detail": {"body": SPECIAL_BODY},
    }


async def test_text_payload_template_is_sent_verbatim(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route()
    config = _base(
        http_receiver,
        path,
        payload_template="title={{ title }}\nbody={{ body }}",
        headers={"Content-Type": "text/plain; charset=utf-8"},
    )
    await host.send("outgoing_webhook", config, title='a "b"', body="c\nd")
    [request] = route.requests
    assert request.body.decode() == 'title=a "b"\nbody=c\nd'


async def test_placeholder_in_the_title_is_not_expanded(host: PluginHost, http_receiver: Receiver):
    """The host splices title and body in one pass: a title's own "{{ body }}" stays text."""
    path, route = http_receiver.route()
    config = _base(
        http_receiver,
        path,
        payload_template="title={{ title }}\nbody={{ body }}",
        headers={"Content-Type": "text/plain; charset=utf-8"},
    )
    await host.send("outgoing_webhook", config, title="Got {{ body }}", body="{{ title }}")
    [request] = route.requests
    assert request.body.decode() == "title=Got {{ body }}\nbody={{ title }}"


async def test_server_errors_are_retried_with_backoff(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route(statuses=[503, 502])
    config = _base(http_receiver, path, retry_count=3, retry_backoff_seconds=0.2)
    await host.send("outgoing_webhook", config, title="T", body="B")
    assert [r.status for r in route.requests] == [503, 502, 200]
    first, second, third = (r.at for r in route.requests)
    # Exponential: 0.2 s, then 0.4 s.
    assert second - first >= 0.2
    assert third - second >= 0.4
    # Every attempt carried the same body.
    assert len({r.body for r in route.requests}) == 1


async def test_persistent_server_error_fails_after_every_attempt(
    host: PluginHost, http_receiver: Receiver
):
    path, route = http_receiver.route(final=500)
    config = _base(http_receiver, path, retry_count=2)
    with pytest.raises(RuntimeError, match=r"after 3 attempt\(s\).*HTTP 500: scripted answer"):
        await host.send("outgoing_webhook", config, title="T", body="B")
    assert [r.status for r in route.requests] == [500, 500, 500]


@pytest.mark.parametrize("status", [400, 401, 404, 422])
async def test_client_errors_are_not_retried(
    host: PluginHost, http_receiver: Receiver, status: int
):
    path, route = http_receiver.route(final=status)
    config = _base(http_receiver, path, retry_count=3)
    with pytest.raises(RuntimeError, match=rf"after 1 attempt\(s\).*HTTP {status}"):
        await host.send("outgoing_webhook", config, title="T", body="B")
    assert len(route.requests) == 1


async def test_rate_limit_is_retried_after_retry_after(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route(statuses=[429], headers={"Retry-After": "1"})
    config = _base(http_receiver, path, retry_count=2, retry_backoff_seconds=0.05)
    await host.send("outgoing_webhook", config, title="T", body="B")
    assert [r.status for r in route.requests] == [429, 200]
    first, second = (r.at for r in route.requests)
    # The server's Retry-After (1 s), not the 0.05 s backoff.
    assert second - first >= 1.0


async def test_persistent_rate_limit_fails_after_every_attempt(
    host: PluginHost, http_receiver: Receiver
):
    path, route = http_receiver.route(final=429)
    config = _base(http_receiver, path, retry_count=2)
    with pytest.raises(RuntimeError, match=r"after 3 attempt\(s\).*HTTP 429: scripted answer"):
        await host.send("outgoing_webhook", config, title="T", body="B")
    assert [r.status for r in route.requests] == [429, 429, 429]


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_redirect_is_not_followed(host: PluginHost, http_receiver: Receiver, status: int):
    """A redirect would carry the payload and the token elsewhere: it fails, unretried."""
    with running_receiver() as elsewhere:
        target_path, target = elsewhere.route()
        path, route = http_receiver.route(
            final=status, headers={"Location": elsewhere.url(target_path)}
        )
        config = {
            **_base(http_receiver, path, retry_count=3),
            "auth_type": "bearer",
            "auth_token_ref": TOKEN,
        }
        with pytest.raises(
            RuntimeError, match=rf"after 1 attempt\(s\).*HTTP {status}: redirect not followed"
        ):
            await host.send("outgoing_webhook", config, title="T", body="B")
    assert [r.status for r in route.requests] == [status]
    assert target.requests == []


async def test_timeout_is_retried(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route(delay_s=1.0)
    config = _base(http_receiver, path, retry_count=1, timeout_seconds=0.3)
    with pytest.raises(RuntimeError, match=r"after 2 attempt\(s\).*request timeout"):
        await host.send("outgoing_webhook", config, title="T", body="B")
    assert len(route.requests) == 2


async def test_unreachable_endpoint_fails_with_connection_error(host: PluginHost):
    with running_receiver() as receiver:
        url = receiver.base_url + "/hook/gone"
    config = {"url": url, "retry_count": 1, "retry_backoff_seconds": 0.05}
    with pytest.raises(RuntimeError, match=r"after 2 attempt\(s\).*connection failed"):
        await host.send("outgoing_webhook", config, title="T", body="B")


async def test_tls_with_custom_ca(host: PluginHost, https_receiver: Receiver):
    path, route = https_receiver.route()
    config = _base(https_receiver, path, custom_ca_bundle=Path(TLS_CA).read_text())
    await host.send("outgoing_webhook", config, title="T", body="B")
    assert [r.status for r in route.requests] == [200]


async def test_tls_without_the_ca_is_refused(
    host: PluginHost, https_receiver: Receiver, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    _trust_public_roots_only(monkeypatch, tmp_path)
    path, route = https_receiver.route()
    config = _base(https_receiver, path, retry_count=0)
    with pytest.raises(RuntimeError, match="connection failed"):
        await host.send("outgoing_webhook", config, title="T", body="B")
    assert route.requests == []


async def test_tls_verification_can_be_turned_off(
    host: PluginHost, https_receiver: Receiver, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    _trust_public_roots_only(monkeypatch, tmp_path)
    path, route = https_receiver.route()
    config = _base(https_receiver, path, verify_tls=False)
    await host.send("outgoing_webhook", config, title="T", body="B")
    assert [r.status for r in route.requests] == [200]


async def test_teams_preset_posts_an_adaptive_card(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route()
    title, body = f"{SPECIAL_TITLE} {new_marker()}", SPECIAL_BODY
    await host.send(
        "teams_power_automate",
        {"url": "{{ secret('teams_url') }}"},
        title=title,
        body=body,
        secrets={"teams_url": http_receiver.url(path) + "?sig=it-signature"},
    )
    [request] = route.requests
    assert request.method == "POST"
    assert request.path.endswith("?sig=it-signature")
    assert request.header("Content-Type") == "application/json"
    card = json.loads(request.body)
    assert card["type"] == "message"
    [attachment] = card["attachments"]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    blocks = attachment["content"]["body"]
    assert [b["text"] for b in blocks] == [title, body]


async def test_teams_preset_retries_a_throttled_workflow(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route(statuses=[502])
    # The preset's own retry settings, with only the URL pointing at the receiver.
    await host.send("teams_power_automate", {"url": http_receiver.url(path)}, title="T", body="B")
    assert [r.status for r in route.requests] == [502, 200]


async def test_webex_preset_payload(host: PluginHost, http_receiver: Receiver):
    path, route = http_receiver.route()
    transport, config = host.resolve("webex_incoming_webhook", {"webhook_token": "it-token"})
    assert transport == "outgoing_webhook"
    assert config["url"] == "https://webexapis.com/v1/webhooks/incoming/it-token"
    config = {**config, "url": http_receiver.url(path)}
    await host.send(transport, config, title=SPECIAL_TITLE, body=SPECIAL_BODY)
    [request] = route.requests
    assert request.method == "POST"
    assert json.loads(request.body) == {"markdown": f"**{SPECIAL_TITLE}**\n\n{SPECIAL_BODY}"}
