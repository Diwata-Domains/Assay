"""Tests: named projects — unique names, resolve, seed; plus the CLI seam."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from assay.cli.main import app
from assay.store.db import (
    StoreError,
    get_project_by_name,
    init_db,
    insert_project,
    resolve_project,
    seed_projects,
)

cli_runner = CliRunner(env={"NO_COLOR": "1"})


def test_seed_reuses_existing_name_case_insensitive(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    init_db(db)
    first = seed_projects(["Apex", "grain"], db_path=db)
    second = seed_projects(["apex", "GRAIN", "sanctum"], db_path=db)
    assert second["apex"] == first["Apex"]
    assert second["GRAIN"] == first["grain"]
    assert len(set(second.values())) == 3


def test_resolve_project_by_id_or_name(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    init_db(db)
    pid = insert_project("Apex", db_path=db)
    by_id = resolve_project(pid, db_path=db)
    by_name = resolve_project("apex", db_path=db)
    assert by_id is not None and by_name is not None
    assert by_id["id"] == by_name["id"] == pid
    assert resolve_project("nope", db_path=db) is None
    assert get_project_by_name("APEX", db_path=db) is not None


def test_insert_project_duplicate_name_raises(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    init_db(db)
    insert_project("Apex", db_path=db)
    with pytest.raises(StoreError, match="project name 'apex' already exists"):
        insert_project("apex", db_path=db)


def test_cli_key_create_client_and_project_seed(tmp_path: Path) -> None:
    db = tmp_path / "store.db"
    keys = tmp_path / "keys.json"
    cfg = tmp_path / "assay.toml"
    cfg.write_text(
        f'[store]\ndb = "{db}"\n[keys]\nstore = "{keys}"\n[output]\ndirectory = "{tmp_path}"\n'
    )
    res = cli_runner.invoke(
        app,
        ["--config", str(cfg), "key", "create", "--name", "claude-code", "--kind", "client",
         "--format", "json"],
    )
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["label"] == "claude-code"
    dup = cli_runner.invoke(
        app, ["--config", str(cfg), "key", "create", "--name", "claude-code", "--kind", "client"]
    )
    assert dup.exit_code == 1

    res = cli_runner.invoke(app, ["--config", str(cfg), "project", "seed", "apex", "grain"])
    assert res.exit_code == 0, res.output
    lines = [ln.split() for ln in res.output.strip().splitlines()]
    assert [(ln[0], ln[2]) for ln in lines] == [("apex", "created"), ("grain", "created")]
    res = cli_runner.invoke(app, ["--config", str(cfg), "project", "seed", "Apex"])
    assert res.exit_code == 0
    assert res.output.split()[2] == "existing"
