"""QASPER evidence alignment/scoring contract on text-free literal fixtures."""

import gzip
import json
import sys
from hashlib import sha256
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qasper_evidence as qasper


def test_alignment_separates_unique_float_unmapped_and_ambiguous_evidence() -> None:
    """Keep non-paragraph evidence out of unique paragraph alignment."""
    aligned = qasper.align_annotations(
        ["The relevant paragraph.", "Repeated passage.", "Repeated passage."],
        [
            {
                "unanswerable": False,
                "evidence": [
                    "The  relevant\nparagraph.",
                    "FLOAT SELECTED: Table 1",
                    "not present in the paper",
                    "Repeated passage.",
                ],
            }
        ],
    )

    assert aligned["category"] == "eligible_text"
    assert aligned["reference_paragraph_ids"] == [[0]]
    assert aligned["counts"] == {
        "text_evidence": 3,
        "unique_text_evidence": 1,
        "float_evidence": 1,
        "unmapped_text_evidence": 1,
        "ambiguous_text_evidence": 1,
        "unanswerable_annotations": 0,
        "empty_annotations": 0,
    }


def test_alignment_does_not_credit_ambiguous_or_float_only_text() -> None:
    """Repeated text and float-only support are not paragraph retrieval targets."""
    ambiguous = qasper.align_annotations(
        ["same", "same"], [{"unanswerable": False, "evidence": ["same"]}]
    )
    floats = qasper.align_annotations(
        ["body"], [{"unanswerable": False, "evidence": ["FLOAT SELECTED: Figure 2"]}]
    )

    assert ambiguous["category"] == "ambiguous_only"
    assert ambiguous["reference_paragraph_ids"] == []
    assert floats["category"] == "float_only"
    assert floats["counts"]["float_evidence"] == 1


def test_best_reference_scores_do_not_fabricate_a_merged_annotation() -> None:
    """Keep annotators separate and report conservative union coverage too."""
    scores = qasper.score_ranked_paragraphs(
        ranked_ids=[1, 9],
        reference_ids=[[1, 2], [3]],
        top_k=2,
    )

    assert scores["best_reference_recall"] == pytest.approx(0.5)
    assert scores["best_reference_f1"] == pytest.approx(0.5)
    assert scores["best_reference_mrr"] == pytest.approx(1.0)
    assert scores["union_hit"] is True
    assert scores["union_recall"] == pytest.approx(1 / 3)


def test_rankings_are_built_inside_each_paper_scope() -> None:
    """A passage from a second paper cannot leak into the first paper's index."""
    question = [{"question_id": "q1", "question": "foreignneedle"}]
    first, _, _, _ = qasper.rank_paper_questions(
        "paper-a", [("local passage", "Methods")], question, with_section=False
    )
    second, _, _, _ = qasper.rank_paper_questions(
        "paper-b", [("foreignneedle target passage", "Methods")], question, with_section=False
    )

    assert list(first.values()) == [[]]
    assert list(second.values()) == [[0]]


def test_snapshot_validator_rejects_injected_question_text() -> None:
    """A synthetic privacy negative control fails before a text field can be accepted."""
    snapshot = qasper.load_snapshot()
    snapshot["cases"][0]["question"] = "privacy-control fixture"

    with pytest.raises(ValueError, match="raw QASPER text"):
        qasper.validate_snapshot(snapshot)


def test_snapshot_validator_accepts_absent_attempt_history() -> None:
    """A future run can omit earlier attempts instead of inheriting this run's history."""
    snapshot = qasper.load_snapshot()
    snapshot.pop("execution_attempts", None)

    qasper.validate_snapshot(snapshot)


def test_snapshot_validator_rejects_fabricated_attempt_history() -> None:
    """A saved historical recovery log cannot claim that an aborted run emitted scores."""
    snapshot = qasper.load_snapshot()
    snapshot["execution_attempts"][0]["scores_saved_or_emitted"] = True

    with pytest.raises(ValueError, match="unverified QASPER execution history"):
        qasper.validate_snapshot(snapshot)


