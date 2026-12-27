import { useEffect, useRef, useState } from "react";
import { ApiFailure, send } from "@/api";
import type { Working } from "./document";
import type { Content, Snapshot } from "./protocol";
import type { Instruction, Job, Proposal, Stage } from "./assistant";
import { artHistory } from "./illustration";

interface Run {
  url: string;
  server?: Job;
  abort: AbortController;
  accept: (key: string) => Promise<void>;
  accepting: boolean;
  released: boolean;
}

function cancel(run: Run) {
  if (run.accepting) return;
  run.abort.abort();
  if (!run.server || run.released) return;
  run.released = true;
  // pagehide 也尽量交还写入权。服务端另设过期时间，窗口崩溃时也能恢复。
  void fetch(run.url + "cancel", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(run.server),
    keepalive: true,
  }).catch(() => {});
}

function friendly(error: unknown) {
  if (error instanceof ApiFailure) return error.detail || error.message;
  if (error instanceof Error && error.name !== "TypeError") return error.message;
  return "连接中断。请检查服务，重新载入后再试。";
}

export function useAssistant() {
  const current = useRef<Run | null>(null);
  const [stage, setStage] = useState<Stage | null>(null);
  useEffect(() => {
    const leave = () => {
      if (current.current) cancel(current.current);
      current.current = null;
    };
    function hide() {
      leave();
      setStage(null);
    }
    window.addEventListener("pagehide", hide);
    return () => {
      window.removeEventListener("pagehide", hide);
      leave();
    };
  }, []);
  function close() {
    if (current.current?.accepting) return;
    if (current.current) cancel(current.current);
    current.current = null;
    setStage(null);
  }
  function expire() {
    const run = current.current;
    if (!run || run.accepting) return;
    cancel(run);
    current.current = null;
    setStage({
      phase: "message",
      title: "提议已过期",
      message: "没有写入这次提议。可重新发起。",
      current: 0,
      count: 0,
    });
  }
  async function start<T extends Content>(
    working: Working<T>,
    task: Instruction,
    illustration = false,
  ) {
    if (current.current) return;
    const url = working.path + "/assistant/";
    const title =
      working.state.doc?.content.kind === "notes" ? "第 " + task.page + " 页" : "论文编辑稿";
    const run: Run = {
      url,
      abort: new AbortController(),
      accepting: false,
      released: false,
      async accept(key) {
        if (run.accepting || run.released || current.current !== run || !run.server) return;
        run.accepting = true;
        setStage((s) => s && { ...s, phase: "accepting", compare: false });
        try {
          const saved = await send<Snapshot<T>>(
            "POST",
            url + "accept",
            { ...run.server, proposal_id: key },
            AbortSignal.timeout(25000),
          );
          const prior = working.doc.get().doc?.content;
          working.doc.replace(saved, artHistory(prior, saved.content));
          run.released = true;
          if (current.current === run) {
            current.current = null;
            setStage(null);
          }
        } catch (e) {
          run.accepting = false;
          cancel(run);
          if (current.current !== run) return;
          current.current = null;
          setStage({
            phase: "message",
            title: "需要核对保存结果",
            message: friendly(e) + " 请查看重新载入的版本记录。",
            current: 0,
            count: 0,
          });
          void working.doc.open();
        }
      },
    };
    current.current = run;
    const initial: Stage = { phase: "base", title, illustration, count: 0, current: 0 };
    setStage(initial);
    try {
      const original = await working.doc.flush();
      if (current.current !== run) return;
      if (!original || original.busy)
        throw new Error("请先处理尚未保存的修改，或等待另一窗口结束操作。");
      // start 单独收回凭据，即便用户在请求过程中按了停止，也能清理迟到的任务。
      run.server = await send<Job>(
        "POST",
        url + "start",
        { version: original.version },
        AbortSignal.timeout(18000),
      );
      if (current.current !== run) {
        cancel(run);
        return;
      }
      setStage({ ...initial, phase: "planning" });
      const proposal = await send<Proposal>(
        "POST",
        url + "plan",
        { ...run.server, ...task, illustration },
        AbortSignal.any([run.abort.signal, AbortSignal.timeout(illustration ? 165000 : 95000)]),
      );
      if (current.current !== run) return;
      if (!proposal.content || !proposal.steps.length) {
        cancel(run);
        current.current = null;
        setStage({ ...initial, phase: "message", title: "未改动文稿", message: proposal.summary });
        return;
      }
      if (proposal.content.kind !== original.content.kind)
        throw new Error("提议和当前稿件不匹配，请重新发起。");
      setStage({
        ...initial,
        proposal,
        phase: "playing",
        original: original.content,
        expires: Date.parse(proposal.expires_at),
      });
    } catch (e) {
      cancel(run);
      if (current.current !== run) return;
      current.current = null;
      const message =
        illustration && e instanceof DOMException && e.name === "TimeoutError"
          ? "等待构图超时。可以简化细节，或将多幅插画分开生成。"
          : friendly(e);
      setStage({ ...initial, phase: "message", title: "这次没有写入", message });
    }
  }
  function land(index: number, arriving = false, parallel = 1) {
    setStage((s) =>
      s?.phase === "playing"
        ? { ...s, current: index, parallel, count: arriving ? index : index + 1 }
        : s,
    );
  }
  function inspect(index: number) {
    setStage((s) =>
      s?.proposal && s.phase !== "accepting"
        ? { ...s, current: index, phase: "review", count: s.proposal.steps.length, compare: false }
        : s,
    );
  }
  function compare() {
    setStage((s) => (s?.phase === "review" ? { ...s, compare: !s.compare } : s));
  }
  const accept = () => {
    if (stage?.phase === "review" && stage.proposal)
      void current.current?.accept(stage.proposal.proposal_id);
  };
  return { stage, start, close, accept, land, inspect, compare, expire };
}
export type Assistant = ReturnType<typeof useAssistant>;
