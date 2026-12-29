"""离线校准命令的送审隔离、验标和一致性回归。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "eval/blind_review.py"


def _run(*args: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, SCRIPT, *args], text=True, capture_output=True, check=False
    )


@pytest.fixture
def batch(tmp_path: Path) -> Path:
    """每次在独立目录生成真实待填包。"""
    path = tmp_path / "review"
    result = _run("pack", path)
    assert result.returncode == 0, result.stderr
    return path


def test_blind_packets(batch: Path) -> None:
    """正反序独立绑定，送审只保留材料与空白量表。"""
    a, b = (json.loads((batch / f"{role}.json").read_bytes()) for role in ("human_a", "human_b"))
    assert set(a) == {"token", "rubric", "items"}
    assert a["token"] != b["token"]
    assert a["items"] == b["items"][::-1]
    for row in a["items"]:
        assert set(row) == {"question", "sources", "claims", "marks"}
        assert set(row["marks"].values()) == {None}
    assert any(row["claims"] == ["每批 32 条 [2]。"] for row in a["items"])
    assert "数字正确，出处讲的是轮数" not in str(a)


def _report(batch: Path, *args: Path | str) -> dict:
    result = _run("analyze", batch, *args)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_mechanical_checks_do_not_grant_semantic_pass(batch: Path) -> None:
    """正确换算、缺条件和错引分开报告，预标或未知不算人审。"""
    report = _report(batch)
    assert report["needs_human_review"] == 16
    assert report["human_human"] is None
    assert report["human_model"] is None
    rows = report["cases"]
    assert rows["B"]["objective"]["value_unit"]["pass"]
    assert not rows["D"]["objective"]["value_unit"]["pass"]
    assert not rows["K"]["objective"]["citation_exists"]["pass"]
    assert rows["F"]["objective"]["citation_exists"]["pass"]
    assert rows["F"]["reference"]["supported"] == "fail"
    assert rows["I"]["reference"]["complete"] == "pass"
    assert rows["I"]["needs_human_review"]
    assert rows["O"]["reference"]["supported"] == "unknown"
    assert rows["P"]["objective"]["value_unit"]["pass"]
    assert not rows["P"]["objective"]["condition"]["pass"]
    assert rows["G"]["objective"]["refusal"]["pass"]
    assert not rows["H"]["objective"]["refusal"]["pass"]
    assert "每批 32 条" not in str(report)


def _fill(batch: Path, role: str, changes: dict[str, dict[str, str]] | None = None) -> Path:
    packet = json.loads((batch / f"{role}.json").read_bytes())
    for item in packet["items"]:
        item["marks"] = dict.fromkeys(item["marks"], "pass")
        item["marks"].update((changes or {}).get(item["question"], {}))
    path = batch / f"{role}.filled"
    path.write_text(json.dumps(packet))
    return path


def test_import_model_only(batch: Path) -> None:
    """真实包回填，未知保留，未双评仍缺人工。"""
    model = _fill(batch, "model", {"测试组的误差？": {"complete": "unknown"}})
    report = _report(batch, "--model", model)
    assert report["needs_human_review"] == 16
    assert report["cases"]["O"]["reviews"]["model"]["complete"] == "unknown"
    assert report["human_model"] is None
    assert report["reviews"]["model"]["complete"]["unknown"] == 1
    assert report["reviews"]["model"]["complete"]["eligible"] == 15


def test_dispute_and_order(batch: Path) -> None:
    """裁定只覆盖争议，保留初判；未知不纳入二元一致率。"""
    changes = {
        "空间分辨率是多少？": {"citation.1.2": "wrong_source"},
        "测试组的误差？": {"complete": "unknown"},
    }
    a, b = _fill(batch, "human_a", changes), _fill(batch, "human_b")
    model, reverse = _fill(batch, "model"), _fill(batch, "reverse", changes)
    args = ["--human-a", a, "--human-b", b, "--model", model, "--reverse", reverse]
    report = _report(batch, *args)
    assert report["needs_human_review"] == 2
    assert report["human_human"]["citation"]["differences"] == ["N.citation.1.2"]
    assert report["human_human"]["complete"]["eligible"] == 15
    assert report["human_human"]["complete"]["kappa"] is None
    assert report["same_model_order"]["citation"]["kappa"] == 0
    assert report["human_model"]["model"]["citation"]["excluded"] == 1
    decision = _fill(batch, "arbiter", changes | {"完成时间是多少秒？": {"complete": "omission"}})
    resolved = _report(batch, *args, "--arbiter", decision)
    assert resolved["human_human"] == report["human_human"]
    assert resolved["cases"]["N"]["human"]["citation.1.2"] == "fail"
    assert resolved["cases"]["B"]["human"]["complete"] == "pass"
    assert resolved["needs_human_review"] == 1
    assert resolved["human_model"]["model"]["citation"]["false_accept"] == ["N.citation.1.2"]
    assert resolved["human_model"]["reverse"]["citation"]["kappa"] == 1


def test_frozen_order_is_not_human_agreement() -> None:
    """边际退化时高原始一致不代表超出偶然一致。"""
    result = _run("history")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["human_human"] is report["human_model"] is None
    assert report["needs_human_review"] == 16
    citations = report["same_model_order"]["citations"]
    assert citations["agreement"] == 41 / 43
    assert citations["kappa"] == 0
    assert citations["constant_margin"]
    assert citations["differences"] == ["X001a.E3", "X049b.E2"]
    assert report["same_model_order"]["support"]["differences"] == ["X037a.2"]


def test_isolate_votes(batch: Path) -> None:
    """批次、角色、题序、维度逐项绑定，拒绝多余明文与重复标签且不回显。"""
    path = _fill(batch, "human_a")
    assert _run("analyze", batch, "--model", path).returncode
    assert _run("analyze", batch, "--human-a", path, "--human-a", path).returncode
    assert _run("analyze", batch, "--arbiter", _fill(batch, "arbiter")).returncode
    second = batch.parent / "other"
    assert _run("pack", second).returncode == 0
    assert _run("analyze", second, "--human-a", path).returncode
    raw = path.read_text()
    packet = json.loads(raw)
    for invalid in [
        raw.replace('"complete": "pass"', '"complete": "unknown","complete": "pass"', 1),
        raw.replace('"complete": "pass"', '"complete": null', 1),
        raw.replace('"complete": "pass"', '"complete": true', 1),
        raw.replace('"complete": "pass"', '"complete": "private-canary"', 1),
        raw.replace('"marks":', '"gold": "private-canary", "marks":', 1),
        json.dumps(packet | {"items": packet["items"][::-1]}),
        json.dumps(packet | {"items": packet["items"][:-1]}),
        json.dumps(packet | {"items": [packet["items"][0]] * 16}),
    ]:
        path.write_text(invalid)
        result = _run("analyze", batch, "--human-a", path)
        assert result.returncode and not result.stdout
        assert "private-canary" not in result.stderr
    (batch / "private.key").write_bytes(b"")
    assert _run("analyze", batch).returncode


def test_reference_scope_and_aggregate(batch: Path) -> None:
    """整答预标只校对整答维度，单条引文无金标。"""
    model = _fill(
        batch,
        "model",
        {
            "哪种方法最快？": {"support.2": "unsupported"},
            "空间分辨率是多少？": {"citation.1.2": "wrong_source"},
        },
    )
    result = _report(batch, "--model", model)
    assert result["objective"]["citation_exists"] == {
        "total": 14,
        "eligible": 14,
        "passed": 13,
        "failed": 1,
        "unknown": 0,
    }
    assert result["objective"]["value_unit"]["passed"] == 7
    assert result["objective"]["refusal"]["failed"] == 1
    assert result["reviews"]["model"]["support"]["total"] == 16
    assert result["reviews"]["model"]["citation"]["total"] == 17
    synthetic = result["synthetic_reference"]["model"]
    assert set(synthetic) == {"complete", "supported"}
    assert synthetic["supported"]["excluded"] == 1
    assert synthetic["supported"]["false_accept"] == [
        "D.supported",
        "E.supported",
        "F.supported",
        "H.supported",
        "K.supported",
        "M.supported",
        "P.supported",
    ]
    assert result["human_model"] is None


def test_unknown_judgments_are_not_missing_reviews(batch: Path) -> None:
    """已评但双方均无法判断时，不补零、不用单一仲裁覆盖共同未知。"""
    changes = {
        "基准模型的召回率是多少？": {"refusal": "unknown"},
        "延迟上限是多少？": {"refusal": "unknown"},
    }
    left, right = _fill(batch, "human_a", changes), _fill(batch, "human_b", changes)
    assert _report(batch, "--human-a", left)["needs_human_review"] == 16
    result = _report(
        batch, "--human-a", left, "--human-b", right, "--arbiter", _fill(batch, "arbiter")
    )
    assert result["needs_human_review"] == 2
    axis = result["human_human"]["refusal"]
    assert axis["total"] == axis["excluded"] == 2
    assert axis["eligible"] == 0
    assert axis["agreement"] is axis["kappa"] is None
    assert result["cases"]["G"]["human"]["refusal"] == "unknown"
    assert result["cases"]["G"]["disputes"] == []