def test_replay_checks_artifacts_before_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even a semantically identical recompression is not the registered run."""
    copy = tmp_path / "copy.gz"
    raw = qasper.SNAPSHOT_PATH.read_bytes()
    copy.write_bytes(gzip.compress(gzip.decompress(raw), compresslevel=1, mtime=1))
    with pytest.raises(ValueError, match="snapshot hash"):
        qasper.replay_snapshot(copy)
    monkeypatch.setattr(qasper, "SNAPSHOT_PATH", copy)
    monkeypatch.setattr(sys, "argv", ["qasper"])
    with pytest.raises(SystemExit, match="2"):
        qasper.main()
    monkeypatch.setattr(qasper, "PROTOCOL_PATH", copy)
    with pytest.raises(ValueError, match="protocol hash"):
        qasper.run_local(tmp_path)


def test_local_rejects_implicit_existing_and_alias_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No protected or consumed output may even start the engine."""
    monkeypatch.setattr(qasper, "run_local", lambda _: pytest.fail("unexpected execution"))
    existing = tmp_path / "consumed"
    existing.write_bytes(b"prior")
    alias = tmp_path / "alias"
    alias.symlink_to(existing)
    hardlink = tmp_path / "hardlink"
    hardlink.hardlink_to(existing)
    dangling = tmp_path / "broken"
    dangling.symlink_to(tmp_path / "missing")
    directory = tmp_path / "folder"
    directory.symlink_to(tmp_path, target_is_directory=True)
    for path in (
        None,
        existing,
        alias,
        hardlink,
        dangling,
        directory / "fresh",
        qasper.SNAPSHOT_PATH,
        qasper.PROTOCOL_PATH,
        qasper.SNAPSHOT_PATH.with_name("other.gz"),
        qasper.PROTOCOL_PATH.with_name("other.json"),
        tmp_path / qasper.SNAPSHOT_PATH.name,
        tmp_path / qasper.PROTOCOL_PATH.name,
    ):
        argv = ["qasper", "--run-local"]
        if path is not None:
            argv.extend(["--snapshot", str(path)])
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit, match="2"):
            qasper.main()
    output = capsys.readouterr()
    assert not output.out and str(tmp_path) not in output.err
    assert existing.read_bytes() == b"prior"
    assert not dangling.exists() and not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("section", ["root", "metrics", "case", "ledger", "ranking", "text"])
def test_local_rejects_unregistered_content(
    section: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Reject nested unknown fields and text hidden inside known fields at both exits."""
    result = qasper.load_snapshot()
    result.pop("execution_attempts")
    case = result["cases"][0]
    marker = "synthetic-private-content"
    if section == "ranking":
        case["ranked_paragraph_ids"]["body"] = [marker]
    elif section == "text":
        result["metrics"]["interpretation"] = marker
    else:
        targets = {
            "root": result,
            "metrics": result["metrics"]["body"],
            "case": case["alignment_counts"],
            "ledger": result["case_ledgers"]["body"]["rows"][0],
        }
        targets[section]["unknown"] = marker
    monkeypatch.setattr(qasper, "run_local", lambda _: result)
    path = tmp_path / "local.gz"
    monkeypatch.setattr(sys, "argv", ["qasper", "--run-local", "--snapshot", str(path)])
    with pytest.raises(SystemExit, match="2"):
        qasper.main()
    output = capsys.readouterr()
    assert not output.out and marker not in output.err
    assert not list(tmp_path.iterdir())


def test_local_publishes_separate_result_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The printed digest identifies the new bytes, without the output path or old history."""
    result = qasper.load_snapshot()
    result.pop("execution_attempts")
    monkeypatch.setattr(qasper, "run_local", lambda _: result)
    path = tmp_path / "new.gz"
    monkeypatch.setattr(sys, "argv", ["qasper", "--run-local", "--snapshot", str(path)])
    assert qasper.main() == 0
    stdout = capsys.readouterr().out
    assert str(tmp_path) not in stdout
    report = json.loads(stdout)
    raw = path.read_bytes()
    assert report["source"] == "local_execution"
    assert report["snapshot_sha256"] == sha256(raw).hexdigest() != qasper.SNAPSHOT_SHA
    assert json.loads(gzip.decompress(raw)) == result
    assert list(tmp_path.iterdir()) == [path]
    with pytest.raises(ValueError, match="snapshot hash"):
        qasper.replay_snapshot(path)


@pytest.mark.parametrize("race", [True, False])
def test_publish_does_not_clobber_or_leave_partial_output(
    race: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate a concurrent winner or a failed flush before publication."""
    path = tmp_path / "new.json"
    result = qasper.load_snapshot()
    result.pop("execution_attempts")
    monkeypatch.setattr(qasper, "run_local", lambda _: result)

    def interrupt(_descriptor: int) -> None:
        if race:
            path.write_bytes(b"prior")
        else:
            raise OSError("synthetic interruption")

    monkeypatch.setattr(qasper.os, "fsync", interrupt)
    with pytest.raises(OSError):
        qasper._local_report(path, qasper.CACHE_DIR)
    if race:
        assert path.read_bytes() == b"prior"
        assert list(tmp_path.iterdir()) == [path]
    else:
        assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("arguments", "code", "message"),
    [
        (["--typo", "private-control"], 2, "unexpected arguments"),
        (["private-control"], 2, "unexpected arguments"),
        (["--snapshot", "first", "/private-control/extra.gz"], 2, "unexpected arguments"),
        (["--run-local=private-control"], 2, "invalid option syntax"),
        (["--snapshot"], 2, "invalid option syntax"),
        (["--run-local"], 2, "requires an explicit new --snapshot"),
        (["--help"], 0, "directory containing the locked public archive"),
    ],
)
def test_cli_never_echoes_untrusted_arguments(
    arguments: list[str],
    code: int,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keep help and controlled diagnostics, including when argv[0] contains a private path."""
    monkeypatch.setattr(sys, "argv", ["/private-control/private-control-tool", *arguments])
    with pytest.raises(SystemExit) as exit_info:
        qasper.main()
    assert exit_info.value.code == code
    output = capsys.readouterr()
    assert "private-control" not in output.out + output.err
    assert message in (output.err if code else output.out)
    assert not (output.out if code else output.err)
