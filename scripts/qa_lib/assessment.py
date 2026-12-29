"""Static module assessment inventory and projection of existing strict QA comparisons."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, cast

from qa_lib.catalog import EVAL_BY_ID, REPO_ROOT

ASSESSMENT_MATRIX_PATH = REPO_ROOT / "eval" / "assessment-matrix.v1.json"
METHODS_PATH = REPO_ROOT / "study" / "benchmarks" / "rag-v3" / "methodology" / "modules.json"
SCHEMA_VERSION = "folio.assessment-matrix.v1"
ACTUAL_STATUSES = {"executed", "frozen-only", "test-only", "not-built"}
HISTORICAL_STATUSES = {"frozen-only", "not-recorded"}
LOCAL_STATUSES = {"executed", "frozen-only", "test-only", "not-run"}
EVIDENCE_TYPES = {"synthetic", "frozen_replay", "local_execution", "live_model", "human_review"}
EXTENSION_IDS = {
    "extension_skill",
    "extension_tool",
    "extension_memory",
    "extension_cross_session",
    "extension_ui",
}
SUPPLEMENTAL_SPEC_REFS = {"docs/specs/folio-20261229/EVALUATION.md"}
ROW_FIELDS = {
    "id",
    "title",
    "kind",
    "actual_status",
    "historical_status",
    "local_status",
    "owner_role",
    "commands",
    "evidence_types",
    "denominators",
    "quality",
    "stability",
    "redlines",
    "human_review",
    "cost",
    "gaps",
    "legacy_refs",
}


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("matrix_duplicate_key")
        result[key] = value
    return result


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _integer_or_none(value: Any) -> bool:
    return value is None or (type(value) is int and value >= 0)


def _expected_core_ids() -> set[str]:
    sources = json.loads(METHODS_PATH.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    if not isinstance(sources, list):
        raise ValueError("methodology_source_invalid")
    ids = {row["id"] for row in sources if isinstance(row, dict) and _text(row.get("id"))}
    if len(ids) != 16 or not all(_text(item) for item in ids):
        raise ValueError("methodology_module_ids")
    return ids


def validate_assessment_matrix(matrix: Any) -> dict[str, Any]:
    """Reject missing modules, hidden denominator blanks, and incomplete row evidence."""
    if not isinstance(matrix, dict) or matrix.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("matrix_schema")
    if not _text(matrix.get("source_spec")) or not isinstance(matrix.get("status_semantics"), dict):
        raise ValueError("matrix_source")
    _validate_module_rows(matrix.get("modules"))
    _validate_snapshot(matrix.get("assessment_snapshot"))
    _validate_suite_mapping(matrix)
    return matrix


def _validate_module_rows(rows: Any) -> None:
    if not isinstance(rows, list):
        raise ValueError("matrix_modules")
    ids = [row.get("id") for row in rows if isinstance(row, dict)]
    expected = _expected_core_ids() | EXTENSION_IDS
    if (
        len(rows) != 21
        or len(ids) != len(rows)
        or len(ids) != len(set(ids))
        or set(ids) != expected
    ):
        raise ValueError("matrix_module_ids")
    for row in rows:
        _validate_row(row)


def _validate_row(row: Any) -> None:
    if not isinstance(row, dict) or not row.keys() >= ROW_FIELDS:
        raise ValueError("matrix_row_fields")
    _validate_row_identity(row)
    _validate_row_evidence(row)
    _validate_denominators(row["denominators"])
    _validate_quality(row["quality"])
    _validate_stability(row["stability"])
    _validate_strings(row["redlines"], "matrix_redlines")
    _validate_human_review(row["human_review"])
    _validate_cost(row["cost"])
    _validate_strings(row["gaps"], "matrix_gaps")
    _validate_row_references(row)


def _validate_row_identity(row: dict[str, Any]) -> None:
    expected_kind = "extension" if row["id"] in EXTENSION_IDS else "core"
    if row["kind"] != expected_kind or not _text(row["title"]):
        raise ValueError("matrix_row_identity")
    if expected_kind == "core" and row.get("methodology_module_id") != row["id"]:
        raise ValueError("matrix_module_reference")
    if row["actual_status"] not in ACTUAL_STATUSES:
        raise ValueError("matrix_actual_status")
    if row["historical_status"] not in HISTORICAL_STATUSES:
        raise ValueError("matrix_historical_status")
    if row["local_status"] not in LOCAL_STATUSES or not _text(row["owner_role"]):
        raise ValueError("matrix_local_status")


def _validate_row_evidence(row: dict[str, Any]) -> None:
    commands = row["commands"]
    if (
        not isinstance(commands, list)
        or not commands
        or not all(_text(command) for command in commands)
    ):
        raise ValueError("matrix_commands")
    evidence = row["evidence_types"]
    if not isinstance(evidence, list) or not all(isinstance(item, str) for item in evidence):
        raise ValueError("matrix_evidence_types")
    if not set(evidence) <= EVIDENCE_TYPES:
        raise ValueError("matrix_evidence_types")
    _validate_local_run(row)


def _validate_local_run(row: dict[str, Any]) -> None:
    local = row.get("local_run")
    if not isinstance(local, dict) or not isinstance(local.get("eval_ids"), list):
        raise ValueError("matrix_local_run")
    ids = local["eval_ids"]
    if not all(_text(eval_id) for eval_id in ids):
        raise ValueError("matrix_local_run")
    if len(ids) != len(set(ids)):
        raise ValueError("matrix_local_run_duplicates")
    types = local.get("evidence_types")
    if not isinstance(types, list) or not all(
        isinstance(item, str) and item in EVIDENCE_TYPES for item in types
    ):
        raise ValueError("matrix_local_evidence_types")
    if row["local_status"] == "executed" and ids and (not types or not row["evidence_types"]):
        raise ValueError("matrix_executed_without_evidence")
    if ids and (not _text(local.get("run_id")) or not _text(local.get("summary_ref"))):
        raise ValueError("matrix_local_run_reference")
    if not _text(local.get("note")):
        raise ValueError("matrix_local_run_note")


def _validate_row_references(row: dict[str, Any]) -> None:
    refs = row["legacy_refs"]
    _validate_strings(refs, "matrix_legacy_refs")
    stable_refs = [ref for ref in refs if ref not in SUPPLEMENTAL_SPEC_REFS]
    if not stable_refs or any(not _valid_reference(ref) for ref in stable_refs):
        raise ValueError("matrix_reference_missing")


def _validate_denominators(value: Any) -> None:
    if not isinstance(value, dict) or value.get("status") not in {"registered", "not_established"}:
        raise ValueError("denominator_status")
    items = value.get("items")
    if not isinstance(items, list):
        raise ValueError("denominator_items")
    if value["status"] == "not_established":
        _validate_unestablished_denominator(items, value.get("reason"))
        return
    if not items or value.get("reason") is not None:
        raise ValueError("denominator_registered")
    for item in items:
        _validate_denominator_item(item)


def _validate_unestablished_denominator(items: list[Any], reason: Any) -> None:
    if items or not _text(reason):
        raise ValueError("denominator_reason")


def _validate_denominator_item(item: Any) -> None:
    if not isinstance(item, dict) or not all(
        _text(item.get(key)) for key in ("dataset", "unit", "source")
    ):
        raise ValueError("denominator_item")
    values = [item.get(key) for key in ("unique_cases", "trials", "eligible")]
    if not all(_integer_or_none(entry) for entry in values):
        raise ValueError("denominator_value")
    if any(entry is None for entry in values) and not _text(item.get("null_reason")):
        raise ValueError("denominator_null_reason")
    unique_cases, trials, eligible = values
    if unique_cases is not None and trials is not None and unique_cases > trials:
        raise ValueError("denominator_unique_exceeds_trials")
    if eligible is not None and trials is not None and eligible > trials:
        raise ValueError("denominator_eligible_exceeds_trials")


def _validate_quality(value: Any) -> None:
    if not isinstance(value, dict) or value.get("threshold_state") not in {
        "module_specific",
        "not_measured",
        "no_threshold",
    }:
        raise ValueError("quality_state")
    if not _text(value.get("policy")) or not isinstance(value.get("known_regressions"), list):
        raise ValueError("quality_policy")
    for regression in value["known_regressions"]:
        _validate_regression(regression)


def _validate_regression(regression: Any) -> None:
    if not isinstance(regression, dict) or not _text(regression.get("run_id")):
        raise ValueError("quality_regression")
    metrics = regression.get("metrics")
    if not isinstance(metrics, list) or not metrics:
        raise ValueError("quality_regression_metrics")
    for metric in metrics:
        _validate_regression_metric(metric)


def _validate_regression_metric(metric: Any) -> None:
    if not isinstance(metric, dict) or not _text(metric.get("key")):
        raise ValueError("quality_regression_metric")
    if not all(_finite_number(metric.get(key)) for key in ("baseline", "current")):
        raise ValueError("quality_regression_value")
    if not _text(metric.get("unit")) or not _integer_or_none(metric.get("denominator")):
        raise ValueError("quality_regression_denominator")


def _finite_number(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _validate_stability(value: Any) -> None:
    if not isinstance(value, dict) or value.get("status") not in {"recorded", "not_measured"}:
        raise ValueError("stability_status")
    if not _text(value.get("detail")):
        raise ValueError("stability_detail")


def _validate_strings(value: Any, code: str) -> None:
    if not isinstance(value, list) or not value or not all(_text(item) for item in value):
        raise ValueError(code)


def _valid_reference(value: str) -> bool:
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        return False
    root = REPO_ROOT.resolve()
    candidate = (root / relative).resolve()
    return root in candidate.parents and candidate.is_file()


def _validate_human_review(value: Any) -> None:
    if not isinstance(value, dict) or value.get("status") not in {
        "performed",
        "partial",
        "not_performed",
    }:
        raise ValueError("human_review_status")
    if not _integer_or_none(value.get("reviewed_cases")) or not _integer_or_none(
        value.get("denominator")
    ):
        raise ValueError("human_review_denominator")
    if not _text(value.get("gap")):
        raise ValueError("human_review_gap")
    reviewed, denominator = value["reviewed_cases"], value["denominator"]
    if value["status"] == "not_performed" and reviewed not in (0, None):
        raise ValueError("human_review_not_performed_count")
    if value["status"] == "performed" and (
        reviewed is None or denominator is None or reviewed <= 0 or reviewed > denominator
    ):
        raise ValueError("human_review_performed_count")
    if value["status"] == "partial" and (
        reviewed is None or denominator is None or reviewed <= 0 or reviewed >= denominator
    ):
        raise ValueError("human_review_partial_count")


def _validate_cost(value: Any) -> None:
    if not isinstance(value, dict) or not _text(value.get("reason")):
        raise ValueError("cost_reason")
    for key in (
        "latest_run_new_model_tokens",
        "historical_model_tokens",
        "provider_billing",
        "end_to_end_agent_latency_ms",
    ):
        item = value.get(key)
        if item is not None and (not _finite_number(item) or item < 0):
            raise ValueError("cost_value")


def _validate_snapshot(value: Any) -> None:
    if not isinstance(value, dict) or not _text(value.get("run_id")):
        raise ValueError("assessment_snapshot")
    if value.get("evidence_type") != "declared_summary_metrics":
        raise ValueError("assessment_snapshot_evidence")
    offline_count = value.get("offline_eval_suites")
    candidate_count = value.get("candidate_suites")
    step_count = value.get("step_count")
    if not all(
        type(item) is int and item >= 0 for item in (offline_count, candidate_count, step_count)
    ):
        raise ValueError("assessment_snapshot_counts")
    offline_count = cast(int, offline_count)
    candidate_count = cast(int, candidate_count)
    step_count = cast(int, step_count)
    if offline_count + candidate_count != step_count or value.get("attachments") != "consistent":
        raise ValueError("assessment_snapshot_consistency")
    if not _text(value.get("summary_ref")) or not _text(value.get("git_commit")):
        raise ValueError("assessment_snapshot_reference")
    candidate_ids = value.get("candidate_eval_ids")
    if (
        not isinstance(candidate_ids, list)
        or len(candidate_ids) != candidate_count
        or not all(_text(item) for item in candidate_ids)
        or not _text(value.get("candidate_scope"))
        or type(value.get("candidate_passed")) is not bool
        or type(value.get("product_eligible")) is not bool
    ):
        raise ValueError("assessment_candidate_status")


def _validate_suite_mapping(matrix: dict[str, Any]) -> None:
    snapshot = matrix["assessment_snapshot"]
    offline_ids = {eval_id for row in matrix["modules"] for eval_id in row["local_run"]["eval_ids"]}
    candidate_ids = set(snapshot["candidate_eval_ids"])
    registered_ids = set(EVAL_BY_ID)
    if (
        not offline_ids <= registered_ids
        or not candidate_ids <= registered_ids
        or offline_ids & candidate_ids
        or len(offline_ids) != snapshot["offline_eval_suites"]
        or len(candidate_ids) != snapshot["candidate_suites"]
        or len(offline_ids | candidate_ids) != snapshot["step_count"]
    ):
        raise ValueError("assessment_suite_mapping")


def _validate_snapshot_mapping(
    matrix: dict[str, Any], summary: dict[str, Any], details: dict[str, Any]
) -> bool:
    snapshot = matrix["assessment_snapshot"]
    if summary.get("run_id") != snapshot["run_id"]:
        return False
    expected_ids = {
        eval_id for row in matrix["modules"] for eval_id in row["local_run"]["eval_ids"]
    } | set(snapshot["candidate_eval_ids"])
    if set(details) != expected_ids:
        raise ValueError("assessment_snapshot_suite_mapping")
    gate = summary.get("candidate_gate")
    if (
        not isinstance(gate, dict)
        or gate.get("intent") != "candidate_admission"
        or gate.get("scope") != snapshot["candidate_scope"]
        or gate.get("candidate_passed") is not snapshot["candidate_passed"]
        or gate.get("product_eligible") is not snapshot["product_eligible"]
    ):
        raise ValueError("assessment_candidate_summary_mismatch")
    return True


def load_assessment_matrix(path: Path = ASSESSMENT_MATRIX_PATH) -> dict[str, Any]:
    """Load and validate the versioned static assessment inventory."""
    matrix = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    return validate_assessment_matrix(matrix)


def review_assessment(
    matrix: dict[str, Any],
    *,
    attached: tuple[dict[str, Any], dict[str, Any]] | None = None,
    archive_comparison: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Project matrix completeness and, separately, an existing strict archive comparison."""
    validate_assessment_matrix(matrix)
    review = _base_review(matrix)
    if attached is None:
        if archive_comparison is not None:
            raise ValueError("comparison_without_attachment")
        return review
    return _review_attached(matrix, review, attached, archive_comparison)


