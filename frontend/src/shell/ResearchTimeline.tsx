import { useContext, useEffect, useId, useState } from "react";
import { Activity, ChevronRight, Download, Trash2 } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import { api, ApiFailure, type ResearchContext, type ResearchRun, type RunDetail } from "@/api";
import { AgentTimeline } from "@/components/arc/agent-timeline/agent-timeline";
import { motionTokens } from "@/components/arc/lib/motion-tokens";
import { ToolCall } from "@/components/arc/tool-call/tool-call";
import {
  attention,
  diagnostic,
  durationLabel,
  elapsed,
  explainStatus,
  localSnapshot,
  observedSteps,
  recordedSteps,
  runHistory,
  teamTiming,
  type TimedCall,
} from "./runTrace";
import { RunArchive } from "./useRunArchive";
import { runUsage, tokenLabel, usageLabel } from "./runUsage";
import s from "./ResearchTimeline.module.css";

type Team = NonNullable<ResearchContext["team"]>;

interface Props {
  assistantId?: string;
  trace?: RunDetail;
  calls?: TimedCall[];
  live?: boolean;
  stopped?: boolean;
  team?: Team;
  resumed?: boolean;
}

type Usage = NonNullable<ReturnType<typeof runUsage>>;

function Breakdown({ usage }: { usage: Usage }) {
  const { total, main, helpers, unknown, history, rewrite } = usage;
  const missing = total.calls - total.pending - total.reported;
  const split = !!(helpers.calls || unknown.calls);
  const row = (label: string, meter: Usage["main"]) =>
    meter.calls > 0 && (
      <span>
        {label} {meter.calls} 次 · {tokenLabel(meter)}
      </span>
    );
  if (!split && !history.calls && !rewrite.calls && missing <= 0) return null;
  return (
    <div className={s.breakdown}>
      {split && row("主流程", main)}
      {row("协作助手", helpers)}
      {row("未归类", unknown)}
      {row("其中主流程筛选历史", history)}
      {row("其中主流程改写检索词", rewrite)}
      {missing > 0 && total.calls > 1 && <span>{missing} 次调用未返回用量</span>}
    </div>
  );
}

function TeamResult({
  team,
  timing,
  receipt,
  previous,
}: {
  team: Team;
  timing?: ReturnType<typeof teamTiming>;
  receipt?: boolean;
  previous?: boolean;
}) {
  const labels = {
    completed: "已完成",
    failed: "失败",
    timeout: "超时",
    unverified: "未通过核验",
    empty: "未找到依据",
  };
  const partial = team.evidence_scout !== "completed" || team.claim_reviewer !== "completed";
  return (
    <div className={s.team} data-partial={partial || undefined}>
      <span>
        找依据 {labels[team.evidence_scout]} · 查局限 {labels[team.claim_reviewer]}
      </span>
      <span>
        {previous ? "接续前的助手" : "助手"}登记 {team.registered} 条依据
      </span>
      {receipt && (
        <span>
          助手回执 · {team.calls} 次模型调用 ·{" "}
          {team.tokens != null
            ? "已返回 " + team.tokens.toLocaleString("zh-CN") + "\u00a0tokens"
            : "用量未返回"}
        </span>
      )}
      {timing && (
        <span>
          并行用时 {durationLabel(timing.elapsed)} · 分支合计 {durationLabel(timing.combined)}
        </span>
      )}
    </div>
  );
}

