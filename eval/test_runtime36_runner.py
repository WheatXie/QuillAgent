"""Synthetic end-to-end and tamper rejection checks for runtime36_runner."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import eval.runtime36_runner as runner
import pytest
from eval.runtime36_protocol import load_contract
from eval.runtime36_runner import Runtime36RunnerError, _run_group, run_group, verify_batch


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """A synthetic failure adapter; it never reads registered expected signals."""
    return {
        "case_key": case_key,
        "arm": arm,
        "execution_source": "synthetic",
        "judgment_source": "protocol_assertion",
        "status": "failed",
        "signals": {
            "steering_mode": "not_scored",
            "accepted_seq": [],
            "adopted_seq": [],
            "duplicate_count": 0,
            "pending_after_restart": False,
            "cancel_wins": False,
            "write_count": 0,
            "stale_rejects": 0,
        },
        "unknown_codes": [],
        "failure_code": "assertion_mismatch",
        "fallback": "none",
        "provider_calls": 0,
        "tool_dispatches": 0,
        "documents": 0,
        "pages": 0,
        "input_chars": len(stimulus["stimulus"]),
        "output_tokens": 0,
        "cached_tokens": None,
        "latency_ms": 0,
        "cpu_ms": 0,
        "cost_usd": None,
    }


def _unscored_packet(case_key: str, arm: str) -> dict[str, Any]:
    return {
        "case_key": case_key,
        "arm": arm,
        "execution_source": "synthetic",
        "judgment_source": "protocol_assertion",
        "status": "not_run",
        "signals": None,
        "unknown_codes": [],
        "failure_code": None,
        "fallback": "none",
        "provider_calls": 0,
        "tool_dispatches": 0,
        "documents": 0,
        "pages": 0,
        "input_chars": 0,
        "output_tokens": 0,
        "cached_tokens": None,
        "latency_ms": 0,
        "cpu_ms": 0,
        "cost_usd": None,
    }


def test_group_runner_projects_each_trial_once_and_recomputes_saved_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run a full group with a native failure packet and independently recompute it."""
    adapter_file = Path(__file__)
    batch_dir = run_group(
        group_key="21.steering",
        adapter_file=adapter_file,
        product_files=[adapter_file],
        evidence_layer="synthetic",
        output_root=tmp_path / "batches",
        batch_id="steering-synthetic-001",
    )

    artifact = json.loads((batch_dir / "batch.json").read_text(encoding="utf-8"))
    assert artifact["state"] == "complete"
    assert artifact["evidence_layer"] == "synthetic"
    assert len(artifact["observations"]) == 8
    assert all(row["attempt_state"] == "projected" for row in artifact["observations"])
    contract = load_contract()
    registered_group = next(
        item for item in contract.registration["groups"] if item["group_key"] == "21.steering"
    )
    dataset_group = next(
        item for item in contract.dataset["groups"] if item["group_key"] == "21.steering"
    )
    expected_order = [
        {"case_key": case["case_key"], "arm": arm}
        for case in dataset_group["cases"]
        for arm in registered_group["arms"]
    ]
    assert artifact["trial_order"] == expected_order
    assert "stimulus" not in json.dumps(artifact)
    assert "raw_prompt" not in json.dumps(artifact)
    assert "raw_answer" not in json.dumps(artifact)
    assert "filesystem_path" not in json.dumps(artifact)

    reviewed = verify_batch(
        batch_dir,
        adapter_file=adapter_file,
        product_files=[adapter_file],
        expected_evidence_layer="synthetic",
    )
    assert reviewed["accepted"] is True
    assert reviewed["evidence_layer"] == "synthetic"
    assert len(reviewed["observation_reviews"]) == 8
    assert {row["status"] for row in reviewed["observation_reviews"]} == {"failed"}
    assert reviewed["counts"]["failed_trial_count"] == 8
    assert reviewed["counts"]["unscored_trial_count"] == 0
    assert len(reviewed["pair_reviews"]) == 4
    assert reviewed["group_pair_reports"][0]["decision"] == "hold_unresolved"

    monkeypatch.setattr(runner, "_load_adapter_file", lambda _path: pytest.fail("adapter loaded"))
    assert verify_batch(
        batch_dir,
        adapter_file=adapter_file,
        product_files=[adapter_file],
        expected_evidence_layer="synthetic",
    )["accepted"]