def _base_review(matrix: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "assessment_snapshot": matrix["assessment_snapshot"],
        "matrix_complete": True,
        "matrix_status": "complete",
        "module_count": len(matrix["modules"]),
        "quality_status": "not_evaluated",
        "evidence_type": "static_matrix_only",
        "metric_recalculation": "not_performed",
        "run_evidence": None,
        "archive_compare": None,
        "aggregate_score": None,
        "product_eligibility": "not_assessed",
        "modules": matrix["modules"],
    }


def _review_attached(
    matrix: dict[str, Any],
    review: dict[str, Any],
    attached: tuple[dict[str, Any], dict[str, Any]],
    archive_comparison: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(attached, tuple) or len(attached) != 2:
        raise ValueError("attachment_shape")
    summary, details = attached
    if not isinstance(summary, dict) or not isinstance(details, dict):
        raise ValueError("attachment_shape")
    snapshot_aligned = _validate_snapshot_mapping(matrix, summary, details)

    review["evidence_type"] = "declared_summary_metrics"
    review["run_evidence"] = {
        "run_id": summary.get("run_id"),
        "git_commit": (summary.get("git") or {}).get("commit")
        if isinstance(summary.get("git"), dict)
        else None,
        "summary_status": summary.get("status"),
        "attachment_suite_count": len(details),
        "attachments_consistent": True,
        "snapshot_aligned": snapshot_aligned,
    }
    if archive_comparison is None or not isinstance(archive_comparison, dict):
        review["quality_status"] = "archive_incomplete"
        return review
    review["quality_status"] = _archive_quality_status(archive_comparison)
    review["archive_compare"] = archive_comparison
    return review


def _archive_quality_status(comparison: dict[str, Any]) -> str:
    gate = comparison.get("gate")
    if not isinstance(gate, dict) or type(gate.get("archive_passed")) is not bool:
        return "archive_incomplete"
    if gate["archive_passed"]:
        return "archive_passed"
    return "archive_regressed" if _has_comparable_regression(comparison) else "archive_incomplete"


def _has_comparable_regression(comparison: dict[str, Any]) -> bool:
    items = comparison.get("comparisons")
    if not isinstance(items, list):
        return False
    return any(
        isinstance(metric, dict)
        and metric.get("comparable") is True
        and metric.get("verdict") == "regressed"
        for item in items
        if isinstance(item, dict) and isinstance(item.get("metrics"), list)
        for metric in item["metrics"]
    )


def format_assessment_text(review: dict[str, Any]) -> str:
    """Render the full module matrix without a cross-module score."""
    lines = _format_assessment_header(review)
    lines.extend(_format_archive_compare(review))
    lines.append("")
    for row in review["modules"]:
        lines.extend(_format_assessment_row(row))
    return "\n".join(lines)


def _format_assessment_header(review: dict[str, Any]) -> list[str]:
    snapshot = review["assessment_snapshot"]
    return [
        f"评测矩阵快照 {snapshot['run_id']}：{review['module_count']}/21 行，清单完整性 {review['matrix_status']}。",
        f"质量状态：{review['quality_status']}（证据类型：{review['evidence_type']} | 不计算跨模块总分）。",
        (
            f"注册快照中的候选结果（非本次报告状态）：{', '.join(snapshot['candidate_eval_ids'])}，"
            f"scope={snapshot['candidate_scope']}，"
            f"candidate_passed={snapshot['candidate_passed']}，product_eligible={snapshot['product_eligible']}。"
        ),
    ]


def _format_archive_compare(review: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    evidence = review.get("run_evidence")
    if evidence is not None:
        lines.append(
            "报告："
            f"{evidence.get('run_id')} / {evidence.get('git_commit')}，"
            f"summary={evidence.get('summary_status')}，"
            f"附件={evidence.get('attachment_suite_count')} 套且一致。"
        )
        lines.append("质量复核来源为 summary 已声明指标；本命令没有逐题重算。")
        if review.get("recheck_command"):
            lines.append(f"复核命令：{review['recheck_command']}")
    comparison = review.get("archive_compare")
    if not isinstance(comparison, dict) or not isinstance(comparison.get("gate"), dict):
        return lines
    gate = comparison["gate"]
    failures = gate.get("failures", [])
    lines.append(
        f"严格归档对比：{'通过' if gate.get('archive_passed') else '拒绝'}；"
        f"失败项 {len(failures)}；不授予产品资格。"
    )
    lines.extend(f"  - {item}" for item in failures)
    return lines


def _format_assessment_row(row: dict[str, Any]) -> list[str]:
    den = row["denominators"]
    denominator_text = _format_denominators(den)
    lines = [
        (
            f"{row['id']} | {row['actual_status']} | 历史 {row['historical_status']} | "
            f"本地 {row['local_status']} | {row['owner_role']}"
        ),
        f"  分母：{denominator_text}",
        f"  复核：{' | '.join(row['commands'])}",
        f"  稳定性：{row['stability']['status']} | {row['stability']['detail']}",
        f"  质量门槛：{row['quality']['threshold_state']} | {row['quality']['policy']}",
        f"  红线：{row['redlines'][0]}",
        f"  人审：{row['human_review']['gap']}",
    ]
    if row["quality"].get("known_regressions"):
        lines.append("  已知质量回退：strict compare 已登记，需按该行命令复核。")
    if row["gaps"]:
        lines.append(f"  缺口：{row['gaps'][0]}")
    return lines


def _format_denominators(value: dict[str, Any]) -> str:
    if not value["items"]:
        return f"未建立：{value['reason']}"
    summaries = []
    for item in value["items"]:
        values = "/".join(
            "?" if item[key] is None else str(item[key])
            for key in ("unique_cases", "trials", "eligible")
        )
        note = f"（{item['null_reason']}）" if item.get("null_reason") else ""
        summaries.append(f"{item['dataset']} U/T/E={values} {item['unit']}{note}")
    return "; ".join(summaries)
