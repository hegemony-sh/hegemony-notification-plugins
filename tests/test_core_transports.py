# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the core transports plugin: registration + send paths via injected services."""

import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import hegemony_notification_core_transports as plugin
from hegemony_notification_sdk import NotificationSendContext


class FakeServices:
    """In-memory ``NotificationServices`` for transport tests.

    ``secrets`` maps a reference string to its resolved value; unknown refs resolve to
    themselves (so plain literals pass through). Records resolved refs for assertions.
    """

    def __init__(self, secrets: dict[str, str] | None = None) -> None:
        self.secrets = secrets or {}
        self.resolved: list[tuple[str, str]] = []

    async def resolve_secret_ref(self, ref: str | None, *, source: str) -> str | None:
        if ref is None:
            return None
        self.resolved.append((ref, source))
        return self.secrets.get(ref, ref)

    def validate_secret_ref(self, ref: Any, *, field_name: str, required: bool = False):
        if ref is None or (isinstance(ref, str) and not ref.strip()):
            if required:
                raise ValueError(f"{field_name} is required")
            return None
        return ref

    def render_message(
        self, template: str, *, title: str, body: str, escape_json_strings: bool = False
    ) -> str:
        # One pass, as the worker splices: a value's own placeholder stays text.
        values = {"title": title, "body": body}
        return re.sub(r"{{\s*(title|body)\s*}}", lambda m: values[m.group(1)], template)

    async def render_template(self, template: str) -> str:
        return template

    def contains_template(self, value: str) -> bool:
        return "{{" in value


class FakeRegistry:
    api_version = 2

    def __init__(self) -> None:
        self.types: dict[str, dict[str, Any]] = {}

    def register_destination_type(self, *, destination_type: str, **kwargs: Any) -> None:
        self.types[destination_type] = kwargs

    def register_preset(self, **kwargs: Any) -> None:  # pragma: no cover
        raise AssertionError("core transports register native types, not presets")


def _ctx(config: dict[str, Any], services: FakeServices, title="T", body="B"):
    return NotificationSendContext(config=config, title=title, body=body, services=services)


def test_register_adds_three_native_transports():
    reg = FakeRegistry()
    plugin.register(reg)
    assert set(reg.types) == {"email", "shoutrrr", "outgoing_webhook"}
    for entry in reg.types.values():
        assert callable(entry["send"])
        assert entry["config_schema"]["type"] == "object"


def _shoutrrr_process(returncode: int = 0, stderr: bytes = b"") -> MagicMock:
    proc = MagicMock()
    proc.communicate = AsyncMock(return_value=(b"", stderr))
    proc.returncode = returncode
    return proc


async def _run_shoutrrr(url: str, *, title: str = "T", body: str = "B"):
    """Send through a mocked binary; return its argv, its environment and its stdin."""
    from hegemony_notification_core_transports import shoutrrr

    services = FakeServices(secrets={"{{ secret('vault://sh') }}": url})
    proc = _shoutrrr_process()
    with (
        patch.object(shoutrrr.shutil, "which", return_value="/usr/bin/shoutrrr"),
        patch.object(shoutrrr.asyncio, "create_subprocess_exec", return_value=proc) as exec_mock,
    ):
        await shoutrrr.send(
            _ctx({"url_secret": "{{ secret('vault://sh') }}"}, services, title=title, body=body)
        )
    [stdin] = proc.communicate.call_args.args
    return list(exec_mock.call_args.args), exec_mock.call_args.kwargs["env"], stdin.decode()


@pytest.mark.asyncio
async def test_shoutrrr_resolves_url_and_invokes_binary():
    args, env, stdin = await _run_shoutrrr("telegram://tok@telegram", title="T", body="B")
    assert args[:2] == ["/usr/bin/shoutrrr", "send"]
    # The resolved URL reaches the binary through its environment, the message on stdin.
    assert env["SHOUTRRR_URL"] == "telegram://tok@telegram"
    assert args[2:] == ["--message", "-"]
    assert stdin == "T\n\nB"


@pytest.mark.asyncio
async def test_shoutrrr_url_is_not_on_the_command_line():
    """Any user of the host can read a process's argv; the URL's credentials stay out of it."""
    url = "ntfy://ops:s3cret-pass@ntfy.example.com/alerts"
    args, env, _ = await _run_shoutrrr(url)
    assert not any("s3cret-pass" in arg or "ntfy://" in arg for arg in args)
    assert "--url" not in args and "-u" not in args
    assert env["SHOUTRRR_URL"] == url