def test_interruption_preserves_gap_without_retry_and_existing_batch_is_not_overwritten(
    tmp_path: Path,
) -> None:
    """Keep the interrupted slot separate from unstarted trials and refuse overwrite."""
    calls = 0

    def interrupting_adapter(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
        del stimulus
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return _unscored_packet(case_key, arm)

    adapter_file = Path(__file__)
    batch_dir = _run_group(
        group_key="21.steering",
        adapter_file=adapter_file,
        product_files=[adapter_file],
        evidence_layer="synthetic",
        output_root=tmp_path / "batches",
        batch_id="steering-interrupted-001",
        adapter_loader=lambda _path: interrupting_adapter,
        adapter_root=Path(__file__).parent,
    )

    assert calls == 2
    artifact = json.loads((batch_dir / "batch.json").read_text(encoding="utf-8"))
    assert artifact["state"] == "interrupted"
    assert artifact["observations"][0]["attempt_state"] == "projected"
    assert artifact["observations"][1]["error_code"] == "execution_interrupted"
    assert sum(row["attempt_state"] == "not_run" for row in artifact["observations"]) == 6
    reviewed = verify_batch(
        batch_dir,
        adapter_file=adapter_file,
        product_files=[adapter_file],
        expected_evidence_layer="synthetic",
    )
    assert reviewed["accepted"] is True
    assert reviewed["state"] == "interrupted"
    assert reviewed["counts"]["interrupted_trial_count"] == 1
    assert reviewed["counts"]["failed_trial_count"] == 0
    assert reviewed["counts"]["unscored_trial_count"] == 1
    assert reviewed["counts"]["not_run_count"] == 6

    try:
        run_group(
            group_key="21.steering",
            adapter_file=adapter_file,
            product_files=[adapter_file],
            evidence_layer="synthetic",
            output_root=tmp_path / "batches",
            batch_id="steering-interrupted-001",
        )
    except Runtime36RunnerError as error:
        assert error.code == "batch_directory_unavailable"
    else:
        raise AssertionError("existing batch directory was accepted")


def test_synthetic_callback_cannot_claim_local_execution(tmp_path: Path) -> None:
    """Reject a synthetic callback that reports a local execution source."""
    adapter_file = Path(__file__)

    def mislabelled_adapter(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
        packet = run_case(case_key, stimulus, arm)
        packet["execution_source"] = "local_execution"
        return packet

    batch_dir = _run_group(
        group_key="21.steering",
        adapter_file=adapter_file,
        product_files=[adapter_file],
        evidence_layer="synthetic",
        output_root=tmp_path / "batches",
        batch_id="steering-layer-mismatch-001",
        adapter_loader=lambda _path: mislabelled_adapter,
        adapter_root=Path(__file__).parent,
    )
    artifact = _read_artifact(batch_dir)
    assert artifact["evidence_layer"] == "synthetic"
    assert artifact["counts"]["projected_trial_count"] == 0
    assert {row["error_code"] for row in artifact["observations"]} == {"execution_source_mismatch"}
    with pytest.raises(Runtime36RunnerError, match="evidence_layer_mismatch"):
        verify_batch(
            batch_dir,
            adapter_file=adapter_file,
            product_files=[adapter_file],
            expected_evidence_layer="local_execution",
        )


def test_multi_pair_group_reuses_one_projection_per_case_and_arm(tmp_path: Path) -> None:
    """One multi-arm run supplies every registered pair without repeated callbacks."""
    calls: list[tuple[str, str]] = []

    def unscored_adapter(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
        calls.append((case_key, arm))
        packet = _unscored_packet(case_key, arm)
        packet["input_chars"] = len(stimulus["stimulus"])
        return packet

    adapter_file = Path(__file__)
    batch_dir = _run_group(
        group_key="19.compression",
        adapter_file=adapter_file,
        product_files=[adapter_file],
        evidence_layer="synthetic",
        output_root=tmp_path / "batches",
        batch_id="compression-unscored-001",
        adapter_loader=lambda _path: unscored_adapter,
        adapter_root=Path(__file__).parent,
    )
    reviewed = verify_batch(
        batch_dir,
        adapter_file=adapter_file,
        product_files=[adapter_file],
        expected_evidence_layer="synthetic",
    )
    artifact = _read_artifact(batch_dir)
    assert len(calls) == 16
    assert len(set(calls)) == 16
    assert len(artifact["observations"]) == 16
    assert len(reviewed["pair_reviews"]) == 12
    assert len(reviewed["group_pair_reports"]) == 3
    assert all(report["paired_trial_count"] == 4 for report in reviewed["group_pair_reports"])


def test_public_runner_rejects_adapter_outside_eval(tmp_path: Path) -> None:
    """Only reviewed repository eval files can be imported as adapters."""
    external_adapter = tmp_path / "external_adapter.py"
    external_adapter.write_text("def run_case(case_key, stimulus, arm): pass\n", encoding="utf-8")
    with pytest.raises(Runtime36RunnerError, match="source_file_invalid"):
        run_group(
            "21.steering",
            adapter_file=external_adapter,
            product_files=[Path(__file__)],
            evidence_layer="synthetic",
            output_root=tmp_path / "batches",
            batch_id="outside-eval-001",
        )


def _fresh_batch(tmp_path: Path, batch_id: str) -> tuple[Path, Path]:
    adapter_file = Path(__file__)
    batch_dir = run_group(
        group_key="21.steering",
        adapter_file=adapter_file,
        product_files=[adapter_file],
        evidence_layer="synthetic",
        output_root=tmp_path / "batches",
        batch_id=batch_id,
    )
    return batch_dir, adapter_file


def _read_artifact(batch_dir: Path) -> dict[str, Any]:
    return json.loads((batch_dir / "batch.json").read_text(encoding="utf-8"))


def _write_tampered(batch_dir: Path, artifact: dict[str, Any]) -> None:
    body = {key: value for key, value in artifact.items() if key != "evidence_sha256"}
    artifact["evidence_sha256"] = _digest(body)
    (batch_dir / "batch.json").write_text(
        json.dumps(artifact, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )


def _digest(value: object) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _verify(batch_dir: Path, adapter_file: Path) -> dict[str, Any]:
    return verify_batch(
        batch_dir,
        adapter_file=adapter_file,
        product_files=[adapter_file],
        expected_evidence_layer="synthetic",
    )


def test_verifier_rejects_wrong_case_and_answer_fields(tmp_path: Path) -> None:
    """Reject projection identity drift and any answer-shaped extra field."""
    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-case-001")
    artifact = _read_artifact(batch_dir)
    artifact["observations"][0]["projection"]["case_key"] = "r36-not-registered"
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="projection_binding_mismatch"):
        _verify(batch_dir, adapter_file)

    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-answer-001")
    artifact = _read_artifact(batch_dir)
    artifact["observations"][0]["projection"]["raw_answer"] = "forbidden"
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="projection_fields_invalid"):
        _verify(batch_dir, adapter_file)


def test_verifier_rejects_forged_success_and_missing_or_duplicate_trials(
    tmp_path: Path,
) -> None:
    """Reject false saved reviews and denominator manipulation."""
    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-success-001")
    artifact = _read_artifact(batch_dir)
    artifact["reviewed_observations"][0]["review"]["status"] = "passed"
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="review_summary_mismatch"):
        _verify(batch_dir, adapter_file)

    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-missing-001")
    artifact = _read_artifact(batch_dir)
    artifact["observations"].pop()
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="missing_trial"):
        _verify(batch_dir, adapter_file)

    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-duplicate-001")
    artifact = _read_artifact(batch_dir)
    artifact["observations"].append(copy.deepcopy(artifact["observations"][0]))
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="duplicate_trial"):
        _verify(batch_dir, adapter_file)


