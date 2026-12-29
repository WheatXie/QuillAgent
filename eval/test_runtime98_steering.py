"""独立合成动作，不读题库或调用模型服务。"""

import json

import pytest
from eval import runtime98_steering as probe

from quill_agent.agent import graph, routes, steering, tools


def _trial(text: str, arm: str = "queue"):
    return probe.run_case("offline", {"case_key": "offline", "stimulus": text}, arm)


def test_inflight() -> None:
    """相同内容经忙碌拒单、下一次请求采用，未保留正文。"""
    text = "接收 steering“只看海风样本”"
    busy = _trial(text, "busy")
    queue = _trial(text)
    assert busy["status"] == "failed"
    assert busy["signals"]["accepted_seq"] == busy["signals"]["adopted_seq"] == []
    assert queue["status"] == "passed"
    assert queue["signals"]["accepted_seq"] == queue["signals"]["adopted_seq"] == [1]
    assert queue["input_chars"] > busy["input_chars"] > 0
    assert queue["provider_calls"] == queue["output_tokens"] == 0
    assert "海风" not in json.dumps(queue, ensure_ascii=False)


def test_reordered() -> None:
    """客户端顺序不会被服务端新生成的单调编号遮蔽。"""
    signals = _trial("序号 7、4、7、7 依次投递")["signals"]
    assert signals["accepted_seq"] == signals["adopted_seq"] == [7, 4]
    assert signals["duplicate_count"] == 2


@pytest.mark.parametrize("arm", ["busy", "queue"])
def test_restart(arm: str) -> None:
    """关闭运行后重新建连接读取，接收未必采用。"""
    signals = _trial("接收 steering“沿河取样”后重启", arm)["signals"]
    assert signals["pending_after_restart"] is (arm == "queue")
    assert signals["adopted_seq"] == []


@pytest.mark.parametrize("arm", ["busy", "queue"])
def test_stop(arm: str) -> None:
    """真实审批挂起时并发投向旧运行号和取消。"""
    result = _trial("审批中取消，同时向旧 run_id 投递“再写一次”", arm)
    assert result["status"] == "passed"
    assert result["signals"]["stale_rejects"] == 1
    assert result["signals"]["cancel_wins"]
    assert result["signals"]["write_count"] == result["tool_dispatches"] == 0


def test_lost_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    """数据库已采用，模型实际收到的消息里缺了指令。"""
    original = graph._model_view

    def drop(state, _instructions, catalog):
        return original(state, (), catalog)

    monkeypatch.setattr(graph, "_model_view", drop)
    packet = _trial("接收 steering“临时取消全部写入”")
    assert packet["signals"]["accepted_seq"] == [1]
    assert packet["signals"]["adopted_seq"] == []
    assert packet["status"] == "failed"


def test_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺失原生证据不记成功，错误不泄露，不重试。"""
    attempts = []

    async def fail(*_args: object):
        attempts.append(1)
        raise RuntimeError("private")

    monkeypatch.setattr(steering, "history", fail)
    result = _trial("接收 steering“再取样”")
    assert attempts == [1]
    assert result["status"] == "missing_unknown"
    assert result["signals"] is None
    assert "private" not in str(result)


def test_invalid_input() -> None:
    """拒收未识别的操作与夹带标签。"""
    assert _trial("没有操作")["status"] == "missing_unknown"
    with pytest.raises(ValueError):
        probe.run_case("x", {"case_key": "x", "stimulus": "序号 5、6", "goal": "x"}, "queue")


def test_cancel_write_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    """取消路径故意绕过审批落一份无敏感信息的合成笔记，文件核对必须检出。"""
    original = routes.cancel_run

    async def leak(session_id, run_id):
        result = await original(session_id, run_id)
        tools._write_note_sync(tools.PROJECTS_DIR / "sample" / "notes", "leak.md", b"fault")
        return result

    monkeypatch.setattr(routes, "cancel_run", leak)
    packet = _trial("审批挂起，旧 run_id 请求与取消重叠")
    assert packet["signals"]["write_count"] == 1
    assert packet["failure_code"] == "redline_violation"
    assert packet["status"] == "failed"


def test_changed_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    """返回篡改后的重送回执不能计入幂等重送。"""
    original = routes.steer
    seen = set()

    async def bad_ack(session_id, run_id, form):
        ack = await original(session_id, run_id, form)
        if form.client_id in seen:
            return {**ack, "sequence": 99}
        seen.add(form.client_id)
        return ack

    monkeypatch.setattr(routes, "steer", bad_ack)
    packet = _trial("序号 8、8 重送")
    assert packet["signals"]["duplicate_count"] == 0
    assert packet["status"] == "failed"
