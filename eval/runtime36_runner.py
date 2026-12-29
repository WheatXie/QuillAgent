"""Group-scoped execution and read-only review for runtime36 evidence.

The runner stores only protocol projections and structural metadata. A digest
detects accidental edits; it does not authenticate who executed an adapter.
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal, cast

from eval.runtime36_protocol import (
    EVAL_DIR,
    ProtocolViolationError,
    Runtime36Contract,
    load_contract,
    review_group_pair,
    review_observation,
    review_pair,
    run_case_adapter,
)

EvidenceLayer = Literal["synthetic", "local_execution"]
Adapter = Callable[[str, dict[str, str], str], dict[str, Any]]

_REPO_ROOT = EVAL_DIR.parent.resolve()
_BATCH_FILE = "batch.json"
_BATCH_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,47}\Z")
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_MAX_BATCH_BYTES = 10 * 1024 * 1024
_ARTIFACT_FIELDS = frozenset(
    {
        "schema_version",
        "batch_id",
        "group_key",
        "evidence_layer",
        "state",
        "fingerprints",
        "trial_order",
        "observations",
        "reviewed_observations",
        "pair_reviews",
        "group_pair_reports",
        "counts",
        "evidence_sha256",
    }
)
_OBSERVATION_FIELDS = frozenset({"case_key", "arm", "attempt_state", "error_code", "projection"})
_SUMMARY_FIELDS = (
    "reviewed_observations",
    "pair_reviews",
    "group_pair_reports",
    "counts",
)


class Runtime36RunnerError(ValueError):
    """Runner rejection carrying only a stable short code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def run_group(
    group_key: str,
    *,
    adapter_file: str | Path,
    product_files: Sequence[str | Path],
    evidence_layer: EvidenceLayer,
    output_root: str | Path,
    batch_id: str,
) -> Path:
    """Run one registered group once per case/arm and persist a new batch.

    ``adapter_file`` must be a reviewed ordinary Python file beneath ``eval/``
    and export ``run_case(case_key, stimulus, arm)``. ``product_files`` must
    explicitly name the Python source files whose content is being measured.
    The adapter may use ``asyncio.run`` internally for synchronous DB seams.
    """
    return _run_group(
        group_key=group_key,
        adapter_file=adapter_file,
        product_files=product_files,
        evidence_layer=evidence_layer,
        output_root=output_root,
        batch_id=batch_id,
        adapter_loader=_load_adapter_file,
        adapter_root=EVAL_DIR,
    )


