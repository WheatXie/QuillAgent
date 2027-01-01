"""票 42 归档封装的离线自洽与负控验收。"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest
from eval.citation_calibration_archive import (
    ARCHIVE_PATH,
    ArchiveIntegrityError,
    capture_archive,
    load_archive,
    main,
    replay_archive,
    validate_archive,
    write_archive,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "citation-calibration"
FIXTURE_SCHEDULE_PATH = FIXTURE_DIR / "checked-schedule.json"
FIXTURE_LOCK_PATH = FIXTURE_DIR / "controls42.lock.json"


def _reseal_for_negative_control(archive: dict[str, object]) -> None:
    archive.pop("archive_sha256", None)
    digest = hashlib.sha256(
        json.dumps(archive, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    archive["archive_sha256"] = digest


def test_archive_replay_keeps_layers_and_repeated_denominators_separate() -> None:
    """归档回放逐版逐序复算，使用量与真人状态不补造。"""
    archive = load_archive(ARCHIVE_PATH)
    result = replay_archive(archive)

    assert result["metadata"]["execution_source"] == "live_model"
    assert result["metadata"]["answer_source"] == "synthetic"
    assert result["metadata"]["grading_source"] == "synthetic_model_preannotation"
    assert result["metadata"]["human_review"] == "not_performed"
    assert result["metadata"]["usage"] == "unknown"
    assert result["denominators"]["unique_cases"] == 25
    assert result["denominators"]["unique_citation_positions"] == 46
    assert result["denominators"]["citation_mark_trials_per_rubric"] == 92
    assert result["per_rubric"]["legacy"]["citation"]["exact_correct"] == 61
    assert result["per_rubric"]["detailed"]["citation"]["exact_correct"] == 78
    assert result["per_rubric"]["legacy"]["citation"]["false_accepts"] == 10
    assert result["per_rubric"]["detailed"]["citation"]["false_accepts"] == 0
    assert result["order_sensitivity"]["legacy"]["status"] == "order_sensitive"
    assert result["order_sensitivity"]["detailed"]["status"] == "within_threshold"
    assert sum(row["error_cells"] for row in result["case_error_clusters"]) == len(
        result["atomic_error_cells"]
    )
    assert all(1 <= row["case_index"] <= 25 for row in result["case_error_clusters"])


def test_archive_negative_controls_reject_edits_after_outer_rehash() -> None:
    """重算外层 SHA 也不能伪造分数、顺序、间隔、来源或私有字段。"""
    base = load_archive(ARCHIVE_PATH)
    mutations = []

    edited_score = copy.deepcopy(base)
    edited_score["trials"][0]["marks"][0]["citation.1.1"] = "unsupported"
    mutations.append(edited_score)

    edited_order = copy.deepcopy(base)
    edited_order["trials"][0]["marks"].reverse()
    mutations.append(edited_order)

    edited_interval = copy.deepcopy(base)
    edited_interval["execution"]["cooldowns_seconds"][0] = 1
    mutations.append(edited_interval)

    private_role = copy.deepcopy(base)
    private_role["trials"][0]["role"] = "model"
    mutations.append(private_role)

    changed_source = copy.deepcopy(base)
    changed_source["execution"]["source"] = "synthetic"
    mutations.append(changed_source)

    changed_binding = copy.deepcopy(base)
    changed_binding["execution"]["request_commit"] = "0" * 40
    mutations.append(changed_binding)

    bool_as_int = copy.deepcopy(base)
    bool_as_int["execution"]["attempts_each"] = True
    mutations.append(bool_as_int)

    changed_input = copy.deepcopy(base)
    changed_input["provenance"]["dataset_sha256"] = "0" * 64
    mutations.append(changed_input)

    for candidate in mutations:
        _reseal_for_negative_control(candidate)
        with pytest.raises(ArchiveIntegrityError):
            validate_archive(candidate)


def test_archive_excludes_original_bodies_and_rejects_private_fields() -> None:
    """The public archive retains marks and provenance, never source text."""
    archive = load_archive(ARCHIVE_PATH)
    serialized = json.dumps(archive, ensure_ascii=False)
    assert '"role"' not in serialized
    assert '"source_text"' not in serialized
    assert '"full_text"' not in serialized
    assert '"claims"' not in serialized

    archive["trials"][0]["source_text"] = "forbidden"
    _reseal_for_negative_control(archive)
    with pytest.raises(ArchiveIntegrityError):
        validate_archive(archive)


def test_archive_loader_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    """归档 JSON 的重复键在载入边界拒绝。"""
    path = tmp_path / "duplicate.json"
    path.write_text('{"schema":"x","schema":"y"}', encoding="utf-8")

    with pytest.raises(ArchiveIntegrityError, match="duplicate_key"):
        load_archive(path)


def test_capture_rejects_missing_response_without_retry(tmp_path: Path) -> None:
    """A missing request file fails closed without any replacement attempt."""
    with pytest.raises(ArchiveIntegrityError, match="response_read"):
        capture_archive(
            tmp_path,
            FIXTURE_SCHEDULE_PATH,
            FIXTURE_LOCK_PATH,
        )


def test_capture_writes_only_marks_to_an_explicit_new_output(tmp_path: Path) -> None:
    """A frozen offline replay can be captured without copying source bodies."""
    archive = capture_archive(
        FIXTURE_DIR,
        FIXTURE_SCHEDULE_PATH,
        FIXTURE_LOCK_PATH,
    )
    output = tmp_path / "captured.json"
    write_archive(archive, output)

    written = load_archive(output)
    assert written["archive_sha256"] == archive["archive_sha256"]
    assert len(written["trials"]) == 4
    assert all("role" not in trial and "source_text" not in trial for trial in written["trials"])


def test_capture_rejects_tampered_response_copy_by_digest(tmp_path: Path) -> None:
    """Tampering with a temporary copy of a fixture response fails with response_digest."""
    copied_dir = tmp_path / "fixtures"
    shutil.copytree(FIXTURE_DIR, copied_dir)

    tampered_response = copied_dir / "request-01.json"
    original = tampered_response.read_bytes()
    # Keep the recorded size intact so the digest is the check under test.
    tampered_response.write_bytes(original.replace(b'"pass"', b'"fail"', 1))

    with pytest.raises(ArchiveIntegrityError, match="response_digest"):
        capture_archive(
            copied_dir,
            copied_dir / "checked-schedule.json",
            copied_dir / "controls42.lock.json",
        )


def test_archive_write_is_exclusive_and_does_not_overwrite(tmp_path: Path) -> None:
    """An existing output is preserved byte for byte."""
    archive = load_archive(ARCHIVE_PATH)
    path = tmp_path / "new-archive.json"
    write_archive(archive, path)
    previous_bytes = path.read_bytes()

    with pytest.raises(FileExistsError):
        write_archive(archive, path)
    assert path.read_bytes() == previous_bytes


def test_cli_error_does_not_echo_private_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI error output is a fixed status and does not reveal input paths."""
    secret_path = tmp_path / "private-subject-identifier.json"
    assert main(["verify", str(secret_path)]) == 2
    assert capsys.readouterr().err == "archive operation failed (integrity)\n"


def test_cli_parse_error_does_not_echo_supplied_paths(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Missing options also use a fixed message with no input echo."""
    with pytest.raises(SystemExit) as error:
        main(["capture", "/private/responses", "/private/schedule", "/private/lock"])
    assert error.value.code == 2
    assert capsys.readouterr().err == "archive operation failed (arguments)\n"