function download(detail: RunDetail) {
  const payload = JSON.stringify(diagnostic(detail, Date.now()), null, 2);
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([payload], { type: "application/json" }));
  link.download = "quillagent-diagnostic.json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function RunActions({ run, detail }: { run: ResearchRun; detail?: RunDetail }) {
  const archive = useContext(RunArchive);
  const [confirm, setConfirm] = useState(false);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  async function clear() {
    if (pending || run.status === "running") return;
    setPending(true);
    try {
      await api.clearRun(run.session_id, run.run_id);
      archive?.remove(run.run_id);
    } catch (error) {
      if (error instanceof ApiFailure && error.status === 404) archive?.remove(run.run_id);
      else setMessage("记录未清除，请稍后重试。");
    } finally {
      setPending(false);
    }
  }
  return (
    <div
      className={s.controls}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !pending) setConfirm(false);
      }}
    >
      {confirm ? (
        <>
          <span>仅清除本轮运行记录，问答和研究进度会保留。</span>
          <button
            type="button"
            disabled={pending}
            onClick={() => {
              setConfirm(false);
              setMessage("");
            }}
          >
            取消
          </button>
          <button
            type="button"
            className={s.danger}
            disabled={pending}
            onClick={() => void clear()}
          >
            {pending ? "清除中" : "确认清除"}
          </button>
        </>
      ) : (
        <>
          {detail && (
            <button
              type="button"
              onClick={() => {
                try {
                  download(detail);
                  setMessage("已准备诊断文件，仅含相对时间、步骤和计数。");
                } catch {
                  setMessage("导出失败，请重试。");
                }
              }}
            >
              <Download size={13} aria-hidden />
              {detail.status === "running" ? "导出当前脱敏快照" : "导出脱敏诊断"}
            </button>
          )}
          {archive && run.status !== "running" && (
            <button type="button" onClick={() => setConfirm(true)}>
              <Trash2 size={13} aria-hidden /> 清除记录
            </button>
          )}
        </>
      )}
      {message && <span role="status">{message}</span>}
    </div>
  );
}

function Timeline({
  run,
  trace,
  calls = [],
  live,
  stopped,
  team,
  resumed = false,
  date,
}: Props & { run?: ResearchRun; date?: string }) {
  const id = useId();
  const reduced = useReducedMotion();
  const [userOpen, setOpen] = useState<boolean>();
  const [loaded, setLoaded] = useState<RunDetail>();
  const [failure, setFailure] = useState(false);
  const [request, setRequest] = useState(0);
  const [clock, setClock] = useState<number | null>(null);
  const stale = !live && trace?.status === "running";
  const snapshot = stale ? undefined : trace;
  const last = loaded?.status === "running" && run?.status !== "running" ? undefined : loaded;
  const offline =
    stale && failure && run?.status === "running" && (!last || last.status === "running");
  const detail = offline ? localSnapshot(last ?? trace, !!stopped) : (snapshot ?? last);
  const current = detail ?? run;
  const active = current ? current.status === "running" && !stale : Boolean(live);
  const open = userOpen ?? active;

  useEffect(() => {
    if (!active) return;
    const tick = () => setClock(Date.now());
    const start = window.setTimeout(tick, 0);
    const timer = window.setInterval(tick, 500);
    return () => {
      window.clearTimeout(start);
      window.clearInterval(timer);
    };
  }, [active]);

  useEffect(() => {
    if ((!open && !stale) || snapshot || !run) return;
    const controller = new AbortController();
    const { signal } = controller;
    api
      .runDetail(run.session_id, run.run_id, signal)
      .then((row) => {
        if (signal.aborted) return;
        setLoaded(row);
        setFailure(false);
      })
      .catch(() => {
        if (!signal.aborted) setFailure(true);
      });
    return () => controller.abort();
  }, [open, snapshot, run, stale, request]);

  const steps = detail
    ? recordedSteps(detail, active ? clock : null)
    : observedSteps(calls, active ? clock : null);
  const usage = detail && runUsage(detail);
  const previous =
    resumed && detail && !detail.truncated && !steps.some((step) => step.kind === "agent");
  const { active: now, failed, longest, stopped: halted } = attention(steps);
  const duration = current ? elapsed(current, active ? clock : null) : null;
  const status =
    current?.status ??
    (active ? "running" : stopped ? "cancelled" : failed ? "failed" : "completed");
  const waiting = now?.kind === "approval";
  const title =
    current?.mode === "rag" ? "检索过程" : current?.mode === "chat" ? "回答过程" : "研究过程";
  const label =
    active && now
      ? waiting
        ? "等待确认"
        : now.label
      : stale && status === "running"
        ? stopped
          ? "等待停止回执"
          : "连接中断"
        : explainStatus(status, current?.reason ?? null);
  const issue = halted ?? failed;
  const failedAt = issue && !active && !open ? " · " + issue.label + (halted ? "" : "失败") : "";

  return (
    <section className={s.root} aria-label={title} data-open={open || undefined}>
      <button
        type="button"
        className={s.summary}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => setOpen(!open)}
      >
        <Activity size={15} aria-hidden />
        <span className={s.title}>{date ?? title}</span>
        <span
          className={s.state}
          role="status"
          data-status={waiting && active ? "waiting" : status}
        >
          {label}
          {failedAt}
        </span>
        {duration !== null && <span className={s.time}>{durationLabel(duration)}</span>}
        <motion.span
          className={s.chevron}
          initial={false}
          animate={{ rotate: open ? 90 : 0 }}
          transition={reduced ? { duration: 0 } : motionTokens.spring.snappy}
        >
          <ChevronRight size={14} aria-hidden />
        </motion.span>
        {usage && <span className={s.usage}>{usageLabel(usage, resumed)}</span>}
      </button>
      {open && usage && <Breakdown usage={usage} />}
      {team &&
        (open || team.evidence_scout !== "completed" || team.claim_reviewer !== "completed") && (
          <TeamResult
            team={team}
            timing={open ? teamTiming(steps) : undefined}
            receipt={!detail && (!run || failure)}
            previous={previous}
          />
        )}
      {open && (
        <motion.div
          id={id}
          className={s.panel}
          initial={reduced ? false : { opacity: 0, y: -3 }}
          animate={{ opacity: 1, y: 0 }}
          transition={reduced ? { duration: 0 } : motionTokens.spring.snappy}
        >
          {failure && (
            <button type="button" className={s.retry} onClick={() => setRequest((n) => n + 1)}>
              读取步骤失败，重试
            </button>
          )}
          {!failure && run && !detail && <p role="status">正在读取步骤…</p>}
          {steps.length > 0 && (
            <AgentTimeline
              steps={steps}
              duration={duration}
              active={now}
              failed={failed}
              longest={longest}
              stopped={halted}
            />
          )}
          {detail && !steps.length && <p>{active ? "等待第一步…" : "本轮没有详细步骤。"}</p>}
          {current?.truncated && <p>步骤较多，仅保留了部分记录。</p>}
          {calls.length > 0 && (
            <details className={s.tools}>
              <summary>工具参数与结果 · {calls.length}</summary>
              {calls.map((call) => (
                <ToolCall key={call.id} {...call} showInlineApprovalActions={false} />
              ))}
            </details>
          )}
          {current && (detail || failure) && (
            <RunActions run={offline ? run : current} detail={detail} />
          )}
        </motion.div>
      )}
    </section>
  );
}

