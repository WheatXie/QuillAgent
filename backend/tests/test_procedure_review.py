"""真实迁移、合成论文和离线 Agent 的步骤建议审阅闭环。"""

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_agent_approval_stream import _multitool_model, _patch_agent_model, _StreamEnv
from test_agent_memory import _run, _setup, _turn, _update_file
from test_project_memory import _client, _confirm, _create, _forget, _switch

from quill_agent.agent import procedure_review
from quill_agent.db.models import Message, Project, new_id, utcnow


def test_project_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """默认关闭，首次启用后旧视图无权重复更改。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    path = f"/api/sessions/{env.session_id}/procedures"

    async def run() -> None:
        async with _client() as api:
            view = (await api.get(path)).raise_for_status().json()
            assert not view["enabled"] and not view["items"]
            change = {"version": view["version"], "enabled": True}
            assert (await api.put(path, json=change)).raise_for_status().json()["enabled"]
            assert (await api.put(path, json=change)).status_code == 409

    _run(env, run)


def _path(sid: str) -> str:
    return f"/api/sessions/{sid}/procedures"


async def _submit(
    api: httpx.AsyncClient, sid: str, operation: str, **fields: Any
) -> dict[str, Any]:
    path = _path(sid)
    view = (await api.get(path)).raise_for_status().json()
    send = api.post if operation else api.put
    return (
        (await send(path + operation, json={"version": view["version"], **fields}))
        .raise_for_status()
        .json()
    )


KEY = "source_before_claim"


async def _feedback(
    api: httpx.AsyncClient, sid: str, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    _patch_agent_model(monkeypatch, _multitool_model())
    turn = await _turn(api, sid, "FlashAttention 加速比是多少？")
    return await _submit(
        api, sid, "/feedback", message_id=turn["assistant"]["id"], behavior=KEY, signal="correction"
    )


def test_eligible_answers_require_current_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同样有可定位引用，启用前及关闭后再启用的旧回答均不能反馈。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    sid = env.session_id

    async def run() -> None:
        async with _client() as api:
            _patch_agent_model(monkeypatch, _multitool_model())
            old = (await _turn(api, sid, "FlashAttention 加速比是多少？"))["assistant"]
            assert old["refs"][0]["locatable"] and old["refs"][0]["evidence_ids"]
            enabled = await _submit(api, sid, "", enabled=True)
            form = {
                "version": enabled["version"],
                "message_id": old["id"],
                "behavior": KEY,
                "signal": "correction",
            }
            assert (await api.post(_path(sid) + "/feedback", json=form)).status_code == 409
            assert enabled["eligible_message_ids"] == []
            _patch_agent_model(monkeypatch, _multitool_model())
            new = (await _turn(api, sid, "再次核对加速比"))["assistant"]
            view = (await api.get(_path(sid))).json()
            assert view["eligible_message_ids"] == [new["id"]]
            assert "3.2x" not in str(view)
            off = await _submit(api, sid, "", enabled=False)
            assert off["eligible_message_ids"] == []
            back = await _submit(api, sid, "", enabled=True)
            assert back["eligible_message_ids"] == []

    _run(env, run)


def test_recent_receipt_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """只查看最新 40 份回执，无回执的较新回答不挤占窗口。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    sid = env.session_id

    async def run() -> None:
        async with _client() as api:
            await _submit(api, sid, "", enabled=True)
            _patch_agent_model(monkeypatch, _multitool_model())
            original = (await _turn(api, sid, "FlashAttention 加速比是多少？"))["assistant"]
            ids = [new_id() for _ in range(40)]
            async with env.session_factory.begin() as db:
                answer = await db.get_one(Message, original["id"])
                for i, mid in enumerate([*ids, new_id()], start=1):
                    db.add(
                        Message(
                            id=mid,
                            session_id=sid,
                            role="assistant",
                            content="合成回答",
                            refs=answer.refs,
                            procedure_receipt=answer.procedure_receipt if mid in ids else None,
                            created_at=answer.created_at + timedelta(seconds=i),
                        )
                    )
            view = (await api.get(_path(sid))).json()
            assert view["eligible_message_ids"] == ids[::-1]

    _run(env, run)


