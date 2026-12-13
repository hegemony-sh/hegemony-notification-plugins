# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The integration harness's host services must splice messages as the worker does.

``tests/integration/contract.py`` copies the worker's ``splice_destination_message``;
these run without a live service, so a drift in the copy shows in a plain test run.
"""

import json

import pytest

from tests.integration.contract import HostServices


@pytest.mark.parametrize(
    ("title", "body"),
    [
        ("Deploy {{ body }} done", "the body"),
        ("plain title", "body with {{ title }} in it"),
        ("{{body}}", "{{title}}"),
    ],
)
def test_render_message_never_expands_a_placeholder_inside_a_value(title, body):
    rendered = HostServices().render_message(
        "title={{ title }}\nbody={{ body }}", title=title, body=body
    )
    assert rendered == f"title={title}\nbody={body}"


def test_render_message_escapes_both_values_for_json_templates():
    title, body = 'a "{{ body }}"', "line\n{{ title }}"
    rendered = HostServices().render_message(
        '{"t": "{{ title }}", "b": "{{body}}"}', title=title, body=body, escape_json_strings=True
    )
    assert json.loads(rendered) == {"t": title, "b": body}


def test_render_message_replaces_every_placeholder_and_its_spacing_variants():
    rendered = HostServices().render_message(
        "{{title}} {{  title  }} {{ body }}{{body}}", title="T", body="B"
    )
    assert rendered == "T T BB"