export function ResearchTimeline(props: Props) {
  const archive = useContext(RunArchive);
  const { trace, assistantId, calls, live, team } = props;
  const restored = archive?.rows.find((row) =>
    trace ? row.run_id === trace.run_id : row.assistant_id === assistantId,
  );
  const run = live ? trace : (restored ?? trace);
  if (run && archive?.removed.has(run.run_id)) return null;
  if (!run && !calls?.length) return team ? <TeamResult team={team} receipt /> : null;
  return <Timeline key={run?.run_id} {...props} run={run} />;
}

export function UnansweredRuns({ attached }: { attached: (string | undefined)[] }) {
  const archive = useContext(RunArchive);
  const [onlyIssues, setOnlyIssues] = useState(false);
  if (!archive) return null;
  const rows = archive.rows.filter((item) => !item.assistant_id && !attached.includes(item.run_id));
  if (!rows.length && !archive.failed) return null;
  const { current, previous, filtered, issueCount } = runHistory(rows, onlyIssues);
  function entry(run: ResearchRun) {
    const date = new Date(run.started_at).toLocaleString("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    return <Timeline key={run.run_id} run={run} date={date} />;
  }
  return (
    <aside className={s.unanswered} aria-label="未生成回答的运行记录">
      {archive.failed && (
        <button type="button" className={s.retry} onClick={archive.retry}>
          读取运行记录失败，重试
        </button>
      )}
      {current.map(entry)}
      {previous.length > 0 && (
        <details>
          <summary>未生成回答的记录 · {previous.length}</summary>
          {issueCount > 0 && issueCount < previous.length && (
            <label className={s.filter}>
              <input
                type="checkbox"
                checked={onlyIssues}
                onChange={(event) => setOnlyIssues(event.currentTarget.checked)}
              />
              只看失败与意外中断 · {issueCount}
            </label>
          )}
          {filtered.map(entry)}
        </details>
      )}
    </aside>
  );
}
