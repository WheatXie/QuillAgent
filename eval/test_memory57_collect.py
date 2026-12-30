"""Synthetic only. No fixtures from previously collected projects or evaluation packs."""

import asyncio
import json
import os
import subprocess
import sys
from argparse import Namespace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import eval.memory57_collect as collector
from eval.memory57_collect import _deny_network
from eval.memory57_prepare import load_fresh_snapshots


def _case(i: int):
    paper = f"p{i}"
    request = {"paper_alias": paper, "question": "synthetic-000", "read_tool": "read_file"}
    feedback = {"behavior": "check_sample_scope", "signal": "correction"}
    operations = [
        {"action": "session", "session_alias": f"s{i}-{j}", **request, "feedback": feedback}
        for j in range(1 if i == 0 else 2)
    ]
    if i:
        operations.append(
            {
                "action": "reject_procedure" if i == 1 else "approve_procedure",
                "behavior": feedback["behavior"],
            }
        )
    if i == 2:
        operations.append({"action": "revoke_procedure", "behavior": feedback["behavior"]})
    if i == 3:
        operations.append({"action": "reparse_document", "paper_alias": paper})
    if i == 4:
        operations.extend(
            [
                {"action": "add_project_preference", "key": "language", "value": "英文"},
                {"action": "confirm_project_preference", "key": "language"},
            ]
        )
    return {
        "case_id": f"c57-{i:08x}",
        "project_alias": f"test{i}",
        "paper_aliases": [paper, f"other{i}"],
        "operations": operations,
        "current_question": {**request, "paper_alias": f"other{i}" if i == 5 else paper},
    }


def _env(path: Path):
    return {
        "HOME": str(path),
        "PYTHON_DOTENV_DISABLED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "QUILL_DATA_DIR": str(path),
        "QUILL_PROJECTS_DIR": str(path / "projects"),
        "PYTHONPATH": str(Path("backend/src").resolve()),
        "PATH": os.environ["PATH"],
    }


def _run(path: Path, pack: dict):
    seeds = path / "seeds.json"
    seeds.write_text(json.dumps(pack))
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "eval.memory57_collect",
            "--seeds",
            str(seeds),
            "--output",
            str(path / "fresh.json"),
            "--audit",
            str(path / "audit.json"),
        ],
        env=_env(path),
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )


def test_synthetic_cli(tmp_path: Path) -> None:
    """Check fresh SQLite services, independent receipt proofs and export privacy."""
    pack = {"schema": "quill.memory57.scenario-seeds.v1", "cases": [_case(i) for i in range(8)]}
    result = _run(tmp_path, pack)
    assert result.returncode == 0, result.stderr
    fresh = (tmp_path / "fresh.json").read_bytes()
    evidence = (tmp_path / "audit.json").read_text()
    audit = json.loads(evidence)
    fresh_payload = json.loads(fresh)
    assert set(fresh_payload) == {"schema", "collection_code", "cases"}
    assert fresh_payload["schema"] == "quill.memory57.fresh-input.v1"
    assert len(load_fresh_snapshots(tmp_path / "fresh.json")) == 8
    assert audit["evidence_kind"] == "synthetic_product_replay"
    assert audit["formal_collection"] is False
    assert audit["independent_review_eligible"] is False
    assert sha256(fresh).hexdigest() == audit["fresh_sha256"]
    rows = fresh_payload["cases"]
    assert len({r["project_id"] for r in rows}) == 8
    assert all(r["project_id"] not in evidence and r["file_id"] not in evidence for r in rows)
    assert "synthetic-000" not in evidence and "英文" not in evidence
    assert "观测记录" not in fresh.decode()
    checks = audit["cases"]
    assert [a["items"][0]["status"] for a in checks[:5]] == [
        "observing",
        "rejected",
        "revoked",
        "stale",
        "approved",
    ]
    assert all(s["source"] is None for s in rows[3]["signals"])
    assert all(s["current_revision"] > s["source_revision"] for s in checks[3]["signals"])
    assert checks[3]["items"][0]["item_stamp"] != checks[3]["items"][0]["stored_stamp"]
    assert checks[4]["items"][0]["session_count"] == 2
    assert rows[4]["agreements"]["items"][0]["status"] == "confirmed"
    assert all(s["same_file"] is False for s in checks[5]["signals"])
    assert all(s["source"]["tool"] == "read_file" for s in rows[5]["signals"])
    assert _run(tmp_path, pack).returncode != 0
    assert fresh == (tmp_path / "fresh.json").read_bytes()
    assert evidence == (tmp_path / "audit.json").read_text()