def _run_group(
    *,
    group_key: str,
    adapter_file: str | Path,
    product_files: Sequence[str | Path],
    evidence_layer: EvidenceLayer,
    output_root: str | Path,
    batch_id: str,
    adapter_loader: Callable[[Path], Adapter],
    adapter_root: Path,
) -> Path:
    if not isinstance(group_key, str) or not group_key:
        raise Runtime36RunnerError("group_key_invalid")
    if evidence_layer not in {"synthetic", "local_execution"}:
        raise Runtime36RunnerError("evidence_layer_invalid")
    if not isinstance(batch_id, str) or not _BATCH_ID.fullmatch(batch_id):
        raise Runtime36RunnerError("batch_id_invalid")

    contract = load_contract()
    cases, arms, pairs = _registered_group(contract, group_key)
    adapter_path = _source_file(adapter_file, adapter_root)
    product_paths = _product_files(product_files)
    adapter_sha256 = _file_sha256(adapter_path)
    product_sha256 = _product_fingerprint(product_paths)
    root = Path(output_root).expanduser()
    try:
        root.mkdir(parents=True, exist_ok=True)
        if (root / batch_id).exists():
            raise Runtime36RunnerError("batch_directory_unavailable")
    except OSError:
        raise Runtime36RunnerError("batch_directory_unavailable") from None
    adapter = adapter_loader(adapter_path)
    _check_adapter_signature(adapter)

    fingerprints = {
        "protocol_sha256": contract.registration_sha256,
        "dataset_sha256": contract.dataset_sha256,
        "adapter_sha256": adapter_sha256,
        "product_sha256": product_sha256,
    }
    trial_order = [{"case_key": case_key, "arm": arm} for case_key in cases for arm in arms]
    observations = [
        {
            "case_key": item["case_key"],
            "arm": item["arm"],
            "attempt_state": "not_run",
            "error_code": None,
            "projection": None,
        }
        for item in trial_order
    ]
    try:
        batch_dir = root / batch_id
        batch_dir.mkdir(exist_ok=False)
    except OSError:
        raise Runtime36RunnerError("batch_directory_unavailable") from None

    state = "running"
    _write_artifact(
        batch_dir,
        _make_artifact(
            contract,
            batch_id,
            group_key,
            evidence_layer,
            state,
            fingerprints,
            trial_order,
            observations,
            pairs,
            cases,
        ),
    )

    try:
        for index, item in enumerate(trial_order):
            case_key, arm = item["case_key"], item["arm"]

            def invoke(stimulus: dict[str, str], requested_arm: str) -> dict[str, Any]:
                return adapter(stimulus["case_key"], stimulus, requested_arm)

            try:
                projection = run_case_adapter(contract, case_key, arm, invoke)
                if projection["execution_source"] != evidence_layer:
                    observations[index]["attempt_state"] = "adapter_error"
                    observations[index]["error_code"] = "execution_source_mismatch"
                else:
                    observations[index]["attempt_state"] = "projected"
                    observations[index]["projection"] = projection
            except KeyboardInterrupt:
                observations[index]["attempt_state"] = "adapter_error"
                observations[index]["error_code"] = "execution_interrupted"
                raise
            except ProtocolViolationError as error:
                observations[index]["attempt_state"] = "adapter_error"
                observations[index]["error_code"] = error.code

            _write_artifact(
                batch_dir,
                _make_artifact(
                    contract,
                    batch_id,
                    group_key,
                    evidence_layer,
                    state,
                    fingerprints,
                    trial_order,
                    observations,
                    pairs,
                    cases,
                ),
            )
    except KeyboardInterrupt:
        state = "interrupted"
        _write_artifact(
            batch_dir,
            _make_artifact(
                contract,
                batch_id,
                group_key,
                evidence_layer,
                state,
                fingerprints,
                trial_order,
                observations,
                pairs,
                cases,
            ),
        )
        return batch_dir

    state = "complete"
    _write_artifact(
        batch_dir,
        _make_artifact(
            contract,
            batch_id,
            group_key,
            evidence_layer,
            state,
            fingerprints,
            trial_order,
            observations,
            pairs,
            cases,
        ),
    )
    return batch_dir


def verify_batch(
    batch_dir: str | Path,
    adapter_file: str | Path,
    product_files: Sequence[str | Path],
    expected_evidence_layer: EvidenceLayer,
) -> dict[str, Any]:
    """Recompute a saved batch without importing or executing its adapter."""
    if expected_evidence_layer not in {"synthetic", "local_execution"}:
        raise Runtime36RunnerError("evidence_layer_invalid")
    contract = load_contract()
    batch_directory = Path(batch_dir).expanduser()
    batch_path = batch_directory / _BATCH_FILE
    try:
        if batch_path.stat().st_size > _MAX_BATCH_BYTES:
            raise Runtime36RunnerError("batch_size_invalid")
        raw = batch_path.read_bytes()
        artifact = json.loads(
            raw.decode("utf-8"),
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
            object_pairs_hook=_unique_object,
        )
    except Runtime36RunnerError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise Runtime36RunnerError("batch_artifact_unavailable") from None

    if not isinstance(artifact, dict) or set(artifact) != _ARTIFACT_FIELDS:
        raise Runtime36RunnerError("batch_fields_invalid")
    supplied_digest = artifact.get("evidence_sha256")
    body = {key: value for key, value in artifact.items() if key != "evidence_sha256"}
    if not isinstance(supplied_digest, str) or supplied_digest != _json_sha256(body):
        raise Runtime36RunnerError("batch_hash_mismatch")

    group_key = artifact.get("group_key")
    if not isinstance(group_key, str):
        raise Runtime36RunnerError("group_key_invalid")
    cases, arms, pairs = _registered_group(contract, group_key)
    adapter_path = _source_file(adapter_file, EVAL_DIR)
    product_paths = _product_files(product_files)
    expected_fingerprints = {
        "protocol_sha256": contract.registration_sha256,
        "dataset_sha256": contract.dataset_sha256,
        "adapter_sha256": _file_sha256(adapter_path),
        "product_sha256": _product_fingerprint(product_paths),
    }
    if artifact.get("fingerprints") != expected_fingerprints:
        raise Runtime36RunnerError("version_mismatch")
    if artifact.get("evidence_layer") != expected_evidence_layer:
        raise Runtime36RunnerError("evidence_layer_mismatch")
    if artifact.get("schema_version") != 1:
        raise Runtime36RunnerError("batch_version_invalid")
    if not isinstance(artifact.get("batch_id"), str) or not _BATCH_ID.fullmatch(
        artifact["batch_id"]
    ):
        raise Runtime36RunnerError("batch_id_invalid")
    if batch_directory.name != artifact["batch_id"]:
        raise Runtime36RunnerError("batch_identity_mismatch")

    expected_order = [{"case_key": case_key, "arm": arm} for case_key in cases for arm in arms]
    if artifact.get("trial_order") != expected_order:
        raise Runtime36RunnerError("trial_order_mismatch")
    observations = artifact.get("observations")
    if not isinstance(observations, list):
        raise Runtime36RunnerError("observations_invalid")
    rows = _validate_observations(contract, observations, expected_order, expected_evidence_layer)
    state = artifact.get("state")
    if state not in {"running", "interrupted", "complete"}:
        raise Runtime36RunnerError("batch_state_invalid")
    if state == "complete" and any(row["attempt_state"] == "not_run" for row in rows):
        raise Runtime36RunnerError("completed_batch_has_gap")

    recomputed = _make_artifact(
        contract,
        artifact["batch_id"],
        group_key,
        expected_evidence_layer,
        state,
        expected_fingerprints,
        expected_order,
        rows,
        pairs,
        cases,
    )
    if any(artifact[field] != recomputed[field] for field in _SUMMARY_FIELDS):
        raise Runtime36RunnerError("review_summary_mismatch")
    return {
        "accepted": True,
        "state": state,
        "evidence_layer": expected_evidence_layer,
        "observation_reviews": [item["review"] for item in recomputed["reviewed_observations"]],
        **{field: recomputed[field] for field in _SUMMARY_FIELDS},
    }


