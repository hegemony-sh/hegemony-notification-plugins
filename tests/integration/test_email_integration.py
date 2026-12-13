# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The email transport against real SMTP servers (Mailpit).

The unit tests in ``tests/test_core_transports.py`` mock ``aiosmtplib.send``;
these send through it to Mailpit and read each message back from Mailpit's API,
so the subject, body, recipients and headers are checked as a mail client sees
them. ``scripts/run_integration.py email`` starts three servers and sets the
variables below; without them the module is skipped.

- ``HEGEMONY_IT_PLAIN_SMTP`` / ``_API``: plain SMTP, no authentication
- ``HEGEMONY_IT_STARTTLS_SMTP`` / ``_API``: requires STARTTLS and SMTP AUTH
- ``HEGEMONY_IT_TLS_SMTP`` / ``_API``: implicit TLS (SMTPS), requires SMTP AUTH
- ``HEGEMONY_IT_SMTP_USER`` / ``HEGEMONY_IT_SMTP_PASSWORD``: the AUTH account
- ``SSL_CERT_FILE``: the run's CA, which signed the servers' certificate
- ``HEGEMONY_IT_TLS_CA``: the same CA's file, for the transport's CA setting
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import aiosmtplib
import certifi
import httpx
import pytest

from tests.integration.contract import (
    NotificationTargetContract,
    PluginHost,
    Received,
    assert_never_arrives,
    new_marker,
    wait_for,
)

SMTP_USER = os.environ.get("HEGEMONY_IT_SMTP_USER", "")
TLS_CA = os.environ.get("HEGEMONY_IT_TLS_CA", "")
SMTP_PASSWORD = os.environ.get("HEGEMONY_IT_SMTP_PASSWORD", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("HEGEMONY_IT_PLAIN_SMTP"),
        reason="needs Mailpit: run scripts/run_integration.py email",
    ),
]

SENDER = "hegemony@example.com"
TO = ["ops@example.com", "noc@example.org"]
CC = ["audit@example.com"]


def _split(address: str) -> tuple[str, int]:
    host, port = address.rsplit(":", 1)
    return host, int(port)


class Mailpit:
    """One Mailpit server: SMTP settings for the transport, and its message API."""

    destination_type = "email"

    def __init__(self, role: str, *, mode: str, auth: bool) -> None:
        self.smtp_host, self.smtp_port = _split(os.environ[f"HEGEMONY_IT_{role}_SMTP"])
        self.api = "http://" + os.environ[f"HEGEMONY_IT_{role}_API"]
        self.mode = mode
        self.auth = auth
        # The host comes from the secret store, as a deployment keeps it.
        self.secrets = {
            "smtp_host": "localhost",
            "smtp_password": SMTP_PASSWORD,
        }

    def config(self, **overrides: Any) -> dict[str, Any]:
        config: dict[str, Any] = {
            "to": list(TO),
            "cc": list(CC),
            "from": SENDER,
            "smtp_host_ref": "{{ secret('smtp_host') }}",
            "smtp_port_ref": str(self.smtp_port),
            "smtp_use_tls_ref": "true" if self.mode == "tls" else "false",
            "smtp_use_starttls_ref": "true" if self.mode == "starttls" else "false",
        }
        if self.auth:
            config["smtp_username_ref"] = SMTP_USER
            config["smtp_password_ref"] = "{{ secret('smtp_password') }}"
        config.update(overrides)
        return config

    def rejected_config(self) -> dict[str, Any] | None:
        if not self.auth:
            return None
        return self.config(smtp_password_ref="wrong-password")

    def expected(self, title: str, body: str) -> Received:
        # set_content() ends the text part with a newline.
        return Received(title=title, text=body + "\n")

    async def messages(self, marker: str) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(base_url=self.api, trust_env=False) as client:
            found = await client.get("/api/v1/search", params={"query": marker})
            found.raise_for_status()
            summaries = found.json()["messages"]
            details = []
            # The search lists the newest first.
            for summary in reversed(summaries):
                response = await client.get(f"/api/v1/message/{summary['ID']}")
                response.raise_for_status()
                message = response.json()
                headers = await client.get(f"/api/v1/message/{summary['ID']}/headers")
                headers.raise_for_status()
                message["_headers"] = headers.json()
                details.append(message)
            return details

    async def received(self, marker: str) -> list[Received]:
        # SMTP carries lines with CRLF; a mail client shows them as line breaks.
        return [
            Received(title=m["Subject"], text=m["Text"].replace("\r\n", "\n"), raw=m)
            for m in await self.messages(marker)
        ]


