"""S2.2 的 HTTP 接口：会话、消息、回合与模型设置。

路径都挂在 /api 下，返回结构与 schemas.py 一一对应。模型设置只支持一套
OpenAI Chat Completions，密钥不经过任何读取接口。
"""

import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas
from quill_agent.db.engine import get_session
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers import client, embeddings, reranker, settings

from . import agreements, procedure_review, replay, service, steering, trace_store, tracing
from .public_events import public_events

router = APIRouter(prefix="/api")

type SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _settings_error(exc: settings.SettingsError) -> ApiError:
    """设置错误分两类：用户填错是业务校验失败，文件读写失败是服务侧问题。"""
    if isinstance(exc, settings.SettingsInvalidError):
        return ApiError(ErrorCode.SETTINGS_INVALID, str(exc))
    return ApiError(ErrorCode.SETTINGS_UNREADABLE, str(exc))


def _provider_error(exc: client.ProviderError) -> ApiError:
    """上游错误分三类：配置问题、超时、其余不可用，各自的 code 前端要分开讲。"""
    if isinstance(exc, client.ProviderConfigError):
        return ApiError(ErrorCode.PROVIDER_BAD_REQUEST, str(exc))
    if isinstance(exc, client.ProviderTimeoutError):
        return ApiError(ErrorCode.PROVIDER_TIMEOUT, str(exc))
    return ApiError(ErrorCode.PROVIDER_UNREACHABLE, str(exc))


@router.get("/projects/{project_id}/sessions")
async def list_sessions(project_id: str, db: SessionDep) -> list[schemas.SessionOut]:
    """项目下的会话列表，最近用过的在前。"""
    return [schemas.session_out(row) for row in await service.list_sessions(db, project_id)]


@router.post("/projects/{project_id}/sessions")
async def create_session(
    project_id: str, db: SessionDep, form: schemas.MemorySettings | None = None
) -> schemas.SessionOut:
    """新建一个空会话，首轮对话后自动用用户文字命名。"""
    return schemas.session_out(await service.create_session(db, project_id, form))


@router.put("/sessions/{session_id}/memory")
async def update_memory(
    session_id: str, form: schemas.MemorySettings, db: SessionDep
) -> schemas.SessionOut:
    """修改本会话的研究约定，下一轮开始生效。"""
    return schemas.session_out(await service.update_memory(db, session_id, form))


@router.get("/sessions/{session_id}/paused")
async def list_paused(session_id: str) -> list[schemas.PausedResearch]:
    """读取近期中断的研究进度。"""
    return await service.pending_research(session_id)


@router.delete("/sessions/{session_id}/paused/{task_id}")
async def forget_paused(session_id: str, task_id: str) -> dict[str, bool]:
    """丢弃指定进度。"""
    await service.forget_research(session_id, task_id)
    return {"ok": True}


@router.get("/sessions/{session_id}/messages")
async def list_messages(session_id: str, db: SessionDep) -> list[schemas.MessageOut]:
    """会话的完整消息历史，按时间正序，UI 一次拉全。"""
    return [schemas.message_out(row) for row in await service.list_messages(db, session_id)]


@router.post("/sessions/{session_id}/turns")
async def create_turn(session_id: str, form: schemas.CreateTurn) -> schemas.TurnOut:
    """发一轮对话，同步等模型完整回复；用户与助手两条消息一起落库。"""
    result = await service.run_turn(
        session_id,
        form.content,
        file_id=form.file_id,
        scope=form.scope,
    )
    return schemas.turn_out(result.session, result.user, result.assistant)


