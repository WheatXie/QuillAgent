import { useContext, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  CircleDashed,
  ListTree,
  Pause,
  ShieldQuestion,
  Square,
  X,
} from "lucide-react";
import { useReducedMotion } from "motion/react";
import type { ResearchContext, ResearchRun, RunDetail } from "@/api";
import { elapsed, explainStatus, recordedSteps, runHistory } from "./runTrace";
import { RunArchive } from "./useRunArchive";
import { TimelineContext } from "./TimelineContext";
import {
  buildTimelineSteps,
  deriveInlineSummary,
  isSameTimelineTarget,
  matchArchivedRun,
  timelineTargetKey,
  type InlineTone,
  type PublicToolCall,
  type TimelineTarget,
} from "./timelineModel";
import s from "./ResearchTimeline.module.css";

type Team = NonNullable<ResearchContext["team"]>;

interface Props {
  sessionId?: string;
  turnId?: string;
  versionId?: string;
  assistantId?: string;
  trace?: RunDetail;
  calls?: PublicToolCall[];
  live?: boolean;
  stopped?: boolean;
  stopping?: boolean;
  reconnecting?: boolean;
  needsVerify?: boolean;
  team?: Team;
  resumed?: boolean;
  refCount?: number;
}

const shortTime = (ms: number) =>
  ms < 1000
    ? `${Math.round(ms)}ms`
    : ms < 60_000
      ? `${(ms / 1000).toFixed(1)}s`
      : `${Math.floor(ms / 60_000)}m ${Math.floor((ms / 1000) % 60)}s`;

function ToneIcon({ tone, reduced }: { tone: InlineTone; reduced: boolean }) {
  if (tone === "running") {
    return (
      <CircleDashed
        size={13}
        strokeWidth={1.9}
        className={reduced ? undefined : s.spin}
        aria-hidden="true"
      />
    );
  }
  if (tone === "waiting") {
    return <ShieldQuestion size={13} strokeWidth={1.9} aria-hidden="true" />;
  }
  if (tone === "stopping") {
    return <Square size={10} strokeWidth={0} fill="currentColor" aria-hidden="true" />;
  }
  if (tone === "success") {
    return <Check size={13} strokeWidth={2} aria-hidden="true" />;
  }
  if (tone === "warning") {
    return <Pause size={12} strokeWidth={1.9} aria-hidden="true" />;
  }
  if (tone === "danger") {
    return <AlertCircle size={13} strokeWidth={1.9} aria-hidden="true" />;
  }
  return <X size={13} strokeWidth={1.9} aria-hidden="true" />;
}

function CompactTeamWarning({ team }: { team: Team }) {
  const labels = {
    completed: "已完成",
    failed: "失败",
    timeout: "超时",
    unverified: "未通过核验",
    empty: "未找到依据",
  };
  const partial = team.evidence_scout !== "completed" || team.claim_reviewer !== "completed";
  return (
    <div className={s.teamInline} data-partial={partial || undefined}>
      <span>
        协作核对：找依据 {labels[team.evidence_scout]} · 查局限 {labels[team.claim_reviewer]} · 登记{" "}
        {team.registered} 条依据
      </span>
    </div>
  );
}

