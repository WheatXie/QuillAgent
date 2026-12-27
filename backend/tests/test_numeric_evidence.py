"""纯合成的摘录量值核对，独立于检索器、模型和数据库。"""

import pytest

from quill_agent.agent.numeric_evidence import Verdict, audit, check


def test_scope_and_attribution() -> None:
    """同一量值可见于其它来源，复核结果只由本句明示编号决定。"""
    text = "A 耗时 5 ms [E1]，B 耗时 8 ms [E2]。另有 80% [E1][E3]。"
    evidence = {"E1": "5 ms, 8 ms", "E2": "8 s", "E3": "80%"}
    first, second, third = audit(text, evidence)
    assert first.matched == first.retrieved == ("E1",)
    assert second.retrieved == ("E1",) and second.cited == ("E2",) and not second.matched
    assert third.sentence == 2 and third.cited == ("E1", "E3") and third.matched == ("E3",)
    assert check(text, evidence) == "review"


def test_excerpts_do_not_merge() -> None:
    """两段独立摘录不得拼出原本不存在的数值。"""
    assert check("120 ms [E1,E2]。", {"E1": "耗时 120", "E2": "ms"}) == "review"
    assert check("120 ms [E10]。", {"E1": "120 ms"}) == "review"
    assert check("120 ms。", {"E1": "120 ms"}) == "skip"


def test_citation_after_sentence() -> None:
    """句号后独立编号可回指，不能抢走下句自己的前置编号。"""
    assert check("耗时 5 ms。 [E1]", {"E1": "0.005 s"}) == "match"
    assert check("耗时 5 ms。[E1] 另有 60%。[E2]", {"E1": "5 ms", "E2": "60%"}) == "match"
    (only,) = audit("耗时 5 ms。 [E1] 另有 60%。", {"E1": "60%"})
    assert only.sentence == 2 and only.value == "60%" and only.matched == ("E1",)


@pytest.mark.parametrize(
    ("answer", "excerpt", "expected"),
    [
        ("1.2 ms", "0.0012 s", "match"),
        ("12 ms", "112 ms", "review"),
        ("12 ms", "12 ms/token", "review"),
        ("1.000000000000000001 s", "1 s", "review"),
        ("3 个百分点", "3%", "review"),
        ("− 0.5%", "0.5%", "review"),
        ("2,048 B", "2 KiB", "match"),
        ("1 MB / s", "8 Mbps", "match"),
        ("1 GB", "1 GiB", "review"),
        ("2.5 ± 0.3 ms", "2.0 ± 0.3 ms", "review"),
        ("10–12 ms", "12 ms", "review"),
        ("图 3 和 100 ms", "100 ms", "match"),
        ("p = 0.04 and 7 ms", "7 ms", "match"),
        ("2025 年的模型 v1.1-7B 加速 3 倍", "2x", "skip"),
        ("Qwen2.5-32B, Fig. 3, p < 0.05", "10 ms", "skip"),
    ],
)
def test_quantity(answer: str, excerpt: str, expected: Verdict) -> None:
    """单位、符号和范围须完全等值，未明确量纲则不检查。"""
    assert check(f"{answer} [E1]", {"E1": excerpt}) == expected
