"""冻结预演对象与顺序。审批仅筛选预演结果，不重新选句、排版或生成笔迹。"""

import json
from hashlib import sha256
from typing import Any

from quill_agent.errors import ApiError, ErrorCode

from . import store
from .operations import Confirm, Review
from .types import Annotation, Content, Draft, Notes, Paragraph


def _groups(targets: list[list[str]]) -> list[int]:
    # 空 ID 列表只代表整份版式。插入同时占有原锚点和新增段，依赖按传递闭包联选。
    groups = list(range(len(targets)))
    for i, ids in enumerate(targets):
        connected = {i}
        for j in range(i):
            if (not ids and not targets[j]) or not set(ids).isdisjoint(targets[j]):
                connected.add(groups[j])
        groups = [min(connected) if g in connected else g for g in groups]
    return groups


def validate_selection(groups: list[int], selected: list[int]) -> None:
    """同一对象只能取原版或整组最终版。"""
    chosen = set(selected)
    if (
        not chosen
        or not chosen.issubset(range(len(groups)))
        or any((i in chosen) != (group in chosen) for i, group in enumerate(groups))
    ):
        raise ApiError(ErrorCode.REVIEW_SELECTION)


def identity(base: Content, candidate: Content, targets: list[list[str]], lease: str) -> str:
    """将审批号绑定到本次租约的完整预演，规范化字段顺序以兼容 JSONB。"""
    digest = sha256(lease.encode())
    digest.update(base.model_dump_json().encode())
    digest.update(candidate.model_dump_json().encode())
    digest.update(json.dumps(targets, separators=(",", ":")).encode())
    return digest.hexdigest()[:32]


def freeze(base: Content, review: Review, lease: str) -> dict[str, Any]:
    """只额外保存受影响的对象编号，不重复保存每步原文。"""
    if not review.content or not review.steps:
        raise ApiError(ErrorCode.LAYER_INVALID)
    targets = [step.ids for step in review.steps]
    for step, group in zip(review.steps, _groups(targets), strict=True):
        step.group = group
    review.proposal_id = identity(base, review.content, targets, lease)
    return {
        "id": review.proposal_id,
        "content": review.content.model_dump(mode="json"),
        "targets": targets,
    }


def _rows[T: (Annotation, Paragraph)](
    base: list[T], proposed: list[T], selected: set[str]
) -> list[T]:
    # 编辑只支持原位修改和新增。按预演顺序保留选中对象，其余取原件或略过新增。
    old = {item.id: item for item in base}
    return [
        item if item.id in selected else old[item.id]
        for item in proposed
        if item.id in selected or item.id in old
    ]


def verify(
    payload: dict[str, Any], proposal: dict[str, Any], lease: str, proposal_id: str
) -> tuple[Content, Content, list[list[str]]]:
    """重连、审批及最终确认使用同一份完整性检查。旧版未绑定的候选须重新预演。"""
    targets = proposal.get("targets")
    if proposal.get("id") != proposal_id or not targets or not proposal.get("content"):
        raise ApiError(ErrorCode.PROPOSAL_EXPIRED)
    base = store.checked(payload)
    candidate = store.checked(proposal["content"])
    if identity(base, candidate, targets, lease) != proposal_id:
        raise ApiError(ErrorCode.PROPOSAL_EXPIRED)
    return base, candidate, targets


def select(payload: dict[str, Any], proposal: dict[str, Any], body: Confirm) -> Content:
    """只从通过校验的完整预演筛选，未选对象沿用原件。"""
    base, candidate, targets = verify(payload, proposal, body.lease, body.proposal_id)
    if body.accepted_steps is None:
        return candidate
    validate_selection(_groups(targets), body.accepted_steps)
    selected = {key for i in body.accepted_steps for key in targets[i]}
    if isinstance(base, Notes) and isinstance(candidate, Notes):
        result: Content = Notes(items=_rows(base.items, candidate.items, selected))
    elif isinstance(base, Draft) and isinstance(candidate, Draft):
        result = Draft(
            blocks=_rows(base.blocks, candidate.blocks, selected),
            layout=candidate.layout
            if any(not targets[i] for i in body.accepted_steps)
            else base.layout,
        )
    else:
        raise ApiError(ErrorCode.PROPOSAL_EXPIRED)
    if result == base:
        raise ApiError(ErrorCode.REVIEW_SELECTION)
    return result
