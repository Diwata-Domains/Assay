# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: the vendored token check is the same code as the one in packages/warden."""

from pathlib import Path

import pytest

HERE = Path(__file__).parents[1] / "src/assay/_vendor/warden/calls.py"
SOURCE = Path(__file__).parents[3] / "packages/warden/warden/calls.py"


@pytest.mark.skipif(not SOURCE.exists(), reason="outside the monorepo")
def test_the_vendored_token_check_matches_the_original() -> None:
    assert HERE.read_text() == SOURCE.read_text().replace("from warden.", "from .")