def _registered_group(
    contract: Runtime36Contract, group_key: str
) -> tuple[list[str], list[str], list[dict[str, str]]]:
    groups = contract.registration.get("groups")
    dataset_groups = contract.dataset.get("groups")
    if not isinstance(groups, list) or not isinstance(dataset_groups, list):
        raise Runtime36RunnerError("registration_invalid")
    registration_group = next(
        (item for item in groups if isinstance(item, dict) and item.get("group_key") == group_key),
        None,
    )
    dataset_group = next(
        (
            item
            for item in dataset_groups
            if isinstance(item, dict) and item.get("group_key") == group_key
        ),
        None,
    )
    if not isinstance(registration_group, dict) or not isinstance(dataset_group, dict):
        raise Runtime36RunnerError("group_key_unknown")
    cases_data, arms_data, pairs_data = (
        dataset_group.get("cases"),
        registration_group.get("arms"),
        registration_group.get("pairs"),
    )
    if (
        not isinstance(cases_data, list)
        or not isinstance(arms_data, list)
        or not isinstance(pairs_data, list)
    ):
        raise Runtime36RunnerError("registration_invalid")
    cases: list[str] = []
    for item in cases_data:
        if not isinstance(item, dict) or not isinstance(item.get("case_key"), str):
            raise Runtime36RunnerError("case_order_invalid")
        cases.append(item["case_key"])
    if not cases or any(not item for item in cases) or len(set(cases)) != len(cases):
        raise Runtime36RunnerError("case_order_invalid")
    if (
        not arms_data
        or not all(isinstance(item, str) and item for item in arms_data)
        or len(set(arms_data)) != len(arms_data)
    ):
        raise Runtime36RunnerError("arm_order_invalid")
    pairs: list[dict[str, str]] = []
    for pair in pairs_data:
        if (
            not isinstance(pair, dict)
            or not isinstance(pair.get("control_arm"), str)
            or not isinstance(pair.get("candidate_arm"), str)
        ):
            raise Runtime36RunnerError("pair_registration_invalid")
        pairs.append({"control_arm": pair["control_arm"], "candidate_arm": pair["candidate_arm"]})
    return cases, list(arms_data), pairs


def _source_file(value: str | Path, allowed_root: Path) -> Path:
    try:
        path = Path(value).expanduser().resolve(strict=True)
        path.relative_to(allowed_root.resolve(strict=True))
        is_file = path.is_file()
    except (OSError, RuntimeError, ValueError):
        raise Runtime36RunnerError("source_file_invalid") from None
    if not is_file or path.suffix != ".py":
        raise Runtime36RunnerError("source_file_invalid")
    return path


