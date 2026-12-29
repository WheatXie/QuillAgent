"""仅在隔离环境中消费真实 SSE 生成器。原始业务帧只在本轮内存中使用。"""

import json
from pathlib import Path

from quill_agent import schemas
from quill_agent.agent import routes, trace_store
from quill_agent.errors import ApiError
from research_goal_flow import SID, _execute, _Trial
from state_trials import Row


async def capture(root: Path, name: str, data: Row) -> Row:
    """沿用研究目标的临时库、审批、脚本与磁盘断言，替换流消费入口。"""
    events: list[Row] = []
    record: Row = {"events": events, "detail": None, "export": None}

    async def drive(trial: _Trial) -> None:
        form = schemas.StreamTurn(
            content=data["question"], scope="project", mode="agent", show_reasoning=False
        )
        response = await routes.create_stream_turn(SID, form, trace=True)
        async for chunk in response.body_iterator:
            text = chunk if isinstance(chunk, str) else bytes(chunk).decode()
            event = json.loads(text.removeprefix("data: "))
            events.append(event)
            if event["type"] != "trace":
                trial.events.append(event)
            if event["type"] == "approval_required":
                await trial._decide(event)
        try:
            run_id = next(e["run"]["run_id"] for e in events if e["type"] == "trace")
            record["detail"] = await trace_store.detail(trial.factory, SID, run_id)
            record["export"] = await routes.export_run(SID, run_id)
        except (StopIteration, ApiError):
            return

    record["result"] = await _execute(root, name, data, drive=drive)
    return record