@pytest.mark.asyncio
async def test_shoutrrr_keeps_the_rest_of_the_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/private-ca.pem")
    monkeypatch.setenv("SHOUTRRR_URL", "gotify://stale.example.com/AnotherTokenX")
    _, env, _ = await _run_shoutrrr("telegram://tok@telegram")
    assert env["SSL_CERT_FILE"] == "/etc/ssl/private-ca.pem"
    assert env["SHOUTRRR_URL"] == "telegram://tok@telegram"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "gotify://gotify.example.com/AnAppTokenXXXX",
        "ntfy://ntfy.example.com/alerts",
        "pushover://shoutrrr:aTokenValue123@uUserKey456/",
        "smtp://mail.example.com:587/?from=a@example.com&to=b@example.com",
        "pushbullet://tokentokentokentoken",
        "bark://:devicekey@bark.example.com",
        "join://shoutrrr:apikey@join/?devices=a",
        "generic://hooks.example.com/x?template=json",
        "generic+https://hooks.example.com/x?Template=JSON",
    ],
)
async def test_shoutrrr_sends_the_title_to_services_with_a_title_field(url):
    args, _, stdin = await _run_shoutrrr(url, title="Run 7 failed", body="Flow deploy failed.")
    assert args[2:] == ["--message", "-", "--title=Run 7 failed"]
    assert stdin == "Flow deploy failed."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        # No title field: the binary would drop the title or refuse the send.
        "generic://hooks.example.com/x",
        "wecom://key123",
        "pagerduty://events.example.com/integrationkey",
        "mqtt://broker.example.com/topic",
        "googlechat://chat.example.com/v1/spaces/x/messages?key=k&token=t",
        # The title is only prepended to the text, or changes the message's format.
        "mattermost://mattermost.example.com/hooktoken",
        "slack://hook:T0A1B2C3D-B0A1B2C3D-AbCdEfGhIjKlMnOpQrStUvWx@webhook",
        "discord://token@123456789012345678",
        "telegram://110201543:AAHdqTcvCH1vGWJx@telegram?chats=1",
        # The URL sets the title itself; it wins, as it did before.
        "gotify://gotify.example.com/AnAppTokenXXXX?title=Hegemony",
        "ntfy://ntfy.example.com/alerts?Title=Ops",
        "smtp://mail.example.com:587/?from=a@example.com&to=b@example.com&subject=Alert",
        "generic://hooks.example.com/x?template=json&title=Ops",
    ],
)
async def test_shoutrrr_puts_the_title_in_the_text_for_other_services(url):
    args, _, stdin = await _run_shoutrrr(url, title="Run 7 failed", body="Flow deploy failed.")
    assert args[2:] == ["--message", "-"]
    assert stdin == "Run 7 failed\n\nFlow deploy failed."


@pytest.mark.asyncio
async def test_shoutrrr_title_with_a_line_break_stays_in_the_text():
    args, _, stdin = await _run_shoutrrr(
        "ntfy://ntfy.example.com/alerts", title="two\nlines", body="B"
    )
    assert args[2:] == ["--message", "-"]
    assert stdin == "two\nlines\n\nB"


@pytest.mark.asyncio
async def test_shoutrrr_title_starting_with_a_dash_is_not_a_flag():
    args, _, _ = await _run_shoutrrr("gotify://gotify.example.com/AnAppTokenXXXX", title="-v")
    assert args[-1] == "--title=-v"