class TestPlainSmtp(NotificationTargetContract):
    @pytest.fixture
    def target(self) -> Mailpit:
        return Mailpit("PLAIN", mode="plain", auth=False)


class TestStartTls(NotificationTargetContract):
    @pytest.fixture
    def target(self) -> Mailpit:
        return Mailpit("STARTTLS", mode="starttls", auth=True)


class TestImplicitTls(NotificationTargetContract):
    @pytest.fixture
    def target(self) -> Mailpit:
        return Mailpit("TLS", mode="tls", auth=True)


def _trust_public_roots_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The default trust store as on a stock host: public roots, not the run's CA."""
    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))


@pytest.fixture
def host() -> PluginHost:
    return PluginHost()


@pytest.mark.parametrize(
    ("role", "mode", "auth"),
    [("PLAIN", "plain", False), ("STARTTLS", "starttls", True), ("TLS", "tls", True)],
)
async def test_recipients_sender_and_headers(host: PluginHost, role: str, mode: str, auth: bool):
    mailpit = Mailpit(role, mode=mode, auth=auth)
    marker = new_marker()
    await host.send(
        "email", mailpit.config(), title=f"Headers {marker}", body=marker, secrets=mailpit.secrets
    )
    [message] = await wait_for(mailpit, marker)
    raw = message.raw
    assert raw["From"]["Address"] == SENDER
    assert [a["Address"] for a in raw["To"]] == TO
    assert [a["Address"] for a in raw["Cc"]] == CC
    # Every recipient got it: the envelope carried To and Cc, and nothing else.
    headers = raw["_headers"]
    assert headers["To"] == [", ".join(TO)]
    assert headers["Cc"] == [", ".join(CC)]
    assert "Bcc" not in headers
    assert not raw["Bcc"], "the envelope named recipients the headers do not"
    # Plain text with the same text, escaped, as an HTML alternative.
    [content_type] = headers["Content-Type"]
    assert content_type.startswith("multipart/alternative;"), content_type
    assert raw["Text"].replace("\r\n", "\n") == marker + "\n"
    assert f">{marker}</pre>" in raw["HTML"], raw["HTML"]
    assert headers["Mime-Version"] == ["1.0"]
    # RFC 5322 requires Date, and mail filters penalize a message without a
    # Message-ID. Mailpit makes one up when it is missing, so the domain shows
    # whether the transport set it.
    assert "Date" in headers, f"no Date header: {sorted(headers)}"
    sent = parsedate_to_datetime(headers["Date"][0])
    assert abs((datetime.now(UTC) - sent).total_seconds()) < 300
    [message_id] = headers["Message-Id"]
    assert message_id.endswith("@example.com>"), message_id


async def test_recipient_from_a_secret_reference(host: PluginHost):
    mailpit = Mailpit("PLAIN", mode="plain", auth=False)
    marker = new_marker()
    secrets = {**mailpit.secrets, "oncall": "oncall@example.com"}
    config = mailpit.config(to=["{{ secret('oncall') }}", "  "], cc=[])
    await host.send("email", config, title=f"Oncall {marker}", body=marker, secrets=secrets)
    [message] = await wait_for(mailpit, marker)
    assert [a["Address"] for a in message.raw["To"]] == ["oncall@example.com"]
    assert message.raw["Cc"] in (None, [])


