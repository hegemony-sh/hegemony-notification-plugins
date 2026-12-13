#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Build email notifications from untrusted run data and parse what would go on the wire.

The subject and body come from run data. The input is three option bytes (each read as
``(byte - ord("0")) % n``: To count, Cc count, SMTP flattening mode) followed by the
UTF-8 subject, a NUL, and the body (invalid bytes become lone surrogates). The message
is flattened with aiosmtplib's own helpers, as its ``send`` would, but nothing is sent.
Oracles: no header can be injected (the parsed message has exactly the expected headers,
envelope sender and recipients); subject and body round-trip, the body in the plain-text
part and, escaped, in the HTML part; refusals are ``ValueError``
and only for text that cannot be a single header line or encoded at all; the SMTP
password never appears in log records.
"""

import asyncio
import html
import logging
import re
import sys
from unittest.mock import patch

import atheris

# The stdlib email package folds and encodes the headers, so it is instrumented too.
with atheris.instrument_imports(
    include=["hegemony_notification_core_transports", "aiosmtplib", "email"]
):
    import email.policy
    from email.parser import BytesParser

    from aiosmtplib.email import extract_recipients, extract_sender, flatten_message

    from hegemony_notification_core_transports import email as email_transport
    from hegemony_notification_sdk import NotificationSendContext

SENDER = "noreply@example.com"
PASSWORD = "synthetic-smtp-secret"
# The top-level headers of the multipart/alternative message; each part carries its own
# Content-Type and Content-Transfer-Encoding.
EXPECTED_HEADERS = [
    "Content-Type",
    "Date",
    "From",
    "MIME-Version",
    "Message-ID",
]
SURROGATE = re.compile("[\ud800-\udfff]")


class Services:
    """Offline ``NotificationServices``: literals pass through, one fixed secret."""

    def validate_secret_ref(self, ref, *, field_name, required=False):
        if not isinstance(ref, str) or not ref.strip():
            if required:
                raise ValueError(f"{field_name} is required")
            return None
        return ref

    async def resolve_secret_ref(self, ref, *, source):
        return PASSWORD if ref == "{{ secret('smtp') }}" else ref


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


RECORDS = Records()
LOGGER = logging.getLogger(email_transport.__name__)
LOGGER.addHandler(RECORDS)
LOGGER.setLevel(logging.DEBUG)
LOGGER.propagate = False


@atheris.instrument_func
def test_one_input(data: bytes) -> None:
    """Send one email to a capturing fake and check the flattened message."""
    options = [(byte - ord("0")) for byte in data[:3].ljust(3, b"0")]
    to_addrs = [f"ops{index}@example.com" for index in range(options[0] % 3 + 1)]
    cc_addrs = [f"audit{index}@example.com" for index in range(options[1] % 3)]
    utf8, seven_bit = bool(options[2] & 1), bool(options[2] & 2)
    text = data[3:16384].decode("utf-8", errors="surrogateescape")
    title, _, body = text.partition("\0")
    title = re.sub("synthetic", "scrubbed", title, flags=re.IGNORECASE)

    config = {
        "to": to_addrs,
        "cc": cc_addrs,
        "from": SENDER,
        "smtp_host_ref": "smtp.example",
        "smtp_username_ref": "mailer",
        "smtp_password_ref": "{{ secret('smtp') }}",
    }
    wire: list[tuple[str | None, list[str], bytes, dict]] = []

    async def send(message, **kwargs):
        # What aiosmtplib.send does with a message object before talking SMTP.
        sender, recipients = extract_sender(message), extract_recipients(message)
        raw = flatten_message(message, utf8=utf8, cte_type="7bit" if seven_bit else "8bit")
        wire.append((sender, recipients, raw, kwargs))

    ctx = NotificationSendContext(config=config, title=title, body=body, services=Services())
    RECORDS.messages.clear()
    refusal: ValueError | None = None
    with patch("aiosmtplib.send", send):
        try:
            asyncio.run(email_transport.send(ctx))
        except ValueError as exc:
            refusal = exc
    # The password is resolved before the subject is checked, so refusals are checked too.
    for message in RECORDS.messages:
        assert "synthetic" not in message.lower(), message
    if refusal is not None:
        # A subject spanning several lines, or text that is not encodable at all.
        assert len(title.splitlines()) > 1 or SURROGATE.search(title + body), repr(refusal)
        assert PASSWORD not in str(refusal) or PASSWORD in body, repr(refusal)
        assert not wire, "refused after the message was handed to SMTP"
        return

    [(sender, recipients, raw, kwargs)] = wire
    assert sender == SENDER and recipients == to_addrs + cc_addrs, (sender, recipients)
    assert kwargs["password"] == PASSWORD and kwargs["username"] == "mailer"
    expected = sorted(EXPECTED_HEADERS + ["To", "Subject"] + (["Cc"] if cc_addrs else []))
    # Raw check first, independent of the parser: every header line is a known field or
    # a folded continuation, with no bare CR or LF anywhere in the header block.
    head, separator, _ = raw.partition(b"\r\n\r\n")
    assert separator, raw[:400]
    for line in head.split(b"\r\n"):
        assert b"\r" not in line and b"\n" not in line, line
        assert line[:1] in (b" ", b"\t") or line.partition(b":")[0].decode() in expected, line

    parsed = BytesParser(policy=email.policy.default).parsebytes(raw)
    assert sorted(parsed.keys()) == expected, (parsed.keys(), raw[:400])
    assert parsed.defects == [], parsed.defects
    assert [a.addr_spec for a in parsed["To"].addresses] == to_addrs
    if cc_addrs:
        assert [a.addr_spec for a in parsed["Cc"].addresses] == cc_addrs
    assert parsed.get_content_type() == "multipart/alternative", raw[:400]
    plain, rich = parsed.iter_parts()
    assert plain.get_content_type() == "text/plain" and rich.get_content_type() == "text/html"
    if "=?" not in title and not SURROGATE.search(title):
        # Text that looks like an RFC 2047 encoded word is decoded by any reader, and
        # undecodable input bytes travel as unknown-8bit. Folding may change whitespace
        # (CPython 3.12.3 even drops a space between two encoded words).
        subject = str(parsed["Subject"])
        assert "".join(subject.split()) == "".join(title.split()), (title, subject, raw[:400])
    lines = body.encode().splitlines()
    expected_body = b"\n".join(lines).decode() + "\n"
    assert plain.get_content().replace("\r\n", "\n") == expected_body, raw[-400:]
    # The HTML part is the same text, escaped: no markup from run data, and unescaping its
    # <pre> gives the body back.
    rendered = rich.get_content().replace("\r\n", "\n")
    pre = re.fullmatch(r"(?s).*?<pre[^>]*>(.*)</pre>\n</body></html>\n", rendered)
    assert pre is not None, rendered[:400]
    assert "<" not in pre[1] and ">" not in pre[1], pre[1][:400]
    unescaped = html.unescape(pre[1])
    assert unescaped.splitlines() == body.splitlines(), (unescaped[:400], body[:400])


if __name__ == "__main__":
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
