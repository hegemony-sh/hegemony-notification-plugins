#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Drive the outgoing webhook transport end to end against an offline fake endpoint.

The title, body, templated destination URL and the endpoint's responses are untrusted:
they come from run data and from whatever answers the webhook. The input is eight option
bytes (each read as ``(byte - ord("0")) % n``, so ``0``-``9`` pick choices) followed by
NUL-separated UTF-8 fields (invalid bytes become lone surrogates): URL part, response
body, auth field, title, body. Oracles: every request carries exactly the configured
authorization and never URL userinfo; the payload decodes back to the title and body;
the signature covers the bytes on the wire; invalid auth or signing settings are refused
before any request, and a plainly valid send is never refused; each retry follows its
backoff sleep, and only 5xx, 429 and transport errors are retried (a redirect is never
followed nor retried); failures are ``ValueError`` (nothing sent) or ``RuntimeError``
naming the HTTP outcome; and no secret, Basic credential, URL path or query ever appears in log
records or error messages.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import sys
from unittest.mock import patch

import atheris
import httpx

with atheris.instrument_imports(
    include=["hegemony_notification_core_transports", "hegemony_notification_webhook_presets"]
):
    from hegemony_notification_core_transports import outgoing_webhook
    from hegemony_notification_sdk import NotificationSendContext
    from hegemony_notification_webhook_presets.presets import PRESETS

PRESET_CONFIGS = {preset.destination_type: preset.build_config for preset in PRESETS}
SECRETS = {
    "{{ secret('bearer') }}": "synthetic-bearer-secret",
    "{{ secret('basic') }}": "synthetic-basic-secret",
    "{{ secret('header') }}": "synthetic-header-secret",
    "{{ secret('signing') }}": "synthetic-signing-secret",
}
# Every value that must stay out of diagnostics contains this marker; fuzzed text is
# scrubbed of it so a hit always means a leak, not an echo of the input.
MARKER = "synthetic"
# "/hook/" keeps the marker out of the authority even when the fuzzed part ends in "/".
PRIVATE_SUFFIX = "/hook/synthetic-path?sig=synthetic-query#synthetic-fragment"
TOKEN_CHARS = frozenset(
    "!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
)
# A URL part that every URL parser accepts as is: lowercase host labels, an optional
# short port and a plain path. Sends to it must not be refused.
PLAIN_URL = re.compile(
    r"https?://[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*"
    r"(?::[1-9][0-9]{0,3})?(?:/[A-Za-z0-9._~-]*)*"
)
# 0-9: response per attempt; "connect"/"timeout" raise the matching httpx error.
OUTCOMES = (200, 204, 302, 400, 404, 429, 500, 503, "connect", "timeout")
TEMPLATE_EXPRESSION = re.compile(r"\{\{.*?\}\}")
RENDER_SLOT = re.compile(r"\{\{ (title|body) \}\}")
REAL_ASYNC_CLIENT = httpx.AsyncClient


class Services:
    """Offline ``NotificationServices``: fixed secrets, one-pass template substitution."""

    def __init__(self, template_values: dict[str, str]) -> None:
        self.template_values = {**SECRETS, **template_values}

    def validate_secret_ref(self, ref, *, field_name, required=False):
        if not isinstance(ref, str) or not ref.strip():
            if required:
                raise ValueError(f"{field_name} is required")
            return None
        return ref

    async def resolve_secret_ref(self, ref, *, source):
        return self.template_values[ref]

    def render_message(self, template, *, title, body, escape_json_strings=False):
        values = {"title": title, "body": body}

        def value(match: re.Match[str]) -> str:
            text = values[match[1]]
            return json.dumps(text)[1:-1] if escape_json_strings else text

        return RENDER_SLOT.sub(value, template)

    async def render_template(self, template):
        return TEMPLATE_EXPRESSION.sub(lambda match: self.template_values[match[0]], template)

    def contains_template(self, value):
        return "{{" in value


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


RECORDS = Records()
LOGGER = logging.getLogger(outgoing_webhook.__name__)
LOGGER.addHandler(RECORDS)
LOGGER.setLevel(logging.DEBUG)
LOGGER.propagate = False


def _scrub(text: str) -> str:
    return re.sub(MARKER, "scrubbed", text, flags=re.IGNORECASE)


def _expected_reason(outcome) -> str:
    """Independent model of how the transport summarizes the last failure."""
    if outcome == "connect":
        return "connection failed"
    if outcome == "timeout":
        return "request timeout"
    status, content = outcome
    if 300 <= status < 400:
        return f"HTTP {status}: redirect not followed"
    try:
        payload = json.loads(content)
    except (ValueError, RecursionError):
        # The transport catches any parse failure, deep nesting included.
        payload = None
    detail = None
    if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
        detail = payload["detail"].strip() or None
    if detail is None:
        detail = content.decode("utf-8", errors="replace").strip()[:160] or None
    return f"HTTP {status}: {detail}" if detail else f"HTTP {status}"


