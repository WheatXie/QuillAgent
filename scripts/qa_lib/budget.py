"""预算预估、历史/回放/实际三口径分离与启动前硬门禁。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from qa_lib.catalog import OfflineEvalSpec, PaidPreviewSpec

BILLING_NOTE = "本地记录或回放估算的 token 数不等于实际费用；计费需以模型厂商账单与实时单价为准。"


@dataclass(frozen=True)
class BudgetGateResult:
    """启动子进程前的预算检查判定。"""

    allowed: bool
    exit_code: int
    reasons: tuple[str, ...]
    paid_items: tuple[str, ...]
    new_tokens_min: int
    new_tokens_max: int | None
    unknown_factors: tuple[str, ...]
    historical_model_tokens: int
    replay_approx_tokens: int
    max_tokens_limit: int | None
    allow_paid: bool
    billing_note: str = BILLING_NOTE

    def to_dict(self) -> dict[str, Any]:
        """转为稳定 JSON 结构，清晰区分历史、回放估算与新增预算上限。"""
        return {
            "allowed": self.allowed,
            "exit_code": self.exit_code,
            "reasons": list(self.reasons),
            "paid_items": list(self.paid_items),
            "new_model_tokens": {
                "estimated_min": self.new_tokens_min,
                "estimated_max": self.new_tokens_max,
                "actual": 0 if not self.paid_items else None,
                "max_tokens_limit": self.max_tokens_limit,
                "allow_paid": self.allow_paid,
                "has_unknown_upper_bound": self.new_tokens_max is None,
            },
            "historical_usage_tokens": self.historical_model_tokens,
            "replay_approx_tokens": self.replay_approx_tokens,
            "unknown_factors": list(self.unknown_factors),
            "billing_note": self.billing_note,
        }


def _check_paid_item(
    item: PaidPreviewSpec,
    *,
    allow_paid: bool,
    max_tokens: int | None,
) -> list[str]:
    """检查单个付费项目的准入条件，返回全部拒绝原因。"""
    reasons: list[str] = []
    if not allow_paid:
        reasons.append(f"{item.id} 为付费项目，未显式传入 --allow-paid，禁止启动子进程")
    if item.estimated_tokens_max is None:
        reasons.append(f"{item.id} 缺少可靠 token 上限（存在未知消耗项，不可标零），拒绝启动")
    if max_tokens is None:
        reasons.append(f"{item.id} 未指定 --max-tokens 预算上限，拒绝启动")
    elif item.estimated_tokens_max is not None and max_tokens < item.estimated_tokens_max:
        reasons.append(
            f"{item.id} 预估上限 {item.estimated_tokens_max} tokens 超出 --max-tokens={max_tokens}"
        )
    if not item.hard_cap_enforced or not item.executable:
        reasons.append(
            f"{item.id} 当前脚本无硬性 token 熔断，仅提供预算预览而不开放执行（禁止隐式回退线上）"
        )
    return reasons


def evaluate_budget(
    offline_evals: list[OfflineEvalSpec],
    paid_previews: list[PaidPreviewSpec],
    *,
    allow_paid: bool = False,
    max_tokens: int | None = None,
) -> BudgetGateResult:
    """在启动任何子进程前评估本次计划的预算、未知项与拒绝原因。"""
    reasons: list[str] = []
    if max_tokens is not None and max_tokens < 0:
        reasons.append(f"--max-tokens 不能为负数：{max_tokens}")

    replay_approx = sum(e.replay_approx_tokens or 0 for e in offline_evals)
    historical_total = sum(p.historical_model_tokens or 0 for p in paid_previews)
    unknowns: list[str] = []
    est_min = 0
    est_max: int | None = 0

    for item in paid_previews:
        reasons.extend(_check_paid_item(item, allow_paid=allow_paid, max_tokens=max_tokens))
        unknowns.extend(f"[{item.id}] {factor}" for factor in item.unknown_factors)
        if item.estimated_tokens_min is not None:
            est_min += item.estimated_tokens_min
        if item.estimated_tokens_max is None or est_max is None:
            est_max = None
        else:
            est_max += item.estimated_tokens_max

    if (
        paid_previews
        and est_max is not None
        and max_tokens is not None
        and max_tokens < est_max
        and len(paid_previews) > 1
    ):
        reasons.append(f"合并预估上限 {est_max} tokens 超出 --max-tokens={max_tokens}")

    allowed = not reasons
    exit_code = 0 if allowed else (2 if (max_tokens is not None and max_tokens < 0) else 3)
    return BudgetGateResult(
        allowed=allowed,
        exit_code=exit_code,
        reasons=tuple(dict.fromkeys(reasons)),
        paid_items=tuple(p.id for p in paid_previews),
        new_tokens_min=est_min,
        new_tokens_max=est_max,
        unknown_factors=tuple(dict.fromkeys(unknowns)),
        historical_model_tokens=historical_total,
        replay_approx_tokens=replay_approx,
        max_tokens_limit=max_tokens,
        allow_paid=allow_paid,
    )


def preview_paid_item(item: PaidPreviewSpec) -> dict[str, Any]:
    """序列化单个付费项目的预算预览详情。"""
    data = asdict(item)
    data["estimated_tokens_unknown"] = item.estimated_tokens_max is None
    data["billing_note"] = BILLING_NOTE
    return data
