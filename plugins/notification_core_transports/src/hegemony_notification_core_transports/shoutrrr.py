# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shoutrrr transport: send via the ``shoutrrr`` CLI using a raw service URL.

Shoutrrr supports many services (Discord, Slack, Teams, Telegram, …) via URL config. The
URL is supplied as a secret reference and resolved by the host at send time.

The URL holds the service's credentials, so it never goes on the command line, where any
user of the host could read it from the process list: the binary reads it from the
``SHOUTRRR_URL`` environment variable, and the message from standard input.
"""

import asyncio
import logging
import os
import re
import shutil
from urllib.parse import quote, quote_plus, unquote, unquote_plus, urlsplit

from hegemony_notification_sdk import NotificationSendContext

logger = logging.getLogger(__name__)

DEFAULT_SHOUTRRR_TIMEOUT_SECONDS = 30
_REDACTED = "<redacted>"
# Characters that can continue a URL token. A secret this short or shorter is
# redacted only where it stands alone, so a short token ("k9X2q") goes without
# garbling the words around it; a longer one is redacted wherever it appears,
# even glued to text (Telegram's ``/bot<token>/``).
_TOKEN_CHARS = "A-Za-z0-9._~%+-"
_SHORT_SECRET_LENGTH = 6

# The services whose notification has a title of its own, apart from the text: Shoutrrr
# puts ``send --title`` into that field. Every other service gets the title on the
# message's first line, as one text, because it either has no title (Shoutrrr would refuse
# the unknown ``title`` param, as wecom, pagerduty and mqtt do, or drop it, as generic's
# plain-text body does) or only prepends it to the text in its own layout (Mattermost,
# Matrix, Zulip, Twilio), or turns the message into another format (Slack attachments,
# Discord embeds, Telegram HTML).
_TITLED_SERVICES = frozenset({"bark", "gotify", "join", "ntfy", "pushbullet", "pushover", "smtp"})
# generic has a title only in its JSON template, as a key next to the message.
_GENERIC_TITLED_TEMPLATE = "json"
# URL query keys that already set the title; the URL's own title then wins, as before.
_TITLE_KEYS = {"title", "subject"}
# Lines the binary prints to stderr when it reads the message from stdin; not an error.
_STDIN_NOTICE = re.compile(r"^(Reading from STDIN\.\.\.|Read \d+ byte\(s\))$")


def _spellings(value: str) -> set[str]:
    """``value`` as Shoutrrr may print it: raw, decoded and re-encoded."""
    forms = {value, unquote(value), unquote_plus(value)}
    for form in list(forms):
        forms |= {quote(form, safe=""), quote(form, safe="/"), quote_plus(form)}
    return forms


def _url_secrets(url: str) -> list[str]:
    """The parts of a Shoutrrr URL that can hold a credential, longest first.

    Shoutrrr's errors quote the request it made, and services put the URL's
    tokens into that request's URL (a webhook path, ``/bot<token>/``, a query),
    re-encoded. Any userinfo, path segment or query value can be a token, however
    short, so all of them are redacted.
    """
    fragments = {url}
    try:
        parsed = urlsplit(url)
        # A host without a dot is no DNS name but a token (Slack's legacy first
        # part, Pushover's user key).
        # ``hostname`` is lower-cased, so take the host as written.
        written_host = parsed.netloc.rpartition("@")[2].partition(":")[0]
        host = written_host if written_host and "." not in written_host else None
        for part in (parsed.username, parsed.password, host):
            if part:
                fragments.add(part)
                # Services rebuild a joined token (Slack's ``T-B-X``) as path
                # segments, so its long parts are secrets on their own.
                fragments.update(
                    piece for piece in re.split(r"[-/:]", part) if len(piece) > _SHORT_SECRET_LENGTH
                )
        fragments.update(parsed.path.split("/"))
        for pair in parsed.query.split("&"):
            fragments.add(pair.partition("=")[2])
    except ValueError:
        # An unparsable URL still has its whole text redacted (``fragments`` starts
        # with it); there are just no parts to pick out of it.
        pass
    spelled = {form for fragment in fragments if fragment for form in _spellings(fragment)}
    return sorted((f for f in spelled if f), key=len, reverse=True)


def _redact(text: str, url: str) -> str:
    for fragment in _url_secrets(url):
        if len(fragment) > _SHORT_SECRET_LENGTH:
            text = text.replace(fragment, _REDACTED)
        else:
            pattern = rf"(?<![{_TOKEN_CHARS}]){re.escape(fragment)}(?![{_TOKEN_CHARS}])"
            text = re.sub(pattern, _REDACTED, text)
    return text


def _sends_title_separately(url: str) -> bool:
    """Whether the URL's service shows a title of its own that the URL does not set."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    service = parsed.scheme.lower().partition("+")[0]
    # Shoutrrr decodes the query before it reads it, and takes a key's first value.
    query: dict[str, str] = {}
    for pair in parsed.query.split("&"):
        key, _, value = pair.partition("=")
        query.setdefault(unquote_plus(key).lower(), unquote_plus(value))
    if service == "generic":
        # The JSON payload puts the title and the body under their own keys; when the
        # URL names one key for both, the body overwrites the title.
        titled = query.get("template", "").lower() == _GENERIC_TITLED_TEMPLATE and query.get(
            "titlekey", "title"
        ) != query.get("messagekey", "message")
    else:
        titled = service in _TITLED_SERVICES
    return titled and not query.keys() & _TITLE_KEYS


def _error_text(stderr: bytes, stdout: bytes) -> str:
    lines = [line for line in stderr.decode().splitlines() if not _STDIN_NOTICE.match(line)]
    return "\n".join(lines).strip() or stdout.decode().strip()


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
    binary = _get_shoutrrr_binary()
    # "--message -" reads the message from stdin; the URL comes from SHOUTRRR_URL.
    cmd = [binary, "send", "--message", "-"]
    # A title field holds one line (ntfy sends it as an HTTP header), so a title with a
    # line break stays in the text. With no body the title stays in the text too:
    # services such as Gotify refuse an empty message.
    separate = title and body and "\n" not in title and "\r" not in title
    if separate and _sends_title_separately(url):
        # "=" keeps a title that starts with "-" from being read as a flag.
        cmd.append(f"--title={title}")
        message = body
    else:
        message = f"{title}\n\n{body}"
    logger.debug("Executing shoutrrr: %s send (URL from the environment)", binary)
    timeout = DEFAULT_SHOUTRRR_TIMEOUT_SECONDS

    try:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "SHOUTRRR_URL": url},
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(message.encode()), timeout=timeout
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            raise TimeoutError(f"Shoutrrr command timed out after {timeout}s") from None

        if process.returncode != 0:
            error_msg = _redact(_error_text(stderr, stdout), url)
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