/** 回答流内的精简摘要卡：只留极短动作摘要、可读状态、受控依据和独立图标文字按钮，点击打开独立浮窗 */
export function ResearchTimeline({
  sessionId,
  turnId,
  versionId,
  assistantId,
  trace,
  calls = [],
  live = false,
  stopped = false,
  stopping = false,
  reconnecting = false,
  needsVerify = false,
  team,
  refCount = 0,
}: Props) {
  const archive = useContext(RunArchive);
  const timeline = useContext(TimelineContext);
  const reduced = useReducedMotion() ?? false;
  const openBtnRef = useRef<HTMLButtonElement>(null);
  const [clock, setClock] = useState<number | null>(null);

  const effectiveSessionId = sessionId ?? trace?.session_id ?? archive?.sessionId;
  const restored = archive
    ? matchArchivedRun(archive.rows, {
        sessionId: effectiveSessionId,
        runId: trace?.run_id,
        assistantId,
      })
    : undefined;
  const run = live ? trace : (restored ?? trace);
  const removed = Boolean(run && archive?.removed.has(run.run_id));

  const stale = !live && trace?.status === "running";
  const detail = stale ? undefined : trace;
  const current = detail ?? run;
  const active = current ? current.status === "running" && !stale : live;

  useEffect(() => {
    if (!active || removed) return;
    const tick = () => setClock(Date.now());
    const start = window.setTimeout(tick, 0);
    const timer = window.setInterval(tick, 500);
    return () => {
      window.clearTimeout(start);
      window.clearInterval(timer);
    };
  }, [active, removed]);

  if (removed) return null;
  if (!run && calls.length === 0) {
    return team ? <CompactTeamWarning team={team} /> : null;
  }

  const traceSteps = detail ? recordedSteps(detail, active ? clock : null) : [];
  const steps = buildTimelineSteps({
    traceSteps,
    detail,
    calls,
    now: active ? clock : null,
    live,
  });
  const duration = current ? elapsed(current, active ? clock : null) : null;
  const summary = deriveInlineSummary({
    run,
    detail,
    steps,
    calls,
    live,
    stopped,
    stopping,
    reconnecting,
    needsVerify,
    durationMs: duration,
    refCount,
  });

  const targetKey = timelineTargetKey({
    runId: run?.run_id,
    turnId,
    versionId,
    assistantId,
  });
  const candidateTarget: TimelineTarget | null =
    targetKey && effectiveSessionId
      ? {
          sessionId: effectiveSessionId,
          key: targetKey,
          runId: run?.run_id,
          assistantId,
          turnId,
          versionId,
          source: "inline",
        }
      : null;
  const isOpen = isSameTimelineTarget(timeline?.activeTarget ?? null, candidateTarget);
  const partialTeam =
    team && (team.evidence_scout !== "completed" || team.claim_reviewer !== "completed");

  function openFloat() {
    if (!timeline || !candidateTarget) return;
    timeline.open(candidateTarget, openBtnRef.current);
  }

  const hasToolTrail = summary.toolTrail.visible.length > 0;
  const showHeaderHeadline =
    !hasToolTrail ||
    summary.tone === "stopping" ||
    reconnecting ||
    needsVerify ||
    (run?.status === "paused" && run.reason === "cancelled");

  return (
    <section
      className={s.strip}
      aria-label="执行摘要"
      data-tone={summary.tone}
      data-active={isOpen || undefined}
    >
      <div
        className={s.mainRow}
        onClick={(event) => {
          if ((event.target as HTMLElement | null)?.closest("button")) return;
          if (window.getSelection()?.toString()) return;
          openFloat();
        }}
      >
        <span className={s.iconCell} data-tone={summary.tone} aria-hidden="true">
          <ToneIcon tone={summary.tone} reduced={reduced} />
        </span>

        <span className={s.textGroup}>
          <span className={s.statusWord} data-tone={summary.tone} role="status">
            {summary.statusLabel}
          </span>
          {showHeaderHeadline ? (
            <span className={s.headline} title={summary.headline}>
              {summary.headline}
            </span>
          ) : null}
        </span>

        {summary.durationMs !== null ? (
          <span className={s.duration}>{shortTime(summary.durationMs)}</span>
        ) : null}

        <button
          ref={openBtnRef}
          type="button"
          className={s.openBtn}
          aria-haspopup="dialog"
          aria-expanded={isOpen}
          aria-label={`打开任务时间线（${summary.statusLabel}）`}
          onClick={openFloat}
        >
          <ListTree size={13} strokeWidth={1.85} aria-hidden="true" />
          <span>时间线</span>
        </button>
      </div>

      {hasToolTrail ? (
        <ul className={s.toolTrail} aria-label="本轮操作概要">
          {summary.toolTrail.visible.map((item, idx) => {
            const showPurpose = Boolean(item.purpose && item.purpose !== summary.statusLabel);
            return (
              <li key={item.key} className={s.toolItem} data-outcome={item.outcome}>
                <span className={s.toolDot} aria-hidden="true" />
                <span className={s.toolName}>
                  {item.count > 1 ? `${item.label} ×${item.count}` : item.label}
                </span>
                {showPurpose ? <span className={s.toolPurpose}>{item.purpose}</span> : null}
                {summary.toolTrail.overflowCount > 0 &&
                idx === summary.toolTrail.visible.length - 1 ? (
                  <span
                    className={s.toolOverflow}
                    title={`已折叠：${summary.toolTrail.overflowNames.join("、")}`}
                  >
                    +{summary.toolTrail.overflowCount} 项
                  </span>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}

      {summary.evidenceBadges.length > 0 ? (
        <div className={s.evidenceRow} aria-label="关联依据">
          <span className={s.evidenceLead}>依据</span>
          {summary.evidenceBadges.map((badge) => (
            <span key={badge} className={s.evidenceChip}>
              {badge}
            </span>
          ))}
        </div>
      ) : null}

      {partialTeam && team ? <CompactTeamWarning team={team} /> : null}
    </section>
  );
}

function UnansweredEntry({ run }: { run: ResearchRun }) {
  const timeline = useContext(TimelineContext);
  const reduced = useReducedMotion() ?? false;
  const buttonRef = useRef<HTMLButtonElement>(null);
  const key = `run:${run.run_id}`;
  const isOpen = timeline?.activeKey === key;
  const date = new Date(run.started_at).toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
  const isSavedStop = run.status === "paused" && run.reason === "cancelled";
  const tone: InlineTone =
    run.status === "running"
      ? "running"
      : isSavedStop
        ? "neutral"
        : run.status === "paused" || run.status === "rejected"
          ? "warning"
          : run.status === "failed" || run.status === "interrupted" || run.status === "disconnected"
            ? "danger"
            : "neutral";
  const label = isSavedStop ? "已停止，进度已保存" : explainStatus(run.status, run.reason);

  return (
    <div className={s.archiveRow} data-tone={tone} data-active={isOpen || undefined}>
      <span className={s.iconCell} data-tone={tone} aria-hidden="true">
        <ToneIcon tone={tone} reduced={reduced} />
      </span>
      <span className={s.archiveMeta}>
        <span className={s.archiveDate}>{date}</span>
        <span className={s.archiveState} data-tone={tone}>
          {label}
        </span>
      </span>
      <span className={s.duration}>{shortTime(run.duration_ms)}</span>
      <button
        ref={buttonRef}
        type="button"
        className={s.openBtn}
        aria-haspopup="dialog"
        aria-expanded={isOpen}
        aria-label={`查看 ${date} 未生成回答的运行时间线`}
        onClick={() => {
          timeline?.open(
            {
              sessionId: run.session_id,
              key,
              runId: run.run_id,
              source: "unanswered",
            },
            buttonRef.current,
          );
        }}
      >
        <ListTree size={13} strokeWidth={1.85} aria-hidden="true" />
        <span>时间线</span>
      </button>
    </div>
  );
}

export function UnansweredRuns({ attached }: { attached: (string | undefined)[] }) {
  const archive = useContext(RunArchive);
  const [onlyIssues, setOnlyIssues] = useState(false);
  if (!archive) return null;
  const rows = archive.rows.filter((item) => !item.assistant_id && !attached.includes(item.run_id));
  if (!rows.length && !archive.failed) return null;
  const { current, previous, filtered, issueCount } = runHistory(rows, onlyIssues);

  return (
    <aside className={s.unanswered} aria-label="未生成回答的运行记录">
      {archive.failed ? (
        <button type="button" className={s.retry} onClick={archive.retry}>
          读取运行记录失败，重试
        </button>
      ) : null}
      {current.map((run) => (
        <UnansweredEntry key={run.run_id} run={run} />
      ))}
      {previous.length > 0 ? (
        <details className={s.unansweredFold}>
          <summary>未生成回答的记录 · {previous.length}</summary>
          {issueCount > 0 && issueCount < previous.length ? (
            <label className={s.filter}>
              <input
                type="checkbox"
                checked={onlyIssues}
                onChange={(event) => setOnlyIssues(event.currentTarget.checked)}
              />
              只看失败与意外中断 · {issueCount}
            </label>
          ) : null}
          <div className={s.archiveList}>
            {filtered.map((run) => (
              <UnansweredEntry key={run.run_id} run={run} />
            ))}
          </div>
        </details>
      ) : null}
    </aside>
  );
}
