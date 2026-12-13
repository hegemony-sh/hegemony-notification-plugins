# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What the Hegemony worker does with a notification plugin, replayed against a live service.

The worker loads every plugin from the ``hegemony.notification_providers`` entry
points, rewrites a preset's config onto its base transport, and calls the
transport's ``send`` with a :class:`NotificationSendContext` whose services
resolve secret references and splice message templates. :class:`PluginHost`
does the same with the installed wheels, and :class:`HostServices` behaves like
the worker's ``WorkerNotificationServices`` (``apps/worker/notifications/`` in the
platform repository): ``{{ secret('name') }}`` resolves from a mapping, a literal
passes through, and ``render_message`` splices title and body textually,
JSON-escaping them for JSON payload templates.

Every target's integration module subclasses :class:`NotificationTargetContract`,
so every service runs the same flows. A subclass provides one fixture,
``target``, an object with:

- ``destination_type``: the type the host is asked to send to
- ``config()``: a destination config that delivers to the live service; it may
  hold ``{{ secret('…') }}`` references, resolved from ``secrets``
- ``secrets``: the secret mapping the host resolves references from
- ``expected(title, body)``: the :class:`Received` the service should show for
  that title and body. Declared, not detected, so a transport that starts
  dropping the title or mangling the body fails.
- ``async received(marker)``: every message the service holds whose text
  contains ``marker``, oldest first. It returns at once; the contract polls.
- ``rejected_config()``: a config the service refuses (a wrong password or
  token), or ``None`` when the service takes anything.

Tests that only make sense for one service stay in that service's module.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any, Protocol

import pytest

from hegemony_notification_sdk import (
    NOTIFICATION_PLUGIN_ENTRY_POINT_GROUP,
    SDK_ABI_VERSION,
    NotificationSendContext,
)

# How long a delivered message may take to show up, and how long the tests wait
# to be sure a refused one never does.
ARRIVAL_TIMEOUT_S = 15.0
ABSENCE_WAIT_S = 2.0

# Characters that break naive escaping in each format the transports emit:
# JSON (quotes, backslash, braces), HTML/XML (angle brackets, ampersand), SMTP
# headers and URLs (non-ASCII), and Markdown (asterisks, underscores).
SPECIAL_TITLE = 'Žluťoučký kůň — deploy "core-1" <ok> & 50% {done} \\ ✓'
SPECIAL_BODY = (
    "Line one: příliš žluťoučký kůň\n"
    'Line two: {"key": "value", "list": [1, 2]}\n'
    "Line three: <b>not html</b> & *not markdown* _either_ \\n stays literal\n"
    "Line four: emoji 🚀 and tab\there"
)


def new_marker() -> str:
    """A token no other test uses; letters and digits only, so every search finds it."""
    return f"it{uuid.uuid4().hex[:16]}"


@dataclass(frozen=True)
class Received:
    """A message as the service shows it: its title (``None`` where it has none) and text."""

    title: str | None
    text: str
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


# --- the host side ------------------------------------------------------------------------

_SECRET_CALL = re.compile(r"{{\s*secret\(\s*'([^']*)'\s*\)\s*}}")
# One pattern for both placeholders, so a single pass substitutes each by which
# one matched: a title holding "{{ body }}" stays literal text.
_MESSAGE_PLACEHOLDER_RE = re.compile(r"{{\s*(title|body)\s*}}")