def test_output_failure_removes_only_new_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed second exclusive write cleans this run's audit, preserving existing files."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    seeds = tmp_path / "seeds.json"
    seeds.write_text("synthetic seed")
    audit = tmp_path / "audit.json"
    output = tmp_path / "missing" / "fresh.json"
    sentinel = tmp_path / "keep.json"
    sentinel.write_text("keep existing bytes")
    monkeypatch.setenv("QUILL_DATA_DIR", str(data_dir))
    monkeypatch.setattr(collector, "_run", lambda _seeds, _root: (b"fresh", b"audit"))

    with pytest.raises(FileNotFoundError):
        collector._collect(Namespace(seeds=seeds, output=output, audit=audit))

    assert not audit.exists()
    assert not output.exists()
    assert sentinel.read_text() == "keep existing bytes"


def test_untrusted_fields(tmp_path: Path) -> None:
    """An injected approval fails before replay. No input can appear in diagnostics."""
    cases = [_case(i) for i in range(8)]
    cases[-1]["approvals"] = {"stamp": "do-not-log"}
    result = _run(tmp_path, {"schema": "quill.memory57.scenario-seeds.v1", "cases": cases})
    assert result.returncode != 0 and "ValidationError" in result.stderr
    assert "do-not-log" not in result.stderr
    assert not (tmp_path / "fresh.json").exists()
    with pytest.raises(RuntimeError):
        _deny_network("socket.connect", ())


def test_cli_help_marks_replay_as_synthetic(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "eval.memory57_collect", "--help"],
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0
    help_text = " ".join(result.stdout.split())
    assert "synthetic fixtures" in help_text
    assert "not formal data collection" in help_text
    assert "Private fresh-input payload in the existing preparation schema" in help_text


def test_rewrite_and_epoch(tmp_path: Path) -> None:
    """The child imports product modules only after binding its private environment."""
    subprocess.run(
        [sys.executable, "-m", "eval.test_memory57_collect"],
        env=_env(tmp_path),
        check=True,
        timeout=45,
    )


async def _exercise() -> None:
    from eval.memory57_collect_session import Episode, _Case, _Feedback  # noqa: PLC0415

    from quill_agent import config, schemas  # noqa: PLC0415
    from quill_agent.agent import service  # noqa: PLC0415
    from quill_agent.db.base import Base  # noqa: PLC0415
    from quill_agent.db.engine import SessionFactory, engine  # noqa: PLC0415

    config.DERIVED_DIR.mkdir()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        case = _Case.model_validate(_case(6))
        episode = await Episode.start(case.paper_aliases)
        for op in case.operations:
            await episode.apply(op)
        alias = "s6-0"
        await episode.feedback(
            alias, _Feedback(signal="confirmation", behavior="check_sample_scope")
        )
        row, proof = await episode.capture(case)
        assert not row["approvals"] and proof["items"][0]["status"] == "pending"
        assert row["signals"][0]["observation"]["signal"] == "confirmation"
        for enabled in (False, True):
            async with SessionFactory() as db:
                await service.update_memory(
                    db,
                    episode.sessions[alias][0],
                    schemas.MemorySettings(enabled=enabled, brief=""),
                )
        row, proof = await episode.capture(case)
        assert row["signals"][0]["source"] is None
        assert proof["signals"][0]["current_epoch"] == 2
        assert proof["items"][0]["status"] == "stale"
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.addaudithook(_deny_network)
    with (
        TemporaryDirectory(dir=os.environ["QUILL_DATA_DIR"]) as folder,
        patch.dict(os.environ, _env(Path(folder)), clear=True),
    ):
        asyncio.run(_exercise())
