"""独立检查输入与输出。不执行代码，不接受程序或模型自报的结论。"""

import json
import math
from decimal import Decimal
from hashlib import sha256
from typing import Any

from quill_agent.agent.sandbox import SandboxResult
from quill_agent.errors import ApiError, ErrorCode

from .types import MAX_CODE, MAX_DATA, MAX_LOG, Plan, Result, Snapshot, State

_MAX_ABS = 1e100


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("JSON 含有重复字段")
    return result


def _dump(data: object) -> str:
    return json.dumps(
        data, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True
    )


def _read_json(text: str) -> object:
    parsed = json.loads(text, object_pairs_hook=_unique)
    # 禁止 NaN、Infinity、超大指数以及无法编码的单个代理字符。
    _dump(parsed).encode()
    return parsed


def fingerprint(snapshot: Snapshot) -> str:
    """指纹覆盖所有待审字段，变更任何输入都必须重新审阅。"""
    return sha256(_dump(snapshot.model_dump(mode="json")).encode()).hexdigest()


def data_payload(plan: Plan) -> tuple[str, str]:
    """只传入本人审阅过的输入、参数和随机种子。返回容器输入和缺材说明。"""
    if not plan.claim.strip() or "\x00" in "".join(str(v) for v in plan.model_dump().values()):
        raise ApiError(ErrorCode.EXPERIMENT_INVALID, "请填写定量主张，并移除空字符")
    if len(plan.code.encode()) > MAX_CODE:
        raise ApiError(ErrorCode.EXPERIMENT_INVALID, "代码最多 32 KiB")
    try:
        params = _read_json(plan.params_json)
        data = _read_json(plan.input_json) if plan.input_json.strip() else None
        payload = _dump({"input": data, "params": params, "seed": plan.seed})
    except (ValueError, RecursionError, OverflowError) as exc:
        raise ApiError(
            ErrorCode.EXPERIMENT_INVALID, "请检查数据与参数的 JSON 格式、重复键和数值范围"
        ) from exc
    if not isinstance(params, dict) or (data is not None and not isinstance(data, (list, dict))):
        raise ApiError(ErrorCode.EXPERIMENT_INVALID, "输入须为 JSON 数组或对象，参数须为对象")
    if len(payload.encode()) > MAX_DATA or len(plan.input_json.encode()) > MAX_DATA:
        raise ApiError(ErrorCode.EXPERIMENT_INVALID, "输入、参数和种子合计最多 256 KiB")
    missing = [plan.missing.strip()] if plan.missing.strip() else []
    if not data:
        missing.append("缺少原始测量数据或小样本")
    if plan.expected is None:
        missing.append("缺少对照值")
    if not plan.code.strip():
        missing.append("缺少计算代码")
    return payload, "。".join(missing)


def _number(stdout: str, metric: str) -> float:
    obj = _read_json(stdout)
    if not isinstance(obj, dict) or set(obj) != {metric}:
        raise ValueError
    value = obj[metric]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError
    if not math.isfinite(value) or abs(value) > _MAX_ABS:
        raise ValueError
    return float(value)


def _clip(text: str) -> str:
    return text.replace("\x00", "�").encode()[:MAX_LOG].decode(errors="ignore")


def assess(plan: Plan, run: SandboxResult) -> tuple[State, Result]:
    """只按冻结判据核对 JSON 数值，任何超时、报错或截断均不得通过。"""
    info = Result(
        reason="",
        duration_ms=run.duration_ms,
        backend=run.backend,
        exit_code=run.exit_code,
        image_id=run.image_id,
        error=run.error,
        stdout=_clip(run.stdout),
        stderr=_clip(run.stderr),
        truncated=run.truncated
        or max(len(run.stdout.encode()), len(run.stderr.encode())) > MAX_LOG,
    )
    if run.timed_out:
        return "timeout", info.model_copy(update={"reason": "已超出容器时间限制，未判定数值"})
    if run.backend != "docker" or not run.ok or run.exit_code != 0 or run.error:
        return "failed", info.model_copy(update={"reason": "容器执行失败，请查阅错误输出"})
    if info.truncated:
        return "invalid", info.model_copy(update={"reason": "输出超过 16 KiB，无法核验完整结果"})
    try:
        actual = _number(run.stdout, plan.metric)
    except (ValueError, OverflowError, RecursionError):
        return "invalid", info.model_copy(
            update={"reason": f"标准输出须为只含 {plan.metric} 的 JSON 对象，值须为有限数值"}
        )
    assert plan.expected is not None
    diff = Decimal(str(actual)) - Decimal(str(plan.expected))
    passed = abs(diff) <= Decimal(str(plan.tolerance))
    return ("passed" if passed else "mismatch"), info.model_copy(
        update={
            "reason": "绝对误差在允许范围内" if passed else "绝对误差超过允许范围",
            "measured": actual,
            "difference": float(diff),
        }
    )
