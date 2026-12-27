"""纯合成的摘录量值核对，独立于检索器、模型和数据库。"""

import pytest

from quill_agent.agent.numeric_evidence import Verdict, audit, check, summarize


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
        ("12,800 samples", "12800 examples", "match"),
        ("128 个样本", "1,128 samples", "review"),
        ("−15.3 ℃", "-15.30 degrees Celsius", "match"),
        ("15 摄氏度", "15 °F", "review"),
        ("[平均 8 ms](https://example.org/9ms.csv)", "8 ms", "match"),
        ("[见报告](figures/512MB.png)", "20 ms", "skip"),
        ("4 ms", "The file 4ms.csv reports 6 ms.", "review"),
        ("2.5 ms", "See https://example.org/?delay=2.5ms for results", "review"),
        ("据此推算耗时 50 ms", "20 ms", "skip"),
        ("We calculated a mean of 50 ms", "20 ms", "skip"),
        ("文中报告平均为 50 ms", "20 ms", "review"),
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


def test_derived_scope() -> None:
    """保留自算前的两个观察量，忽略显式推算出的均值。"""
    data = {"E1": ["10 ms", "14 ms"]}
    text = "耗时 10 ms 和 14 ms，自行计算平均为 12 ms [E1]。"
    assert summarize(text, data) == {"checked": 2, "missing": 0, "sources": []}
    assert summarize("10 ms [E1]", {"E1": ["10", "ms"]}) == {
        "checked": 1,
        "missing": 1,
        "sources": [1],
    }


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("我算出两次观测的和为 30 ms", "skip"),
        ("手动推算的时延约为 45 ms", "skip"),
        ("Dividing the total by the count yields 7 ms", "skip"),
        ("Dividing 40 ms by two gives 20 ms", "match"),
        ("Subtracting 5 ms from 40 ms gives 35 ms", "review"),
        ("计算机记录的时延为 30 ms", "review"),
        ("手动计算均值 35 ms；论文记录的总时长 30 ms", "review"),
    ],
)
def test_operands_and_estimates(answer: str, expected: Verdict) -> None:
    """明确推导的结果不核对，原始观测与同句的独立报告仍检查。"""
    assert check(f"{answer} [E1]", {"E1": "40 ms"}) == expected


@pytest.mark.parametrize(
    ("answer", "excerpt", "expected"),
    [
        ("纳入两百零六名被试", "The study enrolled 206 subjects.", "match"),
        ("九十八位参与者", "实际参与者共 98 名。", "match"),
        ("三千四名受访者", "3004 participants", "skip"),
        ("第 9 名参与者", "30 participants", "skip"),
        ("2.7 万条带标签的样本", "27000 examples", "match"),
        ("2.7 万条带标签的样本", "27000 images", "review"),
        ("十五万张照片", "150,000 images", "match"),
        ("32×32 images", "network input", "skip"),
        ("共 32 张图像", "32 x 32 images", "review"),
        ("每秒处理 18 次请求", "1,080 requests per minute", "match"),
        ("3 RPS", "10,800 requests per hour", "match"),
        ("请求总量为 18 次请求", "18 requests/s", "review"),
        ("25 frames per second", "25 requests per second", "review"),
        ("30 requests per week", "30 requests", "skip"),
        ("负载 75 mN，电压 4 V", "Force 0.075 N at 4000 mV", "match"),
        ("负载 75 mN，电压 4 V", "Force 75 mN at 4000 mW", "review"),
        ("转矩为 75 N·m", "An unrelated load was 75 N.", "skip"),
        ("动量 2 kg·m/s", "The cart weighs 2 kg.", "skip"),
    ],
)
def test_counts_and_rates(answer: str, excerpt: str, expected: Verdict) -> None:
    """明确计数词、速率和物理量使用不同单位，序号及模糊数量跳过。"""
    assert check(f"{answer} [E1]", {"E1": excerpt}) == expected


def test_summary_budget() -> None:
    """截断、空摘录、来源不全或超预算都不生成未命中的假象。"""
    text = "1 s [E1]"
    for excerpts in ([], [""], ["省略…"], ["1"] * 65, ["x" * 33000]):
        assert summarize(text, {"E1": excerpts}) is None
    assert summarize(text + "[E2]", {"E1": ["2 s"]}) is None
    assert summarize("1 s " * 65 + "[E1]", {"E1": ["2 s"]}) is None
    assert summarize(text + "x" * 8192, {"E1": ["2 s"]}) is None
    refs = {f"E{i}": ["2 s"] for i in range(1, 6)}
    assert summarize("1 s " + "".join(f"[{k}]" for k in refs), refs) == {
        "checked": 1,
        "missing": 1,
        "sources": [],
    }