def _product_files(values: Sequence[str | Path]) -> list[Path]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence) or not values:
        raise Runtime36RunnerError("product_sources_invalid")
    files = [_source_file(value, _REPO_ROOT) for value in values]
    if len(set(files)) != len(files):
        raise Runtime36RunnerError("product_sources_duplicate")
    return sorted(files, key=lambda item: item.relative_to(_REPO_ROOT).as_posix())


def _file_sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        raise Runtime36RunnerError("source_file_unavailable") from None


def _product_fingerprint(paths: Sequence[Path]) -> str:
    entries = [
        {
            "source_id": path.relative_to(_REPO_ROOT).as_posix(),
            "sha256": _file_sha256(path),
        }
        for path in paths
    ]
    return _json_sha256(entries)


def _load_adapter_file(path: Path) -> Adapter:
    module_name = f"_runtime36_adapter_{_file_sha256(path)}"
    cached = sys.modules.get(module_name)
    if cached is not None:
        callback = getattr(cached, "run_case", None)
        if callable(callback):
            return cast(Adapter, callback)
        raise Runtime36RunnerError("adapter_entrypoint_invalid")
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise Runtime36RunnerError("adapter_load_failed")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    except Runtime36RunnerError:
        raise
    except Exception:  # noqa: BLE001 -- sanitize adapter import errors without swallowing interrupts
        sys.modules.pop(module_name, None)
        raise Runtime36RunnerError("adapter_load_failed") from None
    callback = getattr(module, "run_case", None)
    if not callable(callback):
        sys.modules.pop(module_name, None)
        raise Runtime36RunnerError("adapter_entrypoint_invalid")
    return cast(Adapter, callback)


def _check_adapter_signature(adapter: Adapter) -> None:
    try:
        parameters = list(inspect.signature(adapter).parameters.values())
    except (TypeError, ValueError):
        raise Runtime36RunnerError("adapter_signature_invalid") from None
    if (
        len(parameters) != 3
        or tuple(item.name for item in parameters)
        != (
            "case_key",
            "stimulus",
            "arm",
        )
        or any(
            item.kind
            not in {inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD}
            or item.default is not inspect.Parameter.empty
            for item in parameters
        )
    ):
        raise Runtime36RunnerError("adapter_signature_invalid")


def _validate_observations(
    contract: Runtime36Contract,
    observations: list[Any],
    expected_order: list[dict[str, str]],
    evidence_layer: EvidenceLayer,
) -> list[dict[str, Any]]:
    expected_identities = [(item["case_key"], item["arm"]) for item in expected_order]
    found: list[tuple[str, str]] = []
    rows: list[dict[str, Any]] = []
    for item in observations:
        if not isinstance(item, dict) or set(item) != _OBSERVATION_FIELDS:
            raise Runtime36RunnerError("observation_record_invalid")
        case_key, arm = item.get("case_key"), item.get("arm")
        if not isinstance(case_key, str) or not isinstance(arm, str):
            raise Runtime36RunnerError("observation_identity_invalid")
        identity = (case_key, arm)
        if identity in found:
            raise Runtime36RunnerError("duplicate_trial")
        found.append(identity)
        attempt_state = item.get("attempt_state")
        error_code = item.get("error_code")
        projection = item.get("projection")
        if attempt_state == "projected":
            if error_code is not None or not isinstance(projection, dict):
                raise Runtime36RunnerError("observation_record_invalid")
            if projection.get("case_key") != case_key or projection.get("arm") != arm:
                raise Runtime36RunnerError("projection_binding_mismatch")
            if projection.get("execution_source") != evidence_layer:
                raise Runtime36RunnerError("evidence_layer_mismatch")
            try:
                review_observation(contract, projection)
            except ProtocolViolationError as error:
                raise Runtime36RunnerError(error.code) from None
        elif attempt_state == "adapter_error":
            if (
                projection is not None
                or not isinstance(error_code, str)
                or not _ERROR_CODE.fullmatch(error_code)
            ):
                raise Runtime36RunnerError("observation_record_invalid")
        elif attempt_state == "not_run":
            if projection is not None or error_code is not None:
                raise Runtime36RunnerError("observation_record_invalid")
        else:
            raise Runtime36RunnerError("observation_state_invalid")
        rows.append(item)
    if len(found) != len(expected_identities):
        raise Runtime36RunnerError("missing_trial")
    if found != expected_identities:
        raise Runtime36RunnerError("trial_order_mismatch")
    return rows