class HostServices:
    """``NotificationServices`` as the worker provides them, with secrets from a mapping."""

    def __init__(self, secrets: dict[str, str] | None = None) -> None:
        self.secrets = dict(secrets or {})

    def contains_template(self, value: str) -> bool:
        return "{{" in value or "{%" in value

    def validate_secret_ref(
        self, ref: Any, *, field_name: str, required: bool = False
    ) -> str | None:
        if ref is None or (isinstance(ref, str) and not ref.strip()):
            if required:
                raise ValueError(f"'{field_name}' is required")
            return None
        if not isinstance(ref, str):
            raise ValueError(f"'{field_name}' must be a string")
        if re.search(r"\b(env|file)\s*\(", ref):
            raise ValueError(f"'{field_name}' may not use env() or file()")
        return ref

    async def render_template(self, template: str) -> str:
        def substitute(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in self.secrets:
                raise ValueError(f"secret '{name}' does not exist")
            return self.secrets[name]

        return _SECRET_CALL.sub(substitute, template)

    async def resolve_secret_ref(self, ref: str | None, *, source: str) -> str | None:
        if ref is None:
            return None
        if not self.contains_template(ref):
            return ref
        try:
            return await self.render_template(ref)
        except ValueError:
            return None

    def render_message(
        self, template: str, *, title: str, body: str, escape_json_strings: bool = False
    ) -> str:
        # The worker's splice_destination_message: textual, one combined pass, no
        # Jinja. A placeholder inside a substituted value is never expanded again.
        values = {
            "title": json.dumps(title)[1:-1] if escape_json_strings else title,
            "body": json.dumps(body)[1:-1] if escape_json_strings else body,
        }
        return _MESSAGE_PLACEHOLDER_RE.sub(lambda match: values[match.group(1)], template)


@dataclass
class _Destination:
    send: Callable[[NotificationSendContext], Awaitable[None]]


@dataclass
class _Preset:
    base_transport: str
    build_config: Callable[[dict[str, Any]], dict[str, Any]]


class PluginHost:
    """Loads the installed notification plugins the way the worker does, and sends."""

    api_version = SDK_ABI_VERSION

    def __init__(self) -> None:
        self.destinations: dict[str, _Destination] = {}
        self.presets: dict[str, _Preset] = {}
        for entry_point in entry_points(group=NOTIFICATION_PLUGIN_ENTRY_POINT_GROUP):
            entry_point.load()(self)

    def register_destination_type(
        self,
        *,
        destination_type: str,
        display_name: str,
        description: str,
        send: Callable[[NotificationSendContext], Awaitable[None]],
        config_schema: dict[str, Any] | None = None,
    ) -> None:
        assert destination_type not in self.destinations, destination_type
        self.destinations[destination_type] = _Destination(send=send)

    def register_preset(
        self,
        *,
        destination_type: str,
        display_name: str,
        description: str,
        base_transport: str,
        build_config: Callable[[dict[str, Any]], dict[str, Any]],
        config_schema: dict[str, Any] | None = None,
    ) -> None:
        assert destination_type not in self.presets, destination_type
        self.presets[destination_type] = _Preset(base_transport, build_config)

    def resolve(self, destination_type: str, config: dict[str, Any]) -> tuple[str, dict]:
        """The base transport and its config, as the worker rewrites a preset."""
        preset = self.presets.get(destination_type)
        if preset is not None:
            return preset.base_transport, preset.build_config(dict(config))
        return destination_type, config

    async def send(
        self,
        destination_type: str,
        config: dict[str, Any],
        *,
        title: str,
        body: str,
        secrets: dict[str, str] | None = None,
    ) -> None:
        transport, transport_config = self.resolve(destination_type, config)
        destination = self.destinations[transport]
        ctx = NotificationSendContext(
            config=transport_config, title=title, body=body, services=HostServices(secrets)
        )
        await destination.send(ctx)


# --- the contract -------------------------------------------------------------------------


class Target(Protocol):
    destination_type: str
    secrets: dict[str, str]

    def config(self) -> dict[str, Any]:
        """The destination config that reaches this target."""

    def expected(self, title: str, body: str) -> Received:
        """How a message sent with this title and body looks once it arrives."""

    async def received(self, marker: str) -> list[Received]:
        """The messages that arrived carrying ``marker``, read back from the target."""

    def rejected_config(self) -> dict[str, Any] | None:
        """A config whose credential the target refuses, or None if it takes any."""


async def wait_for(target: Target, marker: str, count: int = 1) -> list[Received]:
    """Poll until ``count`` messages with ``marker`` arrived; fail if more or none do."""
    deadline = time.monotonic() + ARRIVAL_TIMEOUT_S
    found: list[Received] = []
    while time.monotonic() < deadline:
        found = await target.received(marker)
        if len(found) >= count:
            break
        await asyncio.sleep(0.25)
    assert len(found) >= count, f"{count} message(s) with {marker} expected, {len(found)} arrived"
    # A short second look: a transport that retries a delivered message sends it twice.
    await asyncio.sleep(0.5)
    found = await target.received(marker)
    assert len(found) == count, f"{count} message(s) with {marker} expected, got {found}"
    return found


async def assert_never_arrives(target: Target, marker: str) -> None:
    await asyncio.sleep(ABSENCE_WAIT_S)
    assert await target.received(marker) == []


class NotificationTargetContract:
    """Behaviour every notification target must show against its live service."""

    @pytest.fixture
    def host(self) -> PluginHost:
        return PluginHost()

    async def test_title_and_body_arrive_as_declared(self, host: PluginHost, target: Target):
        marker = new_marker()
        title, body = f"Run {marker} succeeded", f"Flow deploy-core finished.\nRun: {marker}"
        await host.send(
            target.destination_type, target.config(), title=title, body=body, secrets=target.secrets
        )
        [message] = await wait_for(target, marker)
        assert message == target.expected(title, body)

    async def test_special_characters_survive(self, host: PluginHost, target: Target):
        marker = new_marker()
        title, body = f"{SPECIAL_TITLE} {marker}", f"{SPECIAL_BODY}\n{marker}"
        await host.send(
            target.destination_type, target.config(), title=title, body=body, secrets=target.secrets
        )
        [message] = await wait_for(target, marker)
        assert message == target.expected(title, body)

    async def test_each_send_is_one_message(self, host: PluginHost, target: Target):
        first, second = new_marker(), new_marker()
        for marker in (first, second):
            await host.send(
                target.destination_type,
                target.config(),
                title=f"Notification {marker}",
                body=f"Body {marker}",
                secrets=target.secrets,
            )
        await wait_for(target, first)
        await wait_for(target, second)

    async def test_rejected_credentials_fail_the_send(self, host: PluginHost, target: Target):
        config = target.rejected_config()
        if config is None:
            pytest.skip("the service accepts every sender")
        marker = new_marker()
        with pytest.raises(Exception):  # noqa: B017 - each transport raises its own type
            await host.send(
                target.destination_type,
                config,
                title=f"Refused {marker}",
                body=marker,
                secrets=target.secrets,
            )
        await assert_never_arrives(target, marker)

    async def test_missing_secret_fails_before_sending(self, host: PluginHost, target: Target):
        marker = new_marker()
        with pytest.raises(ValueError):
            await host.send(
                target.destination_type,
                target.config(),
                title=f"Unresolved {marker}",
                body=marker,
                # The config's references resolve against an empty store.
                secrets={},
            )
        await assert_never_arrives(target, marker)
