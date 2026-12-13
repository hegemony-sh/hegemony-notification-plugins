# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shoutrrr transport: send via the ``shoutrrr`` CLI using a raw service URL.

Shoutrrr supports many services (Discord, Slack, Teams, Telegram, …) via URL config. The
URL is supplied as a secret reference and resolved by the host at send time.
"""

import asyncio
import logging
import os
import shutil
from urllib.parse import parse_qsl, unquote, urlsplit

from hegemony_notification_sdk import NotificationSendContext

logger = logging.getLogger(__name__)

DEFAULT_SHOUTRRR_TIMEOUT_SECONDS = 30
# Path segments and query values shorter than this are left in error messages:
# they are words such as "hooks" or "yes", not credentials.
_MIN_REDACTED_LENGTH = 6
_REDACTED = "<redacted>"


def _url_secrets(url: str) -> list[str]:
    """The parts of a Shoutrrr URL that can hold a credential, longest first.

    Shoutrrr's errors quote the request it made, and services put the URL's
    tokens into that request's URL (a webhook path, ``/bot<token>/``, a query).
    """
    fragments = {url}
    try:
        parsed = urlsplit(url)
        fragments.update(
            part for part in (parsed.username, parsed.password) if part and len(part) >= 3
        )
        fragments.update(
            segment for segment in parsed.path.split("/") if len(segment) >= _MIN_REDACTED_LENGTH
        )
        fragments.update(
            value for _, value in parse_qsl(parsed.query) if len(value) >= _MIN_REDACTED_LENGTH
        )
    except ValueError:
        # An unparsable URL still has its whole text redacted (``fragments`` starts
        # with it); there are just no parts to pick out of it.
        pass
    fragments |= {unquote(fragment) for fragment in fragments}
    return sorted((f for f in fragments if f), key=len, reverse=True)


def _redact(text: str, url: str) -> str:
    for fragment in _url_secrets(url):
        text = text.replace(fragment, _REDACTED)
    return text


def _get_shoutrrr_binary() -> str:
    """Find the shoutrrr binary in PATH or common container locations."""
    binary = shutil.which("shoutrrr")
    if binary:
        return binary
    for path in ("/usr/local/bin/shoutrrr", "/usr/bin/shoutrrr", "/app/shoutrrr"):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise FileNotFoundError(
        "shoutrrr binary not found. Ensure it is installed and in PATH. "
        "Download from: https://github.com/nicholas-fedor/shoutrrr/releases"
    )


async def send(ctx: NotificationSendContext) -> None:
    """Send a notification via the Shoutrrr CLI."""
    config, title, body, services = ctx.config, ctx.title, ctx.body, ctx.services

    url_ref = config.get("url_secret")
    if isinstance(url_ref, str):
        url_ref = url_ref.strip() or None
    url_ref = services.validate_secret_ref(url_ref, field_name="url_secret", required=True)
    assert url_ref is not None

    url = await services.resolve_secret_ref(url_ref, source="notification.shoutrrr")
    if not url:
        raise ValueError(
            f"Could not resolve '{url_ref}' - ensure the referenced secret exists "
            "(environment variable, file, or dynamic backend)."
        )

    # Title/body (incl. any per-destination override) are finalized by the host before
    # dispatch; the transport just renders them.
    message = f"{title}\n\n{body}"

    binary = _get_shoutrrr_binary()
    cmd = [binary, "send", "--url", url, "--message", message]
    logger.debug("Executing shoutrrr: %s send --url <redacted> <message>", binary)
    timeout = DEFAULT_SHOUTRRR_TIMEOUT_SECONDS

    try:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise TimeoutError(f"Shoutrrr command timed out after {timeout}s") from None

        if process.returncode != 0:
            error_msg = _redact(stderr.decode().strip() or stdout.decode().strip(), url)
            raise RuntimeError(f"Shoutrrr failed (exit {process.returncode}): {error_msg}")

        logger.info("Shoutrrr notification sent successfully via %s", url_ref)
    except FileNotFoundError as err:
        raise FileNotFoundError(
            f"shoutrrr binary not found at {binary}. Ensure it is installed."
        ) from err


CONFIG_SCHEMA = {
    "type": "object",
    "required": ["url_secret"],
    "properties": {
        "url_secret": {
            "type": "string",
            "x_secret_ref": True,
            "title": "Shoutrrr URL (secret reference)",
        },
    },
}