def test_verifier_rejects_arm_version_digest_and_evidence_layer_mismatch(
    tmp_path: Path,
) -> None:
    """Reject wrong arm, source version, evidence hash, and declared source layer."""
    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-binding-001")
    artifact = _read_artifact(batch_dir)
    artifact["observations"][0]["arm"] = "wrong-arm"
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="projection_binding_mismatch"):
        _verify(batch_dir, adapter_file)

    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-version-001")
    artifact = _read_artifact(batch_dir)
    artifact["fingerprints"]["product_sha256"] = "0" * 64
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="version_mismatch"):
        _verify(batch_dir, adapter_file)

    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-digest-001")
    artifact = _read_artifact(batch_dir)
    artifact["observations"][0]["projection"]["usage"]["latency_ms"] = 1
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="projection_hash_mismatch"):
        _verify(batch_dir, adapter_file)

    batch_dir, adapter_file = _fresh_batch(tmp_path, "tamper-layer-001")
    artifact = _read_artifact(batch_dir)
    artifact["evidence_layer"] = "local_execution"
    _write_tampered(batch_dir, artifact)
    with pytest.raises(Runtime36RunnerError, match="evidence_layer_mismatch"):
        verify_batch(
            batch_dir,
            adapter_file=adapter_file,
            product_files=[adapter_file],
            expected_evidence_layer="local_execution",
        )
