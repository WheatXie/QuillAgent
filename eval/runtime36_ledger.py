"""把一组只读复核结果按臂投影到逐题台账，不重跑适配器。"""

import json
from collections.abc import Sequence
from pathlib import Path

from eval import case_ledger as ledger
from eval import runtime36_runner as runner

type Key = tuple[str, str]
type Attribution = str | tuple[str, list[str]]


def _run(batch: ledger.Record, arm: str, revision: str) -> ledger.Record:
    fp = batch["fingerprints"]
    return {
        "dataset": "runtime36",
        "dataset_sha256": fp["dataset_sha256"],
        "scope": batch["group_key"],
        "comparability_key": runner._json_sha256([fp["protocol_sha256"], fp["adapter_sha256"]]),
        "unit": "case",
        "environment": "offline",
        "source": batch["evidence_layer"],
        "version": revision,
        "variant": arm,
        "run_id": runner._json_sha256([batch["batch_id"], batch["evidence_sha256"], arm]),
    }


def _failure(value: Attribution, digest: str) -> ledger.Record:
    if isinstance(value, str):
        return {"earliest_stage": value, "evidence_sha256": digest}
    if not isinstance(value, tuple) or len(value) != 2 or value[0] != "other":
        raise ValueError("invalid attribution")
    return {"earliest_stage": "other", "unknown_items": value[1], "evidence_sha256": digest}


def _trial(
    observation: ledger.Record,
    reviews: dict[Key, ledger.Record],
    negative: dict[str, bool],
    pending: dict[Key, Attribution],
) -> ledger.Record:
    key = observation["case_key"], observation["arm"]
    row: ledger.Record = {"task_id": key[0], "negative_control": negative[key[0]], "attempt": 1}
    state = observation["attempt_state"]
    if state != "projected":
        return row | {"status": "missing_unknown" if state == "adapter_error" else "not_run"}

    status = reviews[key]["status"]
    row["status"] = status
    projection = observation["projection"]
    if status not in ledger.UNSCORED:
        # 仅有输出 token 和字符数，无法据此复原总 token。
        row["latency_ms"] = projection["usage"]["latency_ms"]
        row["cost_usd"] = projection["usage"]["cost_usd"]
    if status in ledger.FAILURE:
        if key not in pending:
            raise ValueError("missing attribution")
        row["failure"] = _failure(pending.pop(key), projection["evidence_sha256"])
    return row


def _stamp(path: Path) -> tuple[int, ...]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def build_ledgers(
    batch_dir: str | Path,
    adapter_file: str | Path,
    product_files: Sequence[str | Path],
    expected_evidence_layer: runner.EvidenceLayer,
    *,
    revision: str,
    failures: dict[Key, Attribution],
) -> dict[str, ledger.Record]:
    """每个失败填最早阶段；未定位可填 ("other", ["retrieval", "context"])。"""
    # verify_batch 仅返回复算摘要。补读同一文件的执行缺口、指纹和逐条来源。
    path = Path(batch_dir).expanduser() / "batch.json"
    before = _stamp(path)
    result = runner.verify_batch(batch_dir, adapter_file, product_files, expected_evidence_layer)
    raw = path.read_bytes()
    if before != _stamp(path):
        raise ValueError("batch changed during review")
    batch = json.loads(raw, object_pairs_hook=runner._unique_object)
    contract = runner.load_contract()
    group = next(g for g in contract.dataset["groups"] if g["group_key"] == batch["group_key"])
    negative = {c["case_key"]: c.get("negative_control", False) for c in group["cases"]}
    reviews = {(r["case_key"], r["arm"]): r["review"] for r in result["reviewed_observations"]}
    rows: dict[str, list[ledger.Record]] = {}
    if not isinstance(failures, dict):
        raise ValueError("invalid attribution map")
    pending = failures.copy()
    for observation in batch["observations"]:
        row = _trial(observation, reviews, negative, pending)
        rows.setdefault(observation["arm"], []).append(row)
    if pending:
        raise ValueError("unexpected attribution")
    return {
        arm: ledger.build_ledger(_run(batch, arm, revision), trials, len(negative))
        for arm, trials in rows.items()
    }
