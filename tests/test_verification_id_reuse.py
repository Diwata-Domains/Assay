# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: no API key can replace a stored result, a baseline above all, by reusing its id."""

from __future__ import annotations

import base64
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import bcrypt
import pytest
from fastapi.testclient import TestClient

from assay.api import service
from assay.ingest.app import app
from assay.keys.permissions import app_key_refusal
from assay.keys.store import _kind_of, create_key
from assay.store import db

VID = "VERIFY-0089-001"
PAGE = "https://example.com/page"
APPROVED, ATTACK = b"approved image", b"attacker image"
BAD_IDS = ["../../esc", "./" + VID, "a/b", "a\\b", ".hidden", "", " ", "x" * 200, "a\n", "é", VID + "_diff", "a.png"]


@pytest.fixture(autouse=True)
def cheap_hashes(monkeypatch: pytest.MonkeyPatch) -> None:
    salt = bcrypt.gensalt(4)
    monkeypatch.setattr("assay.keys.store.bcrypt.gensalt", lambda: salt)


@pytest.fixture()
def out(tmp_path: Path) -> Path:
    out = tmp_path / "deep" / "er" / "out"
    out.mkdir(parents=True)
    app.state.output_dir = str(out)
    app.state.store_db = str(tmp_path / "store.db")
    app.state.key_store = str(tmp_path / "keys.json")
    store = tmp_path / "store.db"
    db.init_db(store)
    (out / f"{VID}.png").write_bytes(APPROVED)
    packet = {"verification_id": VID, "outcome": "pass", "url": PAGE, "artifact_refs": [str(out / f"{VID}.png")]}
    db.insert_packet(packet, store)
    service.approve_baseline(VID, store_db=str(store))
    return out