@router.post("/sessions/{session_id}/turns/stream")
async def create_stream_turn(
    session_id: str,
    form: schemas.StreamTurn,
    trace: bool = False,
    resumable: bool = False,
    activity: bool = False,
) -> StreamingResponse:
    """跑一轮流式对话，按 SSE 推公开进展、正文和终态。

    form.scope == "project" 时跨当前项目全部活跃文献检索；form.file_id 有值且非全项目
    模式时锁单篇；两者均为空走普通聊天。检查和落库都在 service 里；默认断开时关掉上游流。显式续接模式保留生产者并启用运行诊断。
    """
    snapshot = await service.prepare_stream(
        session_id,
        form.file_id,
        scope=form.scope,
        mode=form.mode,
        reader=form if form.active_file_id else None,
    )
    turn_mode: schemas.ChatMode | None = "agent" if snapshot else form.mode

    mode: trace_store.Mode = (
        turn_mode or "rag" if form.scope == "project" or form.file_id else "chat"
    )
    source = service.stream_turn(
        session_id,
        form.content,
        model=form.model,
        effort=form.effort,
        resume_id=form.resume_id,
        team=form.team,
        team_policy=form.team_policy,
        file_id=form.file_id,
        scope=form.scope,
        mode=turn_mode,
        snapshot=snapshot,
    )
    projected = public_events(source, activity=activity and mode == "agent")
    if resumable:
        run_id, stream = tracing.tracked_stream(
            service.SessionFactory, session_id, mode, projected, replay.RUN_TIMEOUT
        )
        return replay.start(session_id, run_id, stream)

    async def events() -> AsyncIterator[bytes]:
        async with aclosing(
            tracing.observe(service.SessionFactory, session_id, mode, projected, trace)
        ) as stream:
            async for event in stream:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/sessions/{session_id}/runs/{run_id}/events")
