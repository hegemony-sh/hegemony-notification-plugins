# SPDX-FileCopyrightText: 2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Generate deterministic raw UTF-8 seed inputs; no external data or credentials."""

import hashlib
import sys
from pathlib import Path

SOURCES = {
    "webhook_url_fuzzer": "hegemony_notification_core_transports.outgoing_webhook",
    "webhook_send_fuzzer": (
        "hegemony_notification_core_transports.outgoing_webhook,"
        "hegemony_notification_webhook_presets"
    ),
    "email_message_fuzzer": "hegemony_notification_core_transports.email",
}

SEEDS = {
    "webhook_url_fuzzer": [
        "https://webhook.example/path?token=synthetic-query",
        "https://synthetic-user:synthetic-password@/private-path",
        "https://[::1]/path",
        "https://host.example:99999/path",
        "https://host.example:abc/path",
        "https://host.example:0/path",
        "file:///tmp/example",
        "synthetic-user:synthetic-password@example.com/private",
        "HTTPS://webhook.example/private",
        "https://[invalid/",
        "https://webhook.example/path\r\n",
        "https://:80/private-path",
        "https://webhook.example\\@other.example/",
        "https://synthetic-user\t@webhook.example/",
        "https://webhook%40other.example/",
    ],
    # Eight option digits (destination, payload template, auth, signing, retries and
    # three per-attempt outcomes), then URL part, response, auth field, title and body.
    "webhook_send_fuzzer": [
        "00000000https://hooks.example\0\0\0Deploy failed on web-1\0Task output:\nstatus=1",
        '11110000https://hooks.example/api\0\0\0Alert "quoted"\0line1\r\nline2 \\ end',
        '02220000https://hooks.example\0\0ops-bot\0žluťoučký\0{"injected": true}',
        "20330000webhook-token\0\0X-Api-Key\0Title\0Body",
        "20000000../../../other#fragment\0\0\0Title\0Body",
        '30002670https://hooks.example:8443\0{"detail": "rate limited"}\0\0T\0B',
        "00003899https://hooks.example\0\0\0T\0B",
        '00000300https://hooks.example\0{"detail": "  invalid payload  "}\0\0T\0B',
        "00001660https://hooks.example\0<html>Bad gateway</html>\0\0T\0B",
        "00000400https://hooks.example\0\0\0T\0B",
        "00000000https://synthetic-user:pw@hooks.example\0\0\0T\0B",
        "10000000ftp://hooks.example\0\0\0T\0B",
        "00330000https://hooks.example\0\0bad header\0T\0B",
        "00000000https://:\0\0\0T\0B",
        "00040000https://hooks.example\0\0\0T\0B",
        "00050000https://hooks.example\0\0\0T\0B",
        # An error reply nested too deeply for json.loads still gets a summary.
        "00000600https://hooks.example\0" + "[" * 16000 + "\0\0T\0B",
    ],
    # Three option digits (To count, Cc count, SMTP flattening mode), subject, NUL, body.
    "email_message_fuzzer": [
        "000Deploy failed on web-1\0Task output:\nok\n",
        '123Subject with ž and "quotes"\0line1\r\nline2\r.\r\nFrom the start\n',
        "000Injected\r\nBcc: attacker@example.net\0body",
        "010Trailing newline\n\0body",
        "002=?utf-8?q?Encoded_word?=\0body",
        "001" + "word " * 40 + "\0" + "x" * 1200,
        "003 separator\0 paragraph\x0bvertical tab",
        "000\0",
    ],
}


def seed_corpus(root: Path) -> None:
    """Add deterministic regression inputs without replacing discovered corpus files."""
    for name, seeds in SEEDS.items():
        directory = root / name
        directory.mkdir(parents=True, exist_ok=True)
        for seed in seeds:
            data = seed.encode("utf-8")
            (directory / hashlib.sha256(data).hexdigest()).write_bytes(data)


if __name__ == "__main__":
    seed_corpus(Path(sys.argv[1]))