async def test_default_starttls_refuses_a_server_without_it(host: PluginHost):
    """An empty STARTTLS field means STARTTLS: no silent fallback to clear text."""
    mailpit = Mailpit("PLAIN", mode="plain", auth=False)
    marker = new_marker()
    config = mailpit.config()
    del config["smtp_use_starttls_ref"]
    with pytest.raises(aiosmtplib.SMTPException, match="STARTTLS"):
        await host.send("email", config, title=marker, body=marker, secrets=mailpit.secrets)
    await assert_never_arrives(mailpit, marker)


async def test_server_requiring_starttls_refuses_clear_text(host: PluginHost):
    mailpit = Mailpit("STARTTLS", mode="plain", auth=False)
    marker = new_marker()
    with pytest.raises(aiosmtplib.SMTPException):
        await host.send(
            "email", mailpit.config(), title=marker, body=marker, secrets=mailpit.secrets
        )
    await assert_never_arrives(mailpit, marker)


async def test_wrong_password_is_an_authentication_error(host: PluginHost):
    mailpit = Mailpit("STARTTLS", mode="starttls", auth=True)
    marker = new_marker()
    config = mailpit.config(smtp_password_ref="wrong-password")
    with pytest.raises(aiosmtplib.SMTPAuthenticationError):
        await host.send("email", config, title=marker, body=marker, secrets=mailpit.secrets)
    await assert_never_arrives(mailpit, marker)


async def test_missing_credentials_are_refused(host: PluginHost):
    mailpit = Mailpit("TLS", mode="tls", auth=False)
    marker = new_marker()
    with pytest.raises(aiosmtplib.SMTPException):
        await host.send(
            "email", mailpit.config(), title=marker, body=marker, secrets=mailpit.secrets
        )
    await assert_never_arrives(mailpit, marker)


async def test_html_part_escapes_the_body(host: PluginHost):
    mailpit = Mailpit("PLAIN", mode="plain", auth=False)
    marker = new_marker()
    body = f'{marker}\n<a href="https://example.com/x">link</a> & <b>bold</b>'
    await host.send(
        "email", mailpit.config(), title=f"Html {marker}", body=body, secrets=mailpit.secrets
    )
    [message] = await wait_for(mailpit, marker)
    assert message.text == body + "\n"
    rendered = message.raw["HTML"]
    assert "<a href" not in rendered and "<b>" not in rendered
    assert "&lt;a href=&quot;https://example.com/x&quot;&gt;link&lt;/a&gt; &amp;" in rendered


@pytest.mark.parametrize(("role", "mode"), [("STARTTLS", "starttls"), ("TLS", "tls")])
async def test_ca_setting_trusts_a_private_ca(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, role: str, mode: str
):
    """``smtp_ca_bundle_ref`` verifies a server the default trust store does not know."""
    mailpit = Mailpit(role, mode=mode, auth=True)
    marker = new_marker()
    _trust_public_roots_only(monkeypatch, tmp_path)
    secrets = {**mailpit.secrets, "smtp_ca": Path(TLS_CA).read_text()}
    config = mailpit.config(smtp_ca_bundle_ref="{{ secret('smtp_ca') }}")
    await host.send("email", config, title=f"CA {marker}", body=marker, secrets=secrets)
    await wait_for(mailpit, marker)


async def test_untrusted_certificate_is_refused(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The transport verifies the server: a CA the trust store lacks fails the send."""
    mailpit = Mailpit("TLS", mode="tls", auth=True)
    marker = new_marker()
    _trust_public_roots_only(monkeypatch, tmp_path)
    with pytest.raises(aiosmtplib.SMTPException, match="(?i)certificate verify failed"):
        await host.send(
            "email", mailpit.config(), title=marker, body=marker, secrets=mailpit.secrets
        )
    await assert_never_arrives(mailpit, marker)