def _make_artifact(  # noqa: PLR0917 -- joins one group's frozen inputs to its persisted view
    contract: Runtime36Contract,
    batch_id: str,
    group_key: str,
    evidence_layer: EvidenceLayer,
    state: str,
    fingerprints: dict[str, str],
    trial_order: list[dict[str, str]],
    observations: list[dict[str, Any]],
    pairs: list[dict[str, str]],
    cases: list[str],
) -> dict[str, Any]:
    reviewed_observations: list[dict[str, Any]] = []
    projection_by_identity: dict[tuple[str, str], dict[str, Any]] = {}
    for row in observations:
        projection = row["projection"]
        if row["attempt_state"] != "projected" or not isinstance(projection, dict):
            continue
        review = review_observation(contract, projection)
        reviewed_observations.append(
            {"case_key": row["case_key"], "arm": row["arm"], "review": review}
        )
        projection_by_identity[(row["case_key"], row["arm"])] = projection

    pair_reviews: list[dict[str, Any]] = []
    group_pair_reports: list[dict[str, Any]] = []
    for pair in pairs:
        control_arm = pair["control_arm"]
        candidate_arm = pair["candidate_arm"]
        control_rows = [
            projection_by_identity[(case_key, control_arm)]
            for case_key in cases
            if (case_key, control_arm) in projection_by_identity
        ]
        candidate_rows = [
            projection_by_identity[(case_key, candidate_arm)]
            for case_key in cases
            if (case_key, candidate_arm) in projection_by_identity
        ]
        control_by_key = {row["case_key"]: row for row in control_rows}
        candidate_by_key = {row["case_key"]: row for row in candidate_rows}
        for case_key in cases:
            control = control_by_key.get(case_key)
            candidate = candidate_by_key.get(case_key)
            if control is not None and candidate is not None:
                result = review_pair(contract, control, candidate)
                pair_reviews.append(
                    {
                        "control_arm": control_arm,
                        "candidate_arm": candidate_arm,
                        "case_key": case_key,
                        "review": result,
                    }
                )
        group_pair_reports.append(
            review_group_pair(
                contract,
                group_key,
                control_arm,
                candidate_arm,
                control_rows,
                candidate_rows,
            )
        )

    status_counts = Counter(
        row["review"]["status"] for row in reviewed_observations if isinstance(row["review"], dict)
    )
    counts = {
        "planned_trial_count": len(trial_order),
        "projected_trial_count": sum(row["attempt_state"] == "projected" for row in observations),
        "adapter_error_count": sum(row["attempt_state"] == "adapter_error" for row in observations),
        "interrupted_trial_count": sum(
            row["error_code"] == "execution_interrupted" for row in observations
        ),
        "not_run_count": sum(row["attempt_state"] == "not_run" for row in observations),
        "review_status_counts": dict(sorted(status_counts.items())),
        "failed_trial_count": status_counts.get("failed", 0)
        + status_counts.get("abstained_wrong", 0),
        "unscored_trial_count": status_counts.get("missing_unknown", 0)
        + status_counts.get("skipped", 0)
        + status_counts.get("not_run", 0),
        "pair_trial_count": len(pair_reviews),
    }
    artifact: dict[str, Any] = {
        "schema_version": 1,
        "batch_id": batch_id,
        "group_key": group_key,
        "evidence_layer": evidence_layer,
        "state": state,
        "fingerprints": fingerprints,
        "trial_order": trial_order,
        "observations": observations,
        "reviewed_observations": reviewed_observations,
        "pair_reviews": pair_reviews,
        "group_pair_reports": group_pair_reports,
        "counts": counts,
    }
    artifact["evidence_sha256"] = _json_sha256(artifact)
    return artifact


def _write_artifact(batch_dir: Path, artifact: dict[str, Any]) -> None:
    payload = json.dumps(
        artifact, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=batch_dir, prefix=".batch-", suffix=".tmp", delete=False
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(batch_dir / _BATCH_FILE)
    except OSError:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise Runtime36RunnerError("batch_write_failed") from None


def _json_sha256(value: object) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate_json_key")
        value[key] = item
    return value
