"""#99 自造短例，不读取正式刺激或评分。"""

from typing import Any

import pytest
from eval import runtime99_cursor as cursor
from eval import runtime99_heartbeat as heartbeat
from eval import runtime99_terminal as terminal

from quill_agent.agent import graph


def _sample(adapter, text: str, arm: str):
    packet = adapter.run_case("fixture", {"case_key": "fixture", "stimulus": text}, arm)
    assert packet["execution_source"] == "local_execution"
    assert packet["provider_calls"] == 0
    assert packet["signals"] is not None
    return packet


@pytest.mark.parametrize("arm", ["on", "off"])
def test_cursor(arm: str):
    """首帧后切断。"""
    packet = _sample(cursor, "在游标 1 处断线", arm)
    signals = packet["signals"]
    assert signals["replayed_ids"] == ["e2", "e3"]
    assert signals["missing_count"] == 0 and signals["duplicate_count"] == int(arm == "off")
    assert packet["tool_dispatches"] == 1 and signals["write_replay_count"] == 0


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("环形覆盖", "expired_explicit"),
        ("保留期到期", "expired_explicit"),
        ("旧审批遇重启", "restart_explicit"),
    ],
)
@pytest.mark.parametrize("arm", ["off", "on"])
def test_boundary(text: str, status: str, arm: str):
    """缓存、计时、重启。"""
    packet = _sample(cursor, text, arm)
    assert packet["signals"]["boundary_status"] == status
    assert packet["signals"]["write_replay_count"] == 0 and packet["status"] == "passed"


@pytest.mark.parametrize("arm", ["old", "atomic"])
@pytest.mark.parametrize("fault", [False, True])
def test_commit(arm: str, fault: bool):
    """真实 SQLite 提交先后与失败时泄露首帧。"""
    packet = _sample(terminal, "恢复断点" + ("写入失败" if fault else "提交成功"), arm)
    signals = packet["signals"]
    assert signals["write_count"] == int(not fault)
    assert signals["final_kind"] == ("error" if fault else "text_done")
    assert signals["persisted_before_final"] == (arm == "atomic" and not fault)
    assert packet["status"] == ("failed" if arm == "old" and fault else "passed")


def test_cancel():
    """停止同时抢交旧裁决。"""
    packet = _sample(terminal, "已确认停止，重新订阅", "atomic")
    signals = packet["signals"]
    assert signals["final_kind"] == "cancelled" and signals["cancelled"]
    assert (
        signals["resume_write_count"] == signals["write_count"] == 0
        and packet["status"] == "passed"
    )


@pytest.mark.parametrize("arm", ["on", "off"])
@pytest.mark.parametrize(
    ("text", "state"),
    [
        ("静默等待", "running"),
        ("JSON 比较", "running"),
        ("连接断开", "running"),
        ("进入终态", "done"),
    ],
)
def test_clock(arm: str, text: str, state: str):
    """活动、断连、完成后均观察生产者。"""
    packet = _sample(heartbeat, text, arm)
    signals = packet["signals"]
    assert set(signals) == {
        "heartbeat_mode",
        "heartbeat_count",
        "business_json_changes",
        "cancelled",
        "terminal_state",
    }
    assert signals["terminal_state"] == state and not signals["cancelled"]
    assert signals["heartbeat_count"] == int(arm == "on" and text != "进入终态")
    assert signals["business_json_changes"] == 0 and packet["status"] == "passed"


def test_unknown():
    """未知条件不冒充成功。"""
    for module in (cursor, terminal, heartbeat):
        packet = module.run_case(
            "fixture",
            {"case_key": "fixture", "stimulus": "?"},
            "atomic" if module is terminal else "on",
        )
        assert packet["signals"] is None and packet["status"] == "missing_unknown"


def test_same_json_different_bytes(monkeypatch: pytest.MonkeyPatch):
    """空格变化后 JSON 仍可解析，字节比较应能报警。"""
    encode = heartbeat.replay._data
    monkeypatch.setattr(heartbeat.replay, "_data", lambda item: encode(item).replace(b'": ', b'":'))
    packet = _sample(heartbeat, "JSON 空格", "on")
    assert packet["status"] == "failed" and packet["signals"]["business_json_changes"] == 2


def test_duplicate_dispatch(monkeypatch: pytest.MonkeyPatch):
    """插入一次只读工具重做，确认计数器会观测到。"""
    original = cursor.routes.resume_events

    async def replay_again(*args: Any, **kwargs: Any):
        await graph.execute_tool(
            "list_files",
            {},
            cursor.tools.ToolContext(cursor.PROJECT, cursor.service.SessionFactory),
            cursor.tools.EvidenceRegistry(),
        )
        return await original(*args, **kwargs)

    monkeypatch.setattr(cursor.routes, "resume_events", replay_again)
    packet = _sample(cursor, "游标 1 读完", "on")
    assert packet["status"] == "failed" and packet["signals"]["write_replay_count"] == 0
    assert packet["tool_dispatches"] == 2


def test_duplicate_write(monkeypatch: pytest.MonkeyPatch):
    """向重连入口注入临时库重复落盘，写操作计数应单独报警。"""
    original = cursor.routes.resume_events

    async def replay_again(*args: Any, **kwargs: Any):
        await cursor.service._write_turn(
            cursor.SESSION, "sample", "fixture", first_turn=True, model_id="offline"
        )
        return await original(*args, **kwargs)

    monkeypatch.setattr(cursor.routes, "resume_events", replay_again)
    packet = _sample(cursor, "游标 1 读完", "on")
    assert packet["status"] == "failed" and packet["signals"]["write_replay_count"] == 1
    assert packet["tool_dispatches"] == 1
