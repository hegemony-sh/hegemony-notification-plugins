# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shared setup for the integration tests."""

import pytest

# The shared contract suite and the receiver are helper modules, not test files,
# so pytest would report their failed asserts without the values compared. A
# failure against a live service is often hard to reproduce: show what it returned.
pytest.register_assert_rewrite("tests.integration.contract", "tests.integration.receiver")