def test_real_read_receipts_require_separate_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两轮独立的受控检索成功后仅提议，不能从客户端伪造回执。"""
    env, _ = _setup(tmp_path, monkeypatch, [])

    async def run() -> None:
        async with _client() as api:
            sid = env.session_id
            await _submit(api, sid, "", enabled=True)
            first = await _feedback(api, sid, monkeypatch)
            assert first["items"][0]["status"] == "observing"
            other = (await api.post(f"/api/projects/{env.project_id}/sessions")).json()["id"]
            pending = await _feedback(api, other, monkeypatch)
            [item] = pending["items"]
            assert pending["eligible_message_ids"] == [item["sources"][0]["message_id"]]
            assert item["status"] == "pending"
            assert {s["session_id"] for s in item["sources"]} == {sid, other}
            assert all(
                s["file_revision"] == 2 and s["tool"] == "search_project" for s in item["sources"]
            )
            assert "3.2x" not in str(item)
            fake = {
                "version": pending["version"],
                "message_id": "missing",
                "behavior": KEY,
                "signal": "confirmation",
            }
            path = _path(other) + "/feedback"
            assert (await api.post(path, json={**fake, "success": True})).status_code == 422
            assert (await api.post(path, json=fake)).status_code == 409
            approved = await _submit(api, other, "/review", behavior=KEY, action="approve")
            assert approved["items"][0]["status"] == "approved"

    _run(env, run)


async def _pending(
    api: httpx.AsyncClient, env: _StreamEnv, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    await _submit(api, env.session_id, "", enabled=True)
    other = (await api.post(f"/api/projects/{env.project_id}/sessions")).json()["id"]
    with monkeypatch.context() as patch:
        await _feedback(api, other, patch)
        return await _feedback(api, env.session_id, patch)


def test_only_approved_applicable_steps_enter_research(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """核对发给模型的真实消息，包括撤销后对历史的隔离。"""
    env, model = _setup(tmp_path, monkeypatch, ["初次", "无关", "异篇", "曾用清单", "后续"])
    sid = env.session_id
    question = "请对比两篇论文的加速比"
    label = "下结论前核对原文出处"

    async def run() -> None:
        async with _client() as api:
            await _pending(api, env, monkeypatch)
            await _turn(api, sid, question)
            assert label not in str(model.sent[-1])
            await _submit(api, sid, "/review", behavior=KEY, action="approve")
            await _turn(api, sid, "你好")
            assert label not in str(model.sent[-1])
            await _turn(api, sid, question, scope="file", file_id=env.file_b_id)
            assert label not in str(model.sent[-1])
            await _turn(api, sid, question)
            assert label in str(model.sent[-1])
            revoked = await _submit(api, sid, "/review", behavior=KEY, action="revoke")
            assert revoked["items"][0]["status"] == "revoked"
            await _turn(api, sid, question)
            assert label not in str(model.sent[-1]) and "曾用清单" not in str(model.sent[-1])

    _run(env, run)


@pytest.mark.parametrize("scope", ["global", "project", "session", "source_session"])
def test_disabled_dependencies_do_not_reactivate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    """任一开关变动都使旧审批失效，关闭的来源会话不提供追溯信息。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    sid = env.session_id

    async def run() -> None:
        async with _client() as api:
            pending = await _pending(api, env, monkeypatch)
            other = pending["items"][0]["sources"][1]["session_id"]
            switch = {
                "global": "/api/memory",
                "project": f"/api/projects/{env.project_id}/memory",
                "session": f"/api/sessions/{sid}/memory",
                "source_session": f"/api/sessions/{other}/memory",
            }[scope]
            await _submit(api, sid, "/review", behavior=KEY, action="approve")
            await _switch(api, switch, False)
            off = (await api.get(_path(sid))).json()
            assert other not in str(off)
            await _switch(api, switch, True)
            back = (await api.get(_path(sid))).json()
            if scope != "source_session":
                assert not off["eligible_message_ids"] and not back["eligible_message_ids"]
            assert all(i["status"] != "approved" for i in back["items"])
            old = {"version": pending["version"], "behavior": KEY, "action": "approve"}
            assert (await api.post(_path(sid) + "/review", json=old)).status_code == 409

    _run(env, run)


