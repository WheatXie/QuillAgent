"""研究笔记逐行核对。定位原文可证明直接冲突，无法判定的语义留给审批人。"""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from quill_agent.agent.numeric_evidence import Measurement, citation_groups, direct_measurements


@dataclass(frozen=True)
class NoteReview:
    """阻断原因与需要用户核对的行号，均不携带原文。"""

    error: str | None = None
    unverified_lines: tuple[int, ...] = ()


def review(
    content: str,
    evidence: Mapping[str, tuple[str, ...]],
    filenames: Mapping[str, str],
) -> NoteReview:
    """只使用本轮定位器，保留联合引文的全部依据。"""
    groups = [
        (number, claim, cited)
        for number, line in enumerate(content.splitlines(), 1)
        for claim, cited in citation_groups(line)
    ]
    if not groups:
        return NoteReview()
    missing = {n for n, _, cited in groups if any(not evidence.get(eid) for eid in cited)}
    if missing:
        return NoteReview("invalid_citation", tuple(sorted(missing)))
    originals = {
        eid: {
            line.strip().rstrip("。.")
            for quote in quotes
            for line in quote.splitlines()
            if line.strip()
        }
        for eid, quotes in evidence.items()
    }
    values = {
        eid: {pair for quote in quotes for pair in direct_measurements(quote)}
        for eid, quotes in evidence.items()
    }
    unverified: set[int] = set()
    for number, claim, cited in groups:
        label = re.split("[:：]", claim, maxsplit=1)[0].strip()
        if label in filenames.values() and not any(filenames[eid] == label for eid in cited):
            return NoteReview("citation_conflict")
        if len(cited) == 1 and claim in originals[cited[0]]:
            continue
        unverified.add(number)
        supported = {pair for eid in cited for pair in values[eid]}
        measurements = set(direct_measurements(claim))
        copied = not any(claim in originals[eid] for eid in cited) and any(
            claim in quotes for quotes in originals.values()
        )
        if _conflict(measurements, cited, values, supported) or (
            copied and not _joint_support(claim, supported, [originals[eid] for eid in cited])
        ):
            return NoteReview("citation_conflict")
    return NoteReview(unverified_lines=tuple(sorted(unverified)))


def _joint_support(claim: str, supported: set[Measurement], quotes: list[set[str]]) -> bool:
    """其他原文也含此行时，逐段排除正常换算和多篇共同支持。"""
    for part in re.split(r"[，；;。]|,(?!\d)", claim):
        if not part.strip() or any(part.strip() in texts for texts in quotes):
            continue
        # 上下文标题是主张的一部分，不能仅凭相同量值抹掉主语。
        if re.search(r"[:：]\s*[^\d\s]", part) or supported.isdisjoint(direct_measurements(part)):
            return False
    return True


def _conflict(
    measurements: set[Measurement],
    cited: tuple[str, ...],
    values: Mapping[str, set[Measurement]],
    supported: set[Measurement],
) -> bool:
    """未命中只能提示。相同指标明确不同，或仅在其他来源有对应指标和量值才阻断。"""
    if len(measurements) == 1 and len(cited) > 1:
        ((label, key),) = measurements
        for eid in cited:
            observed = {value for name, value in values[eid] if name == label}
            if len(observed) == 1 and key not in observed:
                return True
    labels = {label for label, _ in supported}
    return any(
        label in labels or any((label, key) in pairs for pairs in values.values())
        for label, key in measurements - supported
    )