@pytest.mark.asyncio
async def test_shoutrrr_error_leaves_out_the_stdin_notices():
    from hegemony_notification_core_transports import shoutrrr

    stderr = b"Reading from STDIN...\nRead 3 byte(s)\ngeneric: got unexpected HTTP status: 500\n"
    services = FakeServices(secrets={"u": "generic://hooks.example.com/x"})
    with (
        patch.object(shoutrrr.shutil, "which", return_value="/usr/bin/shoutrrr"),
        patch.object(
            shoutrrr.asyncio, "create_subprocess_exec", return_value=_shoutrrr_process(69, stderr)
        ),
        pytest.raises(RuntimeError) as info,
    ):
        await shoutrrr.send(_ctx({"url_secret": "u"}, services))
    assert str(info.value) == (
        "Shoutrrr failed (exit 69): generic: got unexpected HTTP status: 500"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "stderr", "secrets"),
    [
        (
            "generic://hooks.example.com/hooks/tok-0123456789?disabletls=yes",
            'Post "http://hooks.example.com/hooks/tok-0123456789": connection refused',
            ["tok-0123456789"],
        ),
        (
            "telegram://110201543:AAHdqTcvCH1vGWJx@telegram?chats=1",
            'Post "https://api.telegram.org/bot110201543:AAHdqTcvCH1vGWJx/sendMessage": EOF',
            ["110201543", "AAHdqTcvCH1vGWJx"],
        ),
        (
            "ntfy://ops:pa%24%24word-1@ntfy.example.com/alerts",
            "auth failed for ops:pa$$word-1",
            ["pa$$word-1", "pa%24%24word-1"],
        ),
        (
            "generic://hooks.example.com/x?token=query-secret-1",
            "GET https://hooks.example.com/x?token=query-secret-1: 500",
            ["query-secret-1"],
        ),
        # A short path token is still a credential.
        (
            "generic://hooks.example.com/hooks/k9X2q",
            'Post "https://hooks.example.com/hooks/k9X2q": dial tcp: connection refused',
            ["k9X2q"],
        ),
        # Slack's legacy form keeps the first token part in the host.
        (
            "slack://T0A1B2C3D/B0A1B2C3D/AbCdEfGhIjKlMnOpQrStUvWx",
            'Post "https://hooks.example.com/services/T0A1B2C3D/B0A1B2C3D/AbCdEfGhIjKlMnOpQrStUvWx"',
            ["T0A1B2C3D", "B0A1B2C3D", "AbCdEfGhIjKlMnOpQrStUvWx"],
        ),
        # Its current form joins the parts with dashes; the request splits them by "/".
        (
            "slack://hook:T0A1B2C3D-B0A1B2C3D-AbCdEfGhIjKlMnOpQrStUvWx@webhook",
            'Post "https://hooks.example.com/services/T0A1B2C3D/B0A1B2C3D/AbCdEfGhIjKlMnOpQrStUvWx"',
            ["T0A1B2C3D", "B0A1B2C3D", "AbCdEfGhIjKlMnOpQrStUvWx"],
        ),
        # Pushover's user key is the URL's host.
        (
            "pushover://shoutrrr:aTokenValue123@uUserKey456/",
            "user uUserKey456 rejected token aTokenValue123",
            ["uUserKey456", "aTokenValue123"],
        ),
        # Shoutrrr re-encodes the query in the request URL it reports.
        (
            "generic://hooks.example.com/x?token=query%2Fsecret%2B123",
            'Post "https://hooks.example.com/x?token=query%2Fsecret%2B123": connection refused',
            ["query%2Fsecret%2B123", "query/secret+123"],
        ),
    ],
)
async def test_shoutrrr_failure_does_not_reveal_url_secrets(url, stderr, secrets):
    from hegemony_notification_core_transports import shoutrrr

    services = FakeServices(secrets={"{{ secret('vault://sh') }}": url})
    proc = MagicMock()
    proc.communicate = AsyncMock(return_value=(b"", stderr.encode()))
    proc.returncode = 69
    with (
        patch.object(shoutrrr.shutil, "which", return_value="/usr/bin/shoutrrr"),
        patch.object(shoutrrr.asyncio, "create_subprocess_exec", return_value=proc),
        pytest.raises(RuntimeError, match=r"Shoutrrr failed \(exit 69\)") as info,
    ):
        await shoutrrr.send(_ctx({"url_secret": "{{ secret('vault://sh') }}"}, services))
    for secret in secrets:
        assert secret not in str(info.value)
    assert "<redacted>" in str(info.value)