@atheris.instrument_func
def test_one_input(data: bytes) -> None:
    """Send once with fuzzed run data and endpoint behaviour, then check every oracle."""
    options = [(byte - ord("0")) for byte in data[:8].ljust(8, b"0")]
    destination, template_kind, auth_kind, signing_kind, retry_count = (
        options[0] % 4,
        options[1] % 3,
        options[2] % 4,
        options[3] % 6,
        options[4] % 4,
    )
    outcome_kinds = [OUTCOMES[option % len(OUTCOMES)] for option in options[5:8]]
    fields = data[8:16384].decode("utf-8", errors="surrogateescape").split("\0", 4)
    url_part, response_text, auth_field, title, body = [*map(_scrub, fields), "", "", "", ""][:5]
    response_body = response_text.encode("utf-8", errors="surrogateescape")

    template_values: dict[str, str] = {}
    if destination == 2:
        config = PRESET_CONFIGS["webex_incoming_webhook"]({"webhook_token": "{{ secret('w') }}"})
        template_values["{{ secret('w') }}"] = "synthetic-webex-" + url_part
    elif destination == 3:
        config = PRESET_CONFIGS["teams_power_automate"]({"url": "{{ secret('teams') }}"})
        template_values["{{ secret('teams') }}"] = url_part + PRIVATE_SUFFIX
    elif destination == 1 and "{{" not in url_part:
        config = {"url": url_part + PRIVATE_SUFFIX}
    else:
        config = {"url": "{{ vars.endpoint }}" + PRIVATE_SUFFIX}
        template_values["{{ vars.endpoint }}"] = url_part
    if destination < 2 and template_kind == 1:
        config["payload_template"] = "Alert {{ title }}: {{ body }}"
    elif destination < 2 and template_kind == 2:
        config["payload_template"] = ' \n\t{"text": "{{ title }}: {{ body }}"}'
    config["retry_count"] = retry_count
    config["retry_backoff_seconds"] = 1

    expected_auth: str | None = None
    custom_header: str | None = None
    if auth_kind == 1:
        config.update(auth_type="bearer", auth_token_ref="{{ secret('bearer') }}")
        expected_auth = "Bearer synthetic-bearer-secret"
    elif auth_kind == 2:
        config.update(auth_type="basic", auth_username=auth_field)
        config["auth_password_ref"] = "{{ secret('basic') }}"
        credentials = auth_field + ":synthetic-basic-secret"
        if not any("\ud800" <= char <= "\udfff" for char in credentials):
            expected_auth = "Basic " + base64.b64encode(credentials.encode()).decode()
    elif auth_kind == 3:
        config.update(auth_type="custom_header", auth_header_name=auth_field)
        config["auth_header_value_ref"] = "{{ secret('header') }}"
        if auth_field and set(auth_field) <= TOKEN_CHARS:
            custom_header = auth_field
    auth_valid = auth_kind < 2 or expected_auth is not None or custom_header is not None
    # 1: body, 2: timestamp.body, 3: body plus a timestamp header; 4 and 5 are invalid:
    # an unsupported algorithm, and timestamp.body without a timestamp header.
    if signing_kind:
        config["signing"] = {
            "secret_ref": "{{ secret('signing') }}",
            "signature_header": "X-Synthetic-Signature",
            "prefix": "sha256=",
            "signed_content": "timestamp_dot_body" if signing_kind in (2, 5) else "body",
        }
        if signing_kind in (2, 3):
            config["signing"]["timestamp_header"] = "X-Synthetic-Timestamp"
        if signing_kind == 4:
            config["signing"]["algorithm"] = "hmac-md5"
    config_valid = auth_valid and signing_kind < 4
    basic_credential = (expected_auth or "").removeprefix("Basic ") if auth_kind == 2 else ""
    # Known good without the transport's help: a direct URL, the default JSON payload.
    plainly_valid = (
        config_valid
        and destination < 2
        and template_kind == 0
        and PLAIN_URL.fullmatch(url_part) is not None
    )

    requests: list[httpx.Request] = []
    calls: list[object] = []
    waits: list[float] = []
    events: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if not request.url.host:
            # As httpx's real transport does; the mock would otherwise "deliver" it.
            raise httpx.UnsupportedProtocol("synthetic: request URL has no host")
        outcome = outcome_kinds[min(len(requests), len(outcome_kinds) - 1)]
        requests.append(request)
        if outcome == "connect":
            calls[-1] = outcome
            raise httpx.ConnectError("synthetic connect failure", request=request)
        if outcome == "timeout":
            calls[-1] = outcome
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        calls[-1] = (outcome, response_body)
        return httpx.Response(outcome, content=response_body)

    class Client(REAL_ASYNC_CLIENT):
        def __init__(self, **kwargs) -> None:
            # Popped outside an assert, so the check also holds under python -O.
            verify = kwargs.pop("verify", None)
            if verify is not True:
                raise AssertionError("TLS verification was disabled")
            if kwargs.get("follow_redirects") is not False:
                raise AssertionError("redirects are followed")
            super().__init__(transport=httpx.MockTransport(respond), **kwargs)

        async def request(self, *args, **kwargs):
            calls.append(None)
            events.append("request")
            try:
                return await super().request(*args, **kwargs)
            except Exception as exc:
                if calls[-1] is None:
                    calls[-1] = exc
                raise

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        events.append("sleep")

    ctx = NotificationSendContext(
        config=config, title=title, body=body, services=Services(template_values)
    )
    RECORDS.messages.clear()
    error: Exception | None = None
    with (
        patch.object(outgoing_webhook.httpx, "AsyncClient", Client),
        patch.object(outgoing_webhook.asyncio, "sleep", sleep),
    ):
        try:
            asyncio.run(outgoing_webhook.send(ctx))
        except (ValueError, RuntimeError) as exc:
            error = exc

    if not config_valid:
        # Auth and signing are resolved before any request, so a bad setup is refused.
        assert isinstance(error, ValueError), f"invalid auth or signing accepted: {error!r}"
    if plainly_valid:
        assert not isinstance(error, ValueError), f"refused a plainly valid send: {error!r}"
    if isinstance(error, ValueError):
        assert not requests, "a request was sent although the send was refused"
        if destination == 2 and config_valid and not calls:
            raise AssertionError(f"refused a valid webex configuration: {error!r}")
    for message in RECORDS.messages:
        assert MARKER not in message.lower(), message
        # The Base64 credential is as reusable as the password, but has no marker in it.
        assert not basic_credential or basic_credential not in message, message
    if error is None or isinstance(error, ValueError):
        assert MARKER not in str(error).lower(), str(error)
    if isinstance(error, ValueError):
        return

    for request in requests:
        assert request.url.scheme in ("http", "https"), request.url
        assert request.url.userinfo == b"", "URL credentials reached the request"
        if destination == 2:
            # Whatever the token holds, it stays in the path (dot segments may move it).
            assert (request.url.scheme, request.url.host) == ("https", "webexapis.com")
            assert request.url.port is None, request.url
        if (custom_header or "").lower() != "authorization":
            assert request.headers.get("Authorization") == expected_auth, request.headers
        if custom_header is not None and custom_header.lower() not in (
            "content-type",
            "x-synthetic-signature",
            "x-synthetic-timestamp",
        ):
            assert request.headers[custom_header] == "synthetic-header-secret"
        content = request.content
        if destination == 2:
            assert json.loads(content) == {"markdown": f"**{title}**\n\n{body}"}
        elif destination == 3:
            card = json.loads(content)["attachments"][0]["content"]["body"]
            assert [card[0]["text"], card[1]["text"]] == [title, body]
        elif template_kind == 1:
            assert content == f"Alert {title}: {body}".encode()
        elif template_kind == 2:
            assert json.loads(content) == {"text": f"{title}: {body}"}
        else:
            assert json.loads(content) == {"title": title, "body": body}
        if signing_kind:
            message = content
            timestamp = request.headers.get("X-Synthetic-Timestamp", "")
            assert timestamp.isdigit() == (signing_kind >= 2), request.headers
            if signing_kind == 2:
                message = timestamp.encode() + b"." + content
            signature = hmac.new(b"synthetic-signing-secret", message, hashlib.sha256)
            assert request.headers["X-Synthetic-Signature"] == "sha256=" + signature.hexdigest()

    # Retry policy: a 2xx, 3xx or 4xx other than 429 ends delivery; anything else is
    # retried with backoff (the scripted 429 has no Retry-After, so the backoff applies).
    def final(call: object) -> bool:
        return isinstance(call, tuple) and 200 <= call[0] < 500 and call[0] != 429

    assert calls and len(calls) <= retry_count + 1, calls
    assert not any(final(call) for call in calls[:-1]), calls
    assert waits == [2**attempt for attempt in range(len(calls) - 1)], waits
    # Every sleep sits between a failed attempt and the next one.
    assert events == ["request"] + ["sleep", "request"] * (len(calls) - 1), events
    last = calls[-1]
    if isinstance(last, tuple) and 200 <= last[0] < 300:
        assert error is None, error
        return
    assert isinstance(error, RuntimeError), error
    assert final(last) or len(calls) == retry_count + 1, calls
    reason = type(last).__name__ if isinstance(last, Exception) else _expected_reason(last)
    prefix = f"Outgoing webhook delivery failed after {len(calls)} attempt(s) to "
    summary, suffix = str(error), f" ({reason})"
    assert summary.startswith(prefix) and summary.endswith(suffix), (summary, reason)
    label = summary[len(prefix) :]
    assert label.startswith(("http://", "https://", "<redacted> (")), summary
    # The provider's own reply may echo anything; everything else must be redacted.
    assert MARKER not in summary[: -len(suffix)].lower(), summary
    assert not basic_credential or basic_credential not in summary[: -len(suffix)], summary


if __name__ == "__main__":
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
