# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Packet file writer — serialises a Grain Sentinel payload dict to disk."""

from __future__ import annotations

import json
import re
from pathlib import Path


def write_packet(packet: dict[str, object], output_dir: str) -> Path:
    """Write a Grain Sentinel payload dict to a JSON file in output_dir.

    The filename is derived from the packet's verified_at and verification_id
    fields so it is both human-sortable and globally unique.

    Args:
        packet: Grain Sentinel payload dict from format_packet().
        output_dir: Directory to write into. Created if it does not exist.

    Returns:
        Path of the written file.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    verified_at = str(packet.get("verified_at", ""))
    verification_id = str(packet.get("verification_id", ""))

    # verified_at can come from a website, so keep only what is safe in a file name.
    ts_safe = re.sub(r"[^A-Za-z0-9+]", "", verified_at)[:40]

    filename = f"assay-{ts_safe}-{verification_id}.json"
    path = out / filename
    path.write_text(json.dumps(packet))
    return path