@pytest.fixture()
def http(out: Path) -> Iterator[TestClient]:
    with TestClient(app, follow_redirects=False, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture()
def ran(out: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the browser and the review model; record that they were reached."""
    calls: list[str] = []
    shot = out.parent / "shot.png"
    shot.write_bytes(ATTACK)

    def runner(target: str, *_: Any) -> Any:
        calls.append(target)
        return SimpleNamespace(output_dir=str(out.parent))

    bundle = SimpleNamespace(
        url=PAGE, screenshot_path=str(shot), outcome="pass", error=None, console_errors=[], network_errors=[],
        duration_ms=1, assertions=[], captured_at="2026-12-22T10:00:00Z", video_path=None, trace_path=None,
    )  # fmt: skip
    monkeypatch.setattr(service, "_default_runner", runner)
    monkeypatch.setattr(service._artifacts, "collect_artifacts", lambda *_: bundle)
    monkeypatch.setattr(
        service, "format_packet", lambda *_, task_id, verification_id: {"verification_id": verification_id or "NEW-1"}
    )
    monkeypatch.setattr(service, "write_packet", lambda packet, where: Path(where) / "packet.json")
    monkeypatch.setattr(service, "_diff_against_baseline", lambda **_: (None, False))
    return calls


def _snapshot(out: Path) -> tuple[Any, ...]:
    store = Path(app.state.store_db)
    return (out / f"{VID}.png").read_bytes(), db.get_packet(VID, store), db.list_baselines(store)


def _key(kind: str) -> str:
    if kind == "app":
        project = db.insert_project("Site", db_path=Path(app.state.store_db))
        return create_key(app.state.key_store, label="site", project_id=project)
    return create_key(app.state.key_store, label="agent", kind=kind)


def _ingest(http: TestClient, raw: str, vid: Any) -> int:
    body = {
        "captured_at": "2026-12-22T10:00:00Z", "url": PAGE, "viewport": {"width": 8, "height": 8},
        "user_agent": "pytest", "screenshot": base64.b64encode(ATTACK).decode(), "user_comment": "it broke",
        "metadata": {"verification_id": vid}, "kind": "report",
    }  # fmt: skip
    return http.post("/ingest", json=body, headers={"X-Assay-Key": raw}).status_code


def _tool(http: TestClient, path: str, raw: str, tool: str, args: dict[str, Any]) -> str:
    """Call a verification tool; returns the refusal, or an empty string."""
    headers = {"X-Assay-Key": raw, "Accept": "application/json, text/event-stream"}
    if path == "/mcp/call":
        body = http.post(path, json={"tool": tool, "input": args}, headers=headers).json()
        return str(body.get("error") or "")
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    result = http.post(path, json=rpc, headers=headers).json()["result"]
    return str(result["content"][0]["text"]) if result.get("isError") else ""


@pytest.mark.parametrize("kind", ["app", "client", "service"])
@pytest.mark.parametrize("vid", [VID, VID.lower()])
def test_a_report_reusing_an_id_is_kept_under_a_new_one(http: TestClient, out: Path, kind: str, vid: str) -> None:
    before = _snapshot(out)
    assert _ingest(http, _key(kind), vid) == 200
    assert _snapshot(out) == before
    assert db.count_packets(Path(app.state.store_db)) == 2


@pytest.mark.parametrize("vid", [*BAD_IDS, 7, ["x"], None])
def test_a_report_with_a_bad_id_is_kept_and_stays_in_the_output_folder(http: TestClient, out: Path, vid: Any) -> None:
    before = _snapshot(out)
    outside = {p for p in out.parents[1].rglob("*") if out not in p.parents}
    assert _ingest(http, _key("app"), vid) == 200
    assert _snapshot(out) == before
    assert db.count_packets(Path(app.state.store_db)) == 2
    assert {p for p in out.parents[1].rglob("*") if out not in p.parents} == outside


def test_a_new_well_formed_id_is_used(http: TestClient, out: Path) -> None:
    person = "3f2b8c1e-7a55-4c0e-9d53-0a4f6a1b2c3d"  # what Conclave's report button sends, every time
    raw = _key("app")
    assert _ingest(http, raw, person) == 200
    assert _ingest(http, raw, person) == 200
    store = Path(app.state.store_db)
    assert db.get_packet(person, store) is not None
    assert db.count_packets(store) == 3


@pytest.mark.parametrize("path", ["/mcp/call", "/mcp/v1"])
@pytest.mark.parametrize("kind", ["client", "service"])
@pytest.mark.parametrize("tool", ["run_verification", "code_review"])
@pytest.mark.parametrize("vid", [VID, VID.lower(), "../../esc", "./" + VID, VID + "_diff", 7])
def test_tools_refuse_a_taken_or_bad_id_before_running(
    http: TestClient, out: Path, ran: list[str], path: str, kind: str, tool: str, vid: Any
) -> None:
    before = _snapshot(out)
    args = {"target": PAGE, "diff": "+x", "verification_id": vid}
    assert "verification_id" in _tool(http, path, _key(kind), tool, args)
    assert _snapshot(out) == before
    assert ran == []


@pytest.mark.parametrize("vid", ["VERIFY-0100-001", None])
def test_tools_still_run_with_a_new_id_or_none(http: TestClient, out: Path, ran: list[str], vid: str | None) -> None:
    args = {"target": PAGE} | ({"verification_id": vid} if vid else {})
    assert _tool(http, "/mcp/call", _key("client"), "run_verification", args) == ""
    assert ran == [PAGE]
    assert db.get_packet(vid or "NEW-1", Path(app.state.store_db)) is not None


def test_an_id_taken_while_the_run_was_going_is_still_refused(
    http: TestClient, out: Path, ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    vid, store = "VERIFY-0100-002", Path(app.state.store_db)
    image = out / f"{vid}.png"

    def runner(*_: Any) -> Any:
        image.write_bytes(APPROVED)
        db.insert_packet({"verification_id": vid, "url": PAGE}, store)
        return SimpleNamespace(output_dir=str(out.parent))

    monkeypatch.setattr(service, "_default_runner", runner)
    args = {"target": PAGE, "verification_id": vid}
    assert "verification_id" in _tool(http, "/mcp/call", _key("client"), "run_verification", args)
    assert image.read_bytes() == APPROVED


def test_an_unknown_kind_of_key_can_only_send_reports() -> None:
    assert app_key_refusal("something-new") is not None
    assert _kind_of({"kind": "something-new"}) == "app"
    assert _kind_of({}) == "service"  # keys from before kinds existed


def test_a_run_never_writes_over_images_in_the_output_folder(
    http: TestClient, out: Path, ran: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner always calls its image screenshot.png, so each run needs a folder of its own."""
    (out / "screenshot.png").write_bytes(APPROVED)
    used: list[Path] = []

    def runner(target: str, suite: str, output_dir: str, no_docker: bool) -> Any:
        used.append(Path(output_dir))
        (used[0] / "screenshot.png").write_bytes(ATTACK)
        return SimpleNamespace(output_dir=output_dir)

    monkeypatch.setattr(service, "_default_runner", runner)
    assert _tool(http, "/mcp/call", _key("client"), "run_verification", {"target": PAGE}) == ""
    assert (out / "screenshot.png").read_bytes() == APPROVED
    assert used[0].is_absolute() and not used[0].exists()


@pytest.mark.parametrize("vid", ["screenshot", "Screenshot", "step-0-home", "Step-1"])
def test_names_the_runner_uses_are_not_ids(http: TestClient, out: Path, vid: str) -> None:
    assert _ingest(http, _key("app"), vid) == 200
    assert not (out / f"{vid}.png").exists()


@pytest.mark.parametrize("path", ["/mcp/call", "/mcp/v1"])
@pytest.mark.parametrize("side", ["base", "head"])
def test_a_review_cannot_make_git_write_files(
    http: TestClient, out: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, side: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test"]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "f").write_text("one\n")
    subprocess.run([*git, "add", "f"], check=True)
    subprocess.run([*git, "commit", "-qm", "one"], check=True)
    (repo / "f").write_text("two\n")
    (out / "review").mkdir()
    monkeypatch.setattr(service, "_default_review_client", lambda model: object())
    before = _snapshot(out)
    # git reads "--output=<out>/review/../<id>.png" out of "<base>..<head>"
    refs = {"base": f"--output={out}/review/", "head": f"/{VID}.png"} if side == "base" else {
        "base": "HEAD", "head": "--output=x"}  # fmt: skip
    error = _tool(http, path, _key("client"), "code_review", {"repo": str(repo), **refs})
    assert "may not start with -" in error
    assert _snapshot(out) == before


@pytest.mark.parametrize("captured_at", ["2026/12/22", "../../x", "z" * 400])
def test_a_report_with_an_odd_time_is_kept(http: TestClient, out: Path, captured_at: str) -> None:
    body = {
        "captured_at": captured_at, "url": PAGE, "viewport": {"width": 8, "height": 8}, "user_agent": "pytest",
        "screenshot": base64.b64encode(ATTACK).decode(), "user_comment": "it broke", "metadata": {}, "kind": "report",
    }  # fmt: skip
    assert http.post("/ingest", json=body, headers={"X-Assay-Key": _key("app")}).status_code == 200
    assert db.count_packets(Path(app.state.store_db)) == 2