async def resume_events(
    session_id: str,
    run_id: str,
    cursor: str | None = None,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """重订阅公开事件。没有启动、审批或执行工具的权限。"""
    return await replay.subscribe(session_id, run_id, cursor, last_event_id)


@router.get("/sessions/{session_id}/runs")
async def list_runs(session_id: str) -> list[trace_store.Run]:
    """只列本会话最近的运行摘要，包括未生成助手消息的运行。"""
    return await tracing.list_runs(service.SessionFactory, session_id)


@router.get("/sessions/{session_id}/runs/{run_id}")
async def get_run(session_id: str, run_id: str) -> trace_store.Detail:
    """返回与会话和消息关联的本机运行详情。"""
    return await tracing.get_run(service.SessionFactory, session_id, run_id)


@router.get("/sessions/{session_id}/runs/{run_id}/export")
async def export_run(session_id: str, run_id: str) -> dict[str, object]:
    """按会话取当前诊断快照，不含消息和断点，不用于事件重放。"""
    detail = await tracing.get_run(service.SessionFactory, session_id, run_id)
    return tracing.diagnostic(detail)


@router.delete("/sessions/{session_id}/runs/{run_id}")
async def delete_run(session_id: str, run_id: str) -> dict[str, bool]:
    """保留问答与断点，仅删除本次运行记录。"""
    await tracing.delete_run(service.SessionFactory, session_id, run_id)
    return {"ok": True}


@router.post("/sessions/{session_id}/runs/{run_id}/steer")
async def steer(session_id: str, run_id: str, form: steering.Instruction) -> steering.Event:
    """仅向指定的活跃研究轮投递。"""
    if not (inbox := tracing.find_inbox(session_id, run_id)):
        raise ApiError(ErrorCode.STEERING_CLOSED)
    return await inbox.receive(form)


@router.get("/sessions/{session_id}/runs/{run_id}/steer")
async def list_instructions(
    session_id: str, run_id: str, response: Response
) -> list[steering.Event]:
    """本机会话私有内容，独立于诊断导出。"""
    response.headers["Cache-Control"] = "private, no-store"
    return await steering.history(
        service.SessionFactory, session_id, run_id, tracing.find_inbox(session_id, run_id)
    )


@router.post("/sessions/{session_id}/runs/{run_id}/cancel")
async def cancel_run(session_id: str, run_id: str) -> dict[str, bool]:
    """用户主动停止正在运行的问答。"""
    tracing.cancel(session_id, run_id)
    return {"ok": True}


@router.post("/sessions/{session_id}/approvals/{approval_id}")
async def decide_approval(
    session_id: str,
    approval_id: str,
    form: schemas.ApprovalDecision,
) -> schemas.ApprovalDecisionOut:
    """提交人工审批裁决，恢复对应流式研究 Agent 的挂起执行。"""
    if form.approved and not await service.approval_available(session_id, approval_id):
        raise ApiError(ErrorCode.APPROVAL_RESOLVED)
    return service.submit_approval_decision(
        session_id,
        approval_id,
        approved=form.approved,
        accepted_steps=form.accepted_steps,
    )


@router.get("/model-settings/models")
async def list_saved_models(request: Request) -> list[str]:
    """兼容旧客户端的无参数请求，只用已保存的配置。"""
    return await list_models(request, schemas.TestModelSettings())


@router.post("/model-settings/models")
async def list_models(request: Request, form: schemas.TestModelSettings) -> list[str]:
    """临时地址与 Key 只从请求体接收，缺省时按同源规则沿用已保存的配置。"""
    if request.scope.get("query_string"):
        raise ApiError(ErrorCode.SETTINGS_INVALID, "请通过 POST 请求体提交模型配置")
    try:
        current = settings.resolve_list_settings(base_url=form.base_url, api_key=form.api_key)
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    try:
        return await client.list_models(current)
    except client.ProviderError as exc:
        raise _provider_error(exc) from exc


@router.get("/model-settings")
async def read_model_settings() -> schemas.ModelSettingsOut:
    """读模型设置，Key 只回一个是否已配置。"""
    try:
        current = settings.load_settings()
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    return schemas.model_settings_out(current)


@router.put("/model-settings")
async def save_model_settings(form: schemas.SaveModelSettings) -> schemas.ModelSettingsOut:
    """保存模型设置。换主机又没给新 Key 时，旧 Key 不会被沿用。"""
    try:
        current = settings.save_settings(
            base_url=form.base_url,
            model=form.model,
            api_key=form.api_key,
            supports_vision=form.supports_vision,
        )
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    return schemas.model_settings_out(current)


@router.post("/model-settings/test")
async def test_model_settings(
    form: schemas.TestModelSettings | None = None,
) -> schemas.ModelTestOut:
    """用当前或表单里的配置发一条短消息，确认推理通路。"""
    try:
        current = settings.resolve_test_settings(
            base_url=form.base_url if form else None,
            model=form.model if form else None,
            api_key=form.api_key if form else None,
        )
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    try:
        reply, elapsed = await client.test_connection(current)
    except client.ProviderError as exc:
        raise _provider_error(exc) from exc
    return {"ok": True, "model": current.model, "latency_ms": elapsed, "reply": reply[:200]}


@router.get("/retrieval-settings")
async def read_retrieval_settings() -> schemas.RetrievalSettingsOut:
    """读检索模型设置，Key 只回是否已配置。"""
    try:
        current = settings.load_retrieval_settings()
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    return schemas.retrieval_settings_out(current)


@router.put("/retrieval-settings")
async def save_retrieval_settings(
    form: schemas.UpdateRetrievalSettings,
) -> schemas.RetrievalSettingsOut:
    """保存检索模型设置，不覆盖已有对话模型设置。"""
    embedding_update = settings.EmbeddingUpdate(
        base_url=form.embedding.base_url,
        model=form.embedding.model,
        api_key=form.embedding.api_key,
        dimensions=form.embedding.dimensions,
    )
    reranker_update = (
        settings.RerankerUpdate(
            enabled=form.reranker.enabled,
            base_url=form.reranker.base_url,
            model=form.reranker.model,
            api_key=form.reranker.api_key,
        )
        if form.reranker is not None
        else None
    )
    try:
        current = settings.save_retrieval_settings(
            embedding=embedding_update,
            reranker=reranker_update,
        )
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    return schemas.retrieval_settings_out(current)


@router.post("/retrieval-settings/test")
async def test_retrieval_settings(
    form: schemas.ProbeRetrievalRequest | None = None,
) -> schemas.ProbeRetrievalOut:
    """探测向量模型及可选重排模型的连通性。"""
    emb_form = form.embedding if form else None
    rr_form = form.reranker if form else None
    try:
        current = settings.resolve_retrieval_test_settings(
            embedding=settings.EmbeddingProbeInput(
                base_url=emb_form.base_url,
                model=emb_form.model,
                api_key=emb_form.api_key,
                dimensions=emb_form.dimensions,
            )
            if emb_form is not None
            else None,
            reranker=settings.RerankerProbeInput(
                enabled=rr_form.enabled,
                base_url=rr_form.base_url,
                model=rr_form.model,
                api_key=rr_form.api_key,
            )
            if rr_form is not None
            else None,
        )
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    try:
        emb_probe = await embeddings.probe_embedding(current.embedding)
        rr_probe = (
            await reranker.probe_reranker(current.reranker) if current.reranker.enabled else None
        )
    except client.ProviderError as exc:
        raise _provider_error(exc) from exc
    return {
        "ok": True,
        "embedding": {
            "ok": True,
            "model": emb_probe.model,
            "dimensions": emb_probe.dimensions,
            "latency_ms": emb_probe.latency_ms,
        },
        "reranker": (
            {
                "ok": True,
                "model": rr_probe.model,
                "result_count": rr_probe.result_count,
                "latency_ms": rr_probe.latency_ms,
            }
            if rr_probe is not None
            else None
        ),
    }


@router.get("/memory")
async def memory_gate(db: SessionDep) -> agreements.Gate:
    """读取本机全局记忆开关。"""
    return await agreements.gate(db)


@router.put("/memory")
async def set_memory_gate(form: agreements.Gate, db: SessionDep) -> agreements.Gate:
    """设置本机全局记忆开关。"""
    return await agreements.switch_global(db, form)


@router.get("/projects/{project_id}/memory")
async def project_memory(project_id: str, db: SessionDep) -> agreements.View:
    """查看项目约定与待审变更。"""
    return await agreements.view(db, project_id)


@router.put("/projects/{project_id}/memory")
async def switch_project_memory(
    project_id: str, form: agreements.Switch, db: SessionDep
) -> agreements.View:
    """开关项目记忆，保留已有约定。"""
    return await agreements.change(db, project_id, form)


@router.post("/projects/{project_id}/memory/items")
async def add_agreement(project_id: str, form: agreements.Add, db: SessionDep) -> agreements.View:
    """提出待审约定。"""
    return await agreements.change(db, project_id, form)


@router.post("/projects/{project_id}/memory/items/{item_id}/confirm")
async def confirm_agreement(
    project_id: str, item_id: str, form: agreements.Revision, db: SessionDep
) -> agreements.View:
    """保留此项并遗忘同键其他候选和旧值。"""
    return await agreements.change(
        db, project_id, agreements.Review(version=form.version, item_id=item_id, action="confirm")
    )


@router.delete("/projects/{project_id}/memory/items/{item_id}")
async def forget_agreement(
    project_id: str,
    item_id: str,
    version: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
    db: SessionDep,
) -> agreements.View:
    """遗忘指定条目，原始会话由用户独立管理。"""
    return await agreements.change(
        db, project_id, agreements.Review(version=version, item_id=item_id, action="forget")
    )


@router.get("/sessions/{session_id}/procedures")
async def procedures(session_id: str, db: SessionDep) -> procedure_review.View:
    """在对话中审阅当前项目的实验步骤。"""
    return await procedure_review.review(db, session_id)


@router.put("/sessions/{session_id}/procedures")
async def toggle_procedures(
    session_id: str, form: agreements.Switch, db: SessionDep
) -> procedure_review.View:
    """显式启用实验，关闭时清除项目步骤。"""
    return await procedure_review.review(db, session_id, form)


@router.post("/sessions/{session_id}/procedures/feedback")
async def procedure_feedback(
    session_id: str, form: procedure_review.Feedback, db: SessionDep
) -> procedure_review.View:
    """用户对已提交的回答明确确认或纠正。"""
    return await procedure_review.review(db, session_id, form)


@router.post("/sessions/{session_id}/procedures/review")
async def decide_procedure(
    session_id: str, form: procedure_review.Decision, db: SessionDep
) -> procedure_review.View:
    """另行审阅具体版本的步骤。"""
    return await procedure_review.review(db, session_id, form)