@pytest.mark.asyncio
async def test_email_resolves_config_and_sends():
    from hegemony_notification_core_transports import email

    services = FakeServices()
    config = {"to": ["ops@example.com"], "from": "noreply@example.com", "smtp_host_ref": "smtp.x"}
    with patch("aiosmtplib.send", new_callable=AsyncMock) as send_mock:
        await email.send(_ctx(config, services))
    assert send_mock.await_count == 1
    kwargs = send_mock.call_args.kwargs
    assert kwargs["hostname"] == "smtp.x"
    assert kwargs["port"] == 587
    assert kwargs["use_tls"] is False
    assert kwargs["start_tls"] is True
    # Empty fields take the fixed defaults directly; only config values reach the host.
    assert {ref for ref, _ in services.resolved} == {
        "smtp.x",
        "ops@example.com",
        "noreply@example.com",
    }


@pytest.mark.asyncio
async def test_email_sets_date_and_message_id():
    from email.utils import parsedate_to_datetime

    from hegemony_notification_core_transports import email

    config = {
        "to": ["ops@example.com"],
        "from": "Hegemony <noreply@example.com>",
        "smtp_host_ref": "smtp.x",
    }
    with patch("aiosmtplib.send", new_callable=AsyncMock) as send_mock:
        await email.send(_ctx(config, FakeServices()))
    message = send_mock.call_args.args[0]
    assert parsedate_to_datetime(message["Date"]).utcoffset() is not None
    assert message["Message-ID"].startswith("<")
    assert message["Message-ID"].endswith("@example.com>")