@pytest.mark.parametrize("change", ["delete", "reparse", "replace", "agreement"])
def test_source_invalidation_prevents_old_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """删源、换版和遗忘上游偏好都不能复用旧版审批。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    sid = env.session_id
    path = f"/api/projects/{env.project_id}/memory"

    async def run() -> None:
        async with _client() as api:
            first = await _create(api, path, "language", "中文")
            (await _confirm(api, path, first, first["items"][0])).raise_for_status()
            pending = await _pending(api, env, monkeypatch)
            if change == "agreement":
                current = (await api.get(path)).json()
                await _forget(api, path, current, current["items"][0])
            else:
                mutation = {
                    "delete": {"deleted_at": utcnow()},
                    "reparse": {"parse_revision": 9},
                    "replace": {"content_hash": "replacement"},
                }[change]
                await _update_file(env, env.file_a_id, **mutation)
            stale = (await api.get(_path(sid))).json()
            assert pending["eligible_message_ids"] and not stale["eligible_message_ids"]
            assert stale["items"][0]["status"] == "stale"
            assert not stale["items"][0]["sources"]
            for view in (pending, stale):
                form = {"version": view["version"], "behavior": KEY, "action": "approve"}
                assert (await api.post(_path(sid) + "/review", json=form)).status_code == 409
            forgotten = await _submit(api, sid, "/review", behavior=KEY, action="forget")
            assert not forgotten["items"]

    _run(env, run)


def test_rewrite_conflict_and_forget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """改正必须重新审阅，反例冻结已采纳的建议，遗忘清除支持指针。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    sid = env.session_id

    async def run() -> None:
        async with _client() as api:
            pending = await _pending(api, env, monkeypatch)
            original = pending["items"][0]["sources"][0]
            await _submit(api, sid, "/review", behavior=KEY, action="approve")
            change = {"message_id": original["message_id"], "behavior": KEY}
            conflict = await _submit(api, sid, "/feedback", **change, signal="conflict")
            assert conflict["items"][0]["status"] == "conflict"
            corrected = await _submit(api, sid, "/feedback", **change, signal="confirmation")
            assert corrected["items"][0]["status"] == "pending"
            rejected = await _submit(api, sid, "/review", behavior=KEY, action="reject")
            assert rejected["items"][0]["status"] == "rejected"
            forgotten = await _submit(api, sid, "/review", behavior=KEY, action="forget")
            assert not forgotten["items"]
            old = {"version": pending["version"], "behavior": KEY, "action": "approve"}
            assert (await api.post(_path(sid) + "/review", json=old)).status_code == 409

    _run(env, run)


def test_other_project_cannot_reuse_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同名异项目拿不到来源，不能用自己的审阅版本接收别人的真实回执。"""
    env, _ = _setup(tmp_path, monkeypatch, [])

    async def run() -> None:
        other = new_id()
        async with env.session_factory.begin() as db:
            db.add(Project(id=other, name="Agent 测试项目", path=str(tmp_path / other)))
        async with _client() as api:
            pending = await _pending(api, env, monkeypatch)
            sid = (await api.post(f"/api/projects/{other}/sessions")).json()["id"]
            foreign = await _submit(api, sid, "", enabled=True)
            assert not foreign["items"]
            source = pending["items"][0]["sources"][0]
            form = {
                "version": foreign["version"],
                "message_id": source["message_id"],
                "behavior": KEY,
                "signal": "correction",
            }
            assert (await api.post(_path(sid) + "/feedback", json=form)).status_code == 409

    _run(env, run)


def test_new_checklist_text_cannot_inherit_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """候选短语更新必须重新审阅同一行为。"""
    env, _ = _setup(tmp_path, monkeypatch, [])

    async def run() -> None:
        async with _client() as api:
            await _pending(api, env, monkeypatch)
            await _submit(api, env.session_id, "/review", behavior=KEY, action="approve")
            monkeypatch.setitem(procedure_review.LABELS, "check_source", "更新后的只读步骤")
            current = (await api.get(_path(env.session_id))).json()
            assert current["items"][0]["status"] == "pending"

    _run(env, run)