@pytest.mark.asyncio
async def test_email_uses_the_configured_port_and_encryption():
    from hegemony_notification_core_transports import email

    services = FakeServices(secrets={"{{ secret('vault://smtp/port') }}": "465"})
    config = {
        "to": ["ops@example.com"],
        "from": "noreply@example.com",
        "smtp_host_ref": "smtp.x",
        "smtp_port_ref": "{{ secret('vault://smtp/port') }}",
        "smtp_use_tls_ref": "true",
        "smtp_use_starttls_ref": "false",
    }
    with patch("aiosmtplib.send", new_callable=AsyncMock) as send_mock:
        await email.send(_ctx(config, services))
    kwargs = send_mock.call_args.kwargs
    assert kwargs["port"] == 465
    assert kwargs["use_tls"] is True
    assert kwargs["start_tls"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", [None, "", "   "])
async def test_email_without_a_sender_is_refused(sender):
    from hegemony_notification_core_transports import email

    config: dict[str, Any] = {"to": ["ops@example.com"], "smtp_host_ref": "smtp.x"}
    if sender is not None:
        config["from"] = sender
    with (
        patch("aiosmtplib.send", new_callable=AsyncMock) as send_mock,
        pytest.raises(ValueError, match="sender address"),
    ):
        await email.send(_ctx(config, FakeServices()))
    send_mock.assert_not_awaited()


# A throwaway self-signed CA certificate (no key kept), for the CA setting's tests.
TEST_CA_PEM = (
    "-----BEGIN CERTIFICATE-----\n"
    "MIIBwjCCAWmgAwIBAgIUeSMFkTw1p3U6XWoYy5zwnM19ggkwCgYIKoZIzj0EAwIw\n"
    "NjEeMBwGA1UEAwwVSGVnZW1vbnkgdW5pdC10ZXN0IENBMRQwEgYDVQQKDAtleGFt\n"
    "cGxlLmNvbTAgFw0yNjEyMTMxMTI5NDZaGA8yMTI2MTExOTExMjk0NlowNjEeMBwG\n"
    "A1UEAwwVSGVnZW1vbnkgdW5pdC10ZXN0IENBMRQwEgYDVQQKDAtleGFtcGxlLmNv\n"
    "bTBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IABDf5vy+qc7oUuqjq6r4/2i7swQab\n"
    "chJsm3XKCuByk1XBnk6oWEUBzc/9uZBgngzCgPoio7qdrpjhLknNofM0XxijUzBR\n"
    "MB0GA1UdDgQWBBR1XbluUs1O1lqtiK32OXC2zPsU5jAfBgNVHSMEGDAWgBR1Xblu\n"
    "Us1O1lqtiK32OXC2zPsU5jAPBgNVHRMBAf8EBTADAQH/MAoGCCqGSM49BAMCA0cA\n"
    "MEQCIAyarDUAMgzldyurYJYZHwJtiLp3bf22GnUDe6NeBQG4AiBSMB9TjISxu+F7\n"
    "oRjTWc9VgQqNqeGune7nPxxZ6hEbRw==\n"
    "-----END CERTIFICATE-----\n"
)


def _email_config(**overrides: Any) -> dict[str, Any]:
    return {
        "to": ["ops@example.com"],
        "from": "noreply@example.com",
        "smtp_host_ref": "smtp.x",
        **overrides,
    }


async def _send_email(config: dict[str, Any], services: FakeServices | None = None, **ctx: Any):
    from hegemony_notification_core_transports import email

    with patch("aiosmtplib.send", new_callable=AsyncMock) as send_mock:
        await email.send(_ctx(config, services or FakeServices(), **ctx))
    return send_mock


@pytest.mark.asyncio
async def test_email_ca_bundle_adds_trust_and_keeps_verification():
    import ssl

    services = FakeServices(secrets={"{{ secret('vault://smtp/ca') }}": TEST_CA_PEM})
    config = _email_config(smtp_ca_bundle_ref="{{ secret('vault://smtp/ca') }}")
    send_mock = await _send_email(config, services)
    kwargs = send_mock.call_args.kwargs
    context = kwargs["tls_context"]
    assert isinstance(context, ssl.SSLContext)
    # The bundle adds a trust anchor; it never turns verification off.
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert kwargs.get("validate_certs", True) is True
    subjects = [dict(field[0] for field in ca["subject"]) for ca in context.get_ca_certs()]
    assert {"commonName": "Hegemony unit-test CA", "organizationName": "example.com"} in subjects


@pytest.mark.asyncio
@pytest.mark.parametrize("ca_bundle", [None, "", "   "])
async def test_email_without_a_ca_bundle_uses_the_default_trust_store(ca_bundle):
    config = _email_config()
    if ca_bundle is not None:
        config["smtp_ca_bundle_ref"] = ca_bundle
    send_mock = await _send_email(config)
    assert send_mock.call_args.kwargs["tls_context"] is None


@pytest.mark.asyncio
async def test_email_invalid_ca_bundle_is_refused_before_sending():
    from hegemony_notification_core_transports import email

    config = _email_config(smtp_ca_bundle_ref="-----BEGIN CERTIFICATE-----\nnot-a-cert\n")
    with (
        patch("aiosmtplib.send", new_callable=AsyncMock) as send_mock,
        pytest.raises(ValueError, match="smtp_ca_bundle_ref"),
    ):
        await email.send(_ctx(config, FakeServices()))
    send_mock.assert_not_awaited()


def test_email_schema_declares_the_ca_bundle_as_a_reference():
    from hegemony_notification_core_transports import email

    schema: dict[str, Any] = email.CONFIG_SCHEMA
    field = schema["properties"]["smtp_ca_bundle_ref"]
    assert field["type"] == "string"
    assert field["x_secret_ref"] is True
    assert "smtp_ca_bundle_ref" not in email.CONFIG_SCHEMA["required"]


@pytest.mark.asyncio
async def test_email_is_multipart_alternative_with_an_escaped_html_part():
    import html

    body = 'Run <b>7</b> & "core-1"\n  <script>alert(1)</script>\nŽluťoučký kůň'
    send_mock = await _send_email(_email_config(), title="T", body=body)
    message = send_mock.call_args.args[0]
    assert message.get_content_type() == "multipart/alternative"
    plain, rich = message.iter_parts()
    assert plain.get_content_type() == "text/plain"
    assert plain.get_content() == body + "\n"
    assert rich.get_content_type() == "text/html"
    html_text = rich.get_content()
    # Run data is text: no markup of its own survives into the HTML part.
    assert "<b>" not in html_text and "<script>" not in html_text
    assert html.escape(body) in html_text
    assert html_text.count("<pre") == 1


def test_email_schema_requires_sender_and_host():
    from hegemony_notification_core_transports import email

    assert set(email.CONFIG_SCHEMA["required"]) == {"to", "from", "smtp_host_ref"}


@pytest.mark.asyncio
async def test_webhook_posts_payload_with_bearer_auth():
    from hegemony_notification_core_transports import outgoing_webhook

    services = FakeServices(secrets={"{{ secret('vault://tok') }}": "s3cret"})
    config = {
        "url": "https://example.com/hook",
        "auth_type": "bearer",
        "auth_token_ref": "{{ secret('vault://tok') }}",
    }
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.status_code = 200
    client = MagicMock()
    client.request = AsyncMock(return_value=response)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    with patch.object(outgoing_webhook.httpx, "AsyncClient", return_value=client):
        await outgoing_webhook.send(_ctx(config, services))
    kwargs = client.request.call_args.kwargs
    assert kwargs["url"] == "https://example.com/hook"
    assert kwargs["headers"]["Authorization"] == "Bearer s3cret"


@pytest.mark.asyncio
async def test_webhook_rejects_credentialed_url():
    from hegemony_notification_core_transports import outgoing_webhook

    services = FakeServices()
    with pytest.raises(ValueError, match="credentials"):
        await outgoing_webhook.send(_ctx({"url": "https://user:pass@example.com/hook"}, services))


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("https://:", "must name a host"),
        ("https://:443/hook", "must name a host"),
        ("http://:8080", "must name a host"),
        ("https://example.com:99999/hook", "invalid port"),
        ("https://example.com:abc/hook", "invalid port"),
        ("https://example.com:0/hook", "invalid port"),
        ("https://[bad/hook", "not a valid URL"),
    ],
)
def test_webhook_rejects_url_without_host_or_with_bad_port(url, message):
    from hegemony_notification_core_transports.outgoing_webhook import (
        _validate_resolved_webhook_url,
    )

    with pytest.raises(ValueError, match=message):
        _validate_resolved_webhook_url(url)


@pytest.mark.parametrize(
    "url",
    [
        # urlparse quotes the whole netloc when it fails NFKC normalization.
        "https://user:s3cret／@example.com/hook",
        # urlparse quotes the port text when it is not a number.
        "https://example.com:s3cret/hook",
    ],
)
def test_webhook_url_errors_do_not_chain_the_raw_url(url):
    import traceback

    from hegemony_notification_core_transports.outgoing_webhook import (
        _validate_resolved_webhook_url,
    )

    with pytest.raises(ValueError) as info:
        _validate_resolved_webhook_url(url)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True
    assert "s3cret" not in "".join(traceback.format_exception(info.value))


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "https://example.com/hook?x=1#frag",
        "http://example.com:/hook",
        "https://example.com:1/hook",
        "https://example.com:65535/hook",
        "https://[::1]:8443/hook",
        "HTTPS://Example.COM/hook",
    ],
)
def test_webhook_accepts_url_with_host_and_valid_port(url):
    from hegemony_notification_core_transports.outgoing_webhook import (
        _validate_resolved_webhook_url,
    )

    assert _validate_resolved_webhook_url(f"  {url}  ") == url


@pytest.mark.asyncio
async def test_webhook_send_refuses_url_without_host():
    from hegemony_notification_core_transports import outgoing_webhook

    services = FakeServices()
    client = MagicMock()
    client.request = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    with (
        patch.object(outgoing_webhook.httpx, "AsyncClient", return_value=client),
        pytest.raises(ValueError, match="must name a host"),
    ):
        await outgoing_webhook.send(_ctx({"url": "https://:443/hook"}, services))
    client.request.assert_not_called()


@pytest.mark.parametrize(
    "authority", ["synthetic-user@", "synthetic-user:synthetic-password@", "synthetic-user@:80"]
)
def test_webhook_redaction_never_falls_back_to_raw_userinfo(authority):
    from hegemony_notification_core_transports.outgoing_webhook import _redact_url

    summary = _redact_url(f"https://{authority}/private-path?token=synthetic-query")
    for sensitive in ("synthetic-user", "synthetic-password", "private-path", "synthetic-query"):
        assert sensitive not in summary
    assert "unknown" in summary


@pytest.mark.parametrize("prefix", ["synthetic-user", "SYNTHETIC-USER", "token123"])
def test_webhook_redaction_does_not_expose_a_username_as_the_scheme(prefix):
    from hegemony_notification_core_transports.outgoing_webhook import _redact_url

    assert _redact_url(f"{prefix}:synthetic-password@example.com/private") == "http://unknown/…"


@pytest.mark.parametrize("scheme", ["http", "https", "HTTP", "HTTPS"])
def test_webhook_redaction_preserves_supported_schemes(scheme):
    from hegemony_notification_core_transports.outgoing_webhook import _redact_url

    assert _redact_url(f"{scheme}://example.com/private") == f"{scheme.lower()}://example.com/…"
