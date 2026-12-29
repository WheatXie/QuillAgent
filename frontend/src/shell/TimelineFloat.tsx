import { useContext, useEffect, useId, useRef, useState } from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { ChevronDown, Copy, Download, Lock, RotateCcw, Trash2, X } from "lucide-react";
import { api, ApiFailure, type ResearchContext, type ResearchRun, type RunDetail } from "@/api";
import { AgentTimeline } from "@/components/arc/agent-timeline/agent-timeline";
import { motionTokens } from "@/components/arc/lib/motion-tokens";
import { markFor } from "./modelMarks";
import { timelineRun } from "./timelineRun";
import {
  attention,
  diagnostic,
  durationLabel,
  elapsed,
  laneOrder,
  localSnapshot,
  recordedSteps,
  teamTiming,
} from "./runTrace";
import { runUsage, tokenLabel, usageLabel } from "./runUsage";
import { TeamSummary } from "./TeamSummary";
import { RunArchive } from "./useRunArchive";
import { SteeringArchive } from "./useArchivedSteering";
import {
  formatTimelineSteeringLabel,
  summarizeSteeringForTimeline,
  type TimelineSteeringSummary,
} from "./runControl";
import {
  buildTimelineSteps,
  canDeleteTimelineRun,
  deriveTimelineSummary,
  formatSanitizedCopySummary,
  isHistoricalReadOnly,
  modeTitle,
  type PublicToolCall,
  type TimelineStep,
  type TimelineTarget,
} from "./timelineModel";
import s from "./TimelineFloat.module.css";

type Team = NonNullable<ResearchContext["team"]>;
type Usage = NonNullable<ReturnType<typeof runUsage>>;

function inspectorLines(step: TimelineStep): string[] {
  const status = step.statusLabel?.trim();
  const notes = Array.from(
    new Set(
      [step.reasonLabel, step.approvalNote, step.summary]
        .map((line) => line?.trim() ?? "")
        .filter((line) => line && line !== status),
    ),
  );
  const badges = Array.from(
    new Set(step.locationBadges.map((badge) => badge.trim()).filter(Boolean)),
  ).join(" · ");
  return Array.from(
    new Set([
      ...notes.filter((line) => !notes.some((other) => other !== line && other.includes(line))),
      ...[badges, step.citationSummary, step.quantitySummary]
        .map((line) => line?.trim() ?? "")
        .filter(Boolean),
    ]),
  );
}

export interface TimelineTurnData {
  trace?: RunDetail;
  calls: PublicToolCall[];
  team?: Team;
  resumed?: boolean;
  modelId?: string;
  live: boolean;
  stopped: boolean;
  stopping: boolean;
  reconnecting?: boolean;
  needsVerify?: boolean;
  steeringSummary?: TimelineSteeringSummary;
}

export interface TimelineFloatProps {
  target: TimelineTarget | null;
  turnData?: TimelineTurnData;
  archivedRun?: ResearchRun;
  onClose: () => void;
  onReturnFocus: () => void;
}

async function copyPlainText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.append(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

function downloadDiagnostic(detail: RunDetail, now: number | null) {
  const payload = JSON.stringify(diagnostic(detail, now), null, 2);
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([payload], { type: "application/json" }));
  link.download = "quillagent-diagnostic.json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function UsageBreakdown({ usage }: { usage: Usage }) {
  const { total, main, helpers, unknown, history, rewrite } = usage;
  const missing = total.calls - total.pending - total.reported;
  const split = Boolean(helpers.calls || unknown.calls);
  const row = (label: string, meter: Usage["main"]) =>
    meter.calls > 0 ? (
      <span>
        {label} {meter.calls} 次 · {tokenLabel(meter)}
      </span>
    ) : null;
  if (!split && !history.calls && !rewrite.calls && missing <= 0) return null;
  return (
    <div className={s.breakdown}>
      {split ? row("主流程", main) : null}
      {row("协作助手", helpers)}
      {row("未归类", unknown)}
      {row("其中主流程筛选历史", history)}
      {row("其中主流程改写检索词", rewrite)}
      {missing > 0 && total.calls > 1 ? <span>{missing} 次调用未返回用量</span> : null}
    </div>
  );
}

export function TimelineFloat({
  target,
  turnData,
  archivedRun,
  onClose,
  onReturnFocus,
}: TimelineFloatProps) {
  const archive = useContext(RunArchive);
  const steeringArchive = useContext(SteeringArchive);
  const reduced = useReducedMotion() ?? false;
  const advancedId = useId();
  const open = target !== null;

  const liveTrace = turnData?.trace;
  const live = Boolean(turnData?.live);
  const stopped = Boolean(turnData?.stopped);
  const stopping = Boolean(turnData?.stopping);
  const stale = Boolean(turnData && !live && liveTrace?.status === "running");
  const snapshot = stale ? undefined : liveTrace;
  const targetRun = live ? liveTrace : (archivedRun ?? liveTrace);
  const fetchSessionId = open && targetRun && !snapshot ? targetRun.session_id : null;
  const fetchRunId = open && targetRun && !snapshot ? targetRun.run_id : null;
  const fetchKey = fetchSessionId && fetchRunId ? `${fetchSessionId}:${fetchRunId}` : null;

  const [loaded, setLoaded] = useState<{ key: string; detail: RunDetail } | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [clock, setClock] = useState<number | null>(null);

  const [selection, setSelection] = useState<{ targetKey: string; stepId: string | null }>({
    targetKey: "",
    stepId: null,
  });
  const [advancedFor, setAdvancedFor] = useState<string | null>(null);
  const [confirmDeleteFor, setConfirmDeleteFor] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [notice, setNotice] = useState<{ targetKey: string; text: string } | null>(null);

  const copyTimerRef = useRef(0);

  const matchedLoaded = fetchKey && loaded?.key === fetchKey ? loaded.detail : undefined;
  const fetchFailed = Boolean(fetchKey && failedKey === fetchKey);
  const safeLoaded =
    matchedLoaded?.status === "running" && targetRun?.status !== "running"
      ? undefined
      : matchedLoaded;
  const offline = Boolean(
    stale &&
    fetchFailed &&
    targetRun?.status === "running" &&
    (!safeLoaded || safeLoaded.status === "running"),
  );
  const fallbackTrace = safeLoaded ?? liveTrace;
  const detail =
    offline && fallbackTrace ? localSnapshot(fallbackTrace, stopped) : (snapshot ?? safeLoaded);
  const current = detail ?? targetRun;
  const active = current ? current.status === "running" && !stale : live;

  useEffect(() => {
    if (!fetchKey || !fetchSessionId || !fetchRunId) return;
    const controller = new AbortController();
    const { signal } = controller;
    const key = fetchKey;
    api
      .runDetail(fetchSessionId, fetchRunId, signal)
      .then((row) => {
        if (signal.aborted) return;
        setLoaded({ key, detail: row });
        setFailedKey((prev) => (prev === key ? null : prev));
      })
      .catch(() => {
        if (!signal.aborted) setFailedKey(key);
      });
    return () => controller.abort();
  }, [fetchKey, fetchSessionId, fetchRunId, attempt]);

  useEffect(() => {
    if (!open || !active) return;
    const tick = () => setClock(Date.now());
    const start = window.setTimeout(tick, 0);
    const timer = window.setInterval(tick, 500);
    return () => {
      window.clearTimeout(start);
      window.clearInterval(timer);
    };
  }, [open, active]);

  useEffect(() => {
    if (!open || !targetRun || targetRun.mode !== "agent") return;
    if (turnData?.steeringSummary) return;
    steeringArchive?.ensure(targetRun.run_id, targetRun.status);
  }, [open, targetRun, turnData?.steeringSummary, steeringArchive]);

  useEffect(() => () => window.clearTimeout(copyTimerRef.current), []);

  const targetKey = target?.key ?? "";
  const calls = turnData?.calls ?? [];
  const traceSteps = detail ? recordedSteps(detail, active ? clock : null) : [];
  const orderedTraceSteps = traceSteps.length > 0 ? laneOrder(traceSteps) : [];
  const steps = buildTimelineSteps({
    traceSteps: orderedTraceSteps,
    detail,
    calls,
    now: active ? clock : null,
    live,
  });

  const focusPoints = attention(traceSteps);
  const duration = current ? elapsed(current, active ? clock : null) : null;
  const summary = deriveTimelineSummary({
    run: targetRun,
    detail,
    steps,
    calls,
    live,
    stopped,
    stopping,
    reconnecting: Boolean(turnData?.reconnecting),
    needsVerify: Boolean(turnData?.needsVerify),
  });
  const failedSteps =
    summary.tone === "success" ? steps.filter((step) => step.status === "failed").length : 0;
  let summaryHeadline: string | null = null;
  if (failedSteps > 0) {
    summaryHeadline = `其中 ${failedSteps} 步失败`;
  } else if (summary.headline && summary.headline !== summary.statusLabel) {
    const raw = summary.headline;
    const prefix = [`${summary.statusLabel}，`, `${summary.statusLabel} · `].find((p) =>
      raw.startsWith(p),
    );
    summaryHeadline = prefix ? raw.slice(prefix.length) : raw;
  }
  const archivedSteeringEntries =
    targetRun && targetRun.mode === "agent"
      ? (steeringArchive?.get(targetRun.run_id).entries ?? [])
      : [];
  const effectiveSteeringSummary =
    turnData?.steeringSummary ??
    (archivedSteeringEntries.length > 0
      ? summarizeSteeringForTimeline({
          entries: archivedSteeringEntries,
          receiptsBySeq: {},
        })
      : undefined);
  const steeringSummaryLabel = effectiveSteeringSummary
    ? formatTimelineSteeringLabel(effectiveSteeringSummary)
    : undefined;

  const readOnly = isHistoricalReadOnly({ live, status: current?.status });
  const usage = detail ? runUsage(detail) : undefined;
  const resumed = Boolean(turnData?.resumed);
  const usageText = usage ? usageLabel(usage, resumed) : undefined;
  const team = turnData?.team;
  const previousTeam = Boolean(
    resumed && detail && !detail.truncated && !traceSteps.some((step) => step.kind === "agent"),
  );
  const timing = traceSteps.length > 0 ? teamTiming(traceSteps) : undefined;

  const selectedId = selection.targetKey === targetKey ? selection.stepId : null;
  const selectedStep =
    steps.find((step) => step.id === selectedId) ??
    steps.find(
      (step) =>
        step.id ===
        (focusPoints.active?.id ??
          focusPoints.stopped?.id ??
          focusPoints.failed?.id ??
          focusPoints.longest?.id),
    ) ??
    steps.at(-1);

  const chartLive = Boolean(active && !stale);
  const rawModelId = turnData?.modelId?.trim();
  const strippedModelId = rawModelId ? rawModelId.replace(/^cn:/i, "") : undefined;
  const displayModel =
    rawModelId &&
    strippedModelId &&
    rawModelId.length <= 64 &&
    /^[A-Za-z0-9][A-Za-z0-9.:_/-]*$/.test(rawModelId) &&
    strippedModelId.toLowerCase() !== "local" &&
    !/^(?:sk|pk|rk)[-_]/i.test(rawModelId) &&
    !/^(?:sk|pk|rk)[-_]/i.test(strippedModelId) &&
    !/^AIza/.test(rawModelId) &&
    !/^AIza/.test(strippedModelId)
      ? strippedModelId
      : undefined;

  const parsedStartedAt =
    chartLive && detail?.started_at ? Date.parse(detail.started_at) : Number.NaN;
  const startedAt = Number.isFinite(parsedStartedAt) ? parsedStartedAt : undefined;

  const baseChartRun = detail ? timelineRun(steps, duration, chartLive) : null;
  const chartRun = baseChartRun
    ? {
        ...baseChartRun,
        title: `${modeTitle(current?.mode)} · ${steps.length} 步`,
        ...(startedAt !== undefined ? { startedAt } : {}),
        agents: baseChartRun.agents.map((agent, index) => {
          if (index !== 0 || !displayModel) return agent;
          const Mark = markFor(displayModel);
          return {
            ...agent,
            model: displayModel,
            mark: <Mark />,
          };
        }),
      }
    : null;

  const showAdvanced = advancedFor === targetKey;
  const showDeleteConfirm = confirmDeleteFor === targetKey;
  const deletableRun = offline ? targetRun : current;
  const canDelete = canDeleteTimelineRun({
    hasArchive: Boolean(archive),
    live,
    run: deletableRun,
  });
  const loadingDetail = Boolean(fetchKey && !detail && !fetchFailed);
  const currentNotice = notice?.targetKey === targetKey ? notice.text : "";

  function flashNotice(text: string) {
    setNotice({ targetKey, text });
    window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => {
      setNotice((prev) => (prev?.targetKey === targetKey && prev.text === text ? null : prev));
    }, 2600);
  }

  async function handleCopySummary() {
    const text = formatSanitizedCopySummary({
      mode: current?.mode,
      statusLabel: summary.statusLabel,
      durationMs: duration,
      steps,
      usageText,
      steeringSummaryLabel,
      team,
    });
    const ok = await copyPlainText(text);
    flashNotice(ok ? "已复制脱敏过程摘要" : "复制失败，请重试");
  }

  async function handleDeleteRun() {
    if (!canDelete || !deletableRun || deleting) return;
    setDeleting(true);
    try {
      await api.clearRun(deletableRun.session_id, deletableRun.run_id);
      archive?.remove(deletableRun.run_id, deletableRun.session_id);
      setConfirmDeleteFor(null);
      onClose();
    } catch (error) {
      if (error instanceof ApiFailure && error.status === 404) {
        archive?.remove(deletableRun.run_id, deletableRun.session_id);
        setConfirmDeleteFor(null);
        onClose();
      } else {
        flashNotice("记录未清除，请稍后重试");
      }
    } finally {
      setDeleting(false);
    }
  }

  const instant = { duration: 0 } as const;

  return (
    <DialogPrimitive.Root
      open={open}
      onOpenChange={(next) => {
        if (!next && !deleting) {
          setConfirmDeleteFor(null);
          onClose();
        }
      }}
    >
      <AnimatePresence>
        {open && target ? (
          <DialogPrimitive.Portal forceMount>
            <DialogPrimitive.Overlay asChild forceMount>
              <motion.div
                className={s.overlay}
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={
                  reduced
                    ? instant
                    : {
                        duration: motionTokens.duration.fast,
                        ease: [...motionTokens.ease.standard],
                      }
                }
              />
            </DialogPrimitive.Overlay>

            <DialogPrimitive.Content
              asChild
              forceMount
              onCloseAutoFocus={(event) => {
                event.preventDefault();
                onReturnFocus();
              }}
            >
              <motion.section
                className={s.dialog}
                initial={reduced ? { opacity: 0 } : { opacity: 0, x: 16, scale: 0.99 }}
                animate={{ opacity: 1, x: 0, scale: 1 }}
                exit={
                  reduced
                    ? { opacity: 0, transition: instant }
                    : {
                        opacity: 0,
                        x: 10,
                        scale: 0.99,
                        transition: {
                          duration: motionTokens.duration.fast,
                          ease: [...motionTokens.ease.standard],
                        },
                      }
                }
                transition={
                  reduced
                    ? instant
                    : {
                        default: motionTokens.spring.smooth,
                        opacity: {
                          duration: motionTokens.duration.fast,
                          ease: [...motionTokens.ease.enter],
                        },
                      }
                }
              >
                <header className={s.header}>
                  <div className={s.headerMain}>
                    <div className={s.titleRow}>
                      <DialogPrimitive.Title className={s.title}>任务时间线</DialogPrimitive.Title>
                      {!chartRun && current?.mode ? (
                        <span className={s.modeTag}>{modeTitle(current.mode)}</span>
                      ) : null}
                      {readOnly ? (
                        <span
                          className={s.readOnlyTag}
                          title="仅回放已记录的过程，不会重新执行或审批"
                        >
                          <Lock size={11} strokeWidth={1.8} aria-hidden="true" />
                          <span>只读</span>
                        </span>
                      ) : null}
                    </div>
                    <DialogPrimitive.Description className={s.subtitle}>
                      <span className={s.statusPill} data-tone={summary.tone}>
                        {summary.statusLabel}
                      </span>
                      {summaryHeadline ? (
                        <span className={s.headline}>{summaryHeadline}</span>
                      ) : null}
                      {!chartRun && duration !== null ? (
                        <span className={s.totalDuration}>{durationLabel(duration)}</span>
                      ) : null}
                    </DialogPrimitive.Description>
                  </div>
                  <DialogPrimitive.Close
                    className={s.closeBtn}
                    aria-label="关闭任务时间线"
                    disabled={deleting}
                  >
                    <X size={16} strokeWidth={1.75} aria-hidden="true" />
                  </DialogPrimitive.Close>
                </header>

                {steeringSummaryLabel || summary.tone === "waiting" || current?.truncated ? (
                  <div className={s.overview}>
                    {steeringSummaryLabel ? (
                      <p className={s.steeringNote} role="status">
                        {steeringSummaryLabel}
                      </p>
                    ) : null}
                    {summary.tone === "waiting" ? (
                      <p className={s.policyNote}>
                        审批预演与批准/拒绝操作在对话内进行，时间线仅同步状态。
                      </p>
                    ) : null}
                    {current?.truncated ? (
                      <p className={s.policyNote}>步骤较多，服务端仅保留前段关键节点。</p>
                    ) : null}
                  </div>
                ) : null}

                <div className={s.scrollArea} tabIndex={-1}>
                  {fetchFailed ? (
                    <div className={s.stateBox} role="alert">
                      <span>读取步骤失败{offline ? "，当前显示本机最后快照" : ""}</span>
                      <button
                        type="button"
                        className={s.inlineAction}
                        onClick={() => setAttempt((count) => count + 1)}
                      >
                        <RotateCcw size={12} strokeWidth={1.8} aria-hidden="true" />
                        <span>重试</span>
                      </button>
                    </div>
                  ) : null}

                  {loadingDetail ? (
                    <p className={s.emptyState} role="status">
                      正在读取本轮步骤…
                    </p>
                  ) : null}

                  {!loadingDetail && steps.length === 0 && !fetchFailed ? (
                    <p className={s.emptyState}>
                      {active ? "等待第一步开始…" : "本轮未记录细分步骤。"}
                    </p>
                  ) : null}

                  {chartRun ? (
                    <AgentTimeline
                      key={`${targetKey}:${active ? "live" : "done"}`}
                      run={chartRun}
                      live={chartLive}
                      onSpanSelect={(span) =>
                        setSelection({
                          targetKey,
                          stepId:
                            span?.id && steps.some((step) => step.id === span.id) ? span.id : null,
                        })
                      }
                    />
                  ) : null}

                  {(() => {
                    const hasExtra = Boolean(usageText || team || steps.length > 0);
                    if (!hasExtra) return null;

                    const body = (
                      <>
                        {usageText ? <p className={s.usageText}>{usageText}</p> : null}
                        {team ? (
                          <TeamSummary
                            className={s.teamStrip}
                            team={team}
                            timing={timing}
                            receipt={!detail && (!targetRun || fetchFailed)}
                            previous={previousTeam}
                          />
                        ) : null}
                        {steps.length > 0 ? (
                          <ol className={s.stepList} aria-label="逐步执行过程">
                            {steps.map((step, index) => {
                              const pinned = selectedId === step.id;
                              const activeStep = selectedStep?.id === step.id;
                              return (
                                <li key={step.id} className={s.stepItem}>
                                  <button
                                    type="button"
                                    className={s.stepButton}
                                    aria-pressed={pinned}
                                    data-active={activeStep ? "true" : undefined}
                                    data-status={step.status}
                                    onClick={() =>
                                      setSelection({
                                        targetKey,
                                        stepId: pinned ? null : step.id,
                                      })
                                    }
                                    onKeyDown={(event) => {
                                      let nextIndex: number;
                                      if (event.key === "ArrowDown") {
                                        nextIndex = Math.min(index + 1, steps.length - 1);
                                      } else if (event.key === "ArrowUp") {
                                        nextIndex = Math.max(index - 1, 0);
                                      } else if (event.key === "Home") {
                                        nextIndex = 0;
                                      } else if (event.key === "End") {
                                        nextIndex = steps.length - 1;
                                      } else {
                                        return;
                                      }
                                      event.preventDefault();
                                      const buttons = event.currentTarget
                                        .closest("ol")
                                        ?.querySelectorAll<HTMLButtonElement>("button");
                                      const targetButton = buttons?.[nextIndex];
                                      const targetStep = steps[nextIndex];
                                      if (targetButton && targetStep) {
                                        targetButton.focus();
                                        setSelection({ targetKey, stepId: targetStep.id });
                                      }
                                    }}
                                  >
                                    <span className={s.stepIndex} aria-hidden="true">
                                      {index + 1}
                                    </span>
                                    <span className={s.stepLabel}>{step.label}</span>
                                    <span className={s.stepMeta}>
                                      <span className={s.stepStatus}>{step.statusLabel}</span>
                                      {step.duration !== null ? (
                                        <span className={s.stepDuration}>
                                          {durationLabel(step.duration)}
                                        </span>
                                      ) : null}
                                    </span>
                                  </button>
                                </li>
                              );
                            })}
                          </ol>
                        ) : null}
                      </>
                    );

                    if (!chartRun) {
                      return <div className={s.plainDetails}>{body}</div>;
                    }

                    const summaryLabel =
                      steps.length > 0
                        ? usageText || team
                          ? `步骤与用量 · ${steps.length} 步`
                          : `步骤清单 · ${steps.length} 步`
                        : "用量与协作";

                    return (
                      <details key={targetKey} className={s.details}>
                        <summary className={s.detailsSummary}>{summaryLabel}</summary>
                        <div className={s.detailsBody}>{body}</div>
                      </details>
                    );
                  })()}
                </div>

                {selectedStep ? (
                  <div className={s.inspector} data-status={selectedStep.status}>
                    <div className={s.inspectorHead}>
                      <strong>
                        {[
                          ...selectedStep.parents.map(
                            (parentId) => steps.find((item) => item.id === parentId)?.label,
                          ),
                          selectedStep.label,
                        ]
                          .filter(Boolean)
                          .join(" › ")}
                      </strong>
                      <span>{selectedStep.statusLabel}</span>
                    </div>
                    <div className={s.inspectorMeta}>
                      {selectedStep.start !== null ? (
                        <span>开始于 {durationLabel(selectedStep.start)}</span>
                      ) : null}
                      {selectedStep.duration !== null ? (
                        <span>耗时 {durationLabel(selectedStep.duration)}</span>
                      ) : null}
                      {selectedStep.tokens != null ? (
                        <span>{selectedStep.tokens.toLocaleString("zh-CN")} tokens</span>
                      ) : null}
                    </div>
                    {inspectorLines(selectedStep).map((line) => (
                      <p key={line} className={s.inspectorLine}>
                        {line}
                      </p>
                    ))}
                  </div>
                ) : null}

                <footer className={s.footer}>
                  {showAdvanced ? (
                    <div id={advancedId} className={s.advancedTray}>
                      {usage ? <UsageBreakdown usage={usage} /> : null}
                      <div className={s.advancedRow}>
                        <span className={s.advancedHint}>
                          仅包含相对时间、步骤分类、公开摘要与计数；不含内部推理或原始参数。
                        </span>
                        {canDelete ? (
                          showDeleteConfirm ? (
                            <div className={s.confirmGroup}>
                              <span>仅清除本轮记录，问答与研究进度保留。</span>
                              <button
                                type="button"
                                className={s.secBtn}
                                disabled={deleting}
                                onClick={() => setConfirmDeleteFor(null)}
                              >
                                取消
                              </button>
                              <button
                                type="button"
                                className={`${s.secBtn} ${s.dangerBtn}`}
                                disabled={deleting}
                                onClick={() => void handleDeleteRun()}
                              >
                                {deleting ? "清除中…" : "确认清除"}
                              </button>
                            </div>
                          ) : (
                            <button
                              type="button"
                              className={`${s.secBtn} ${s.dangerBtn}`}
                              onClick={() => setConfirmDeleteFor(targetKey)}
                            >
                              <Trash2 size={12} strokeWidth={1.8} aria-hidden="true" />
                              <span>清除记录</span>
                            </button>
                          )
                        ) : null}
                      </div>
                    </div>
                  ) : null}

                  <div className={s.footerBar}>
                    <div className={s.footerActions}>
                      <button
                        type="button"
                        className={s.secBtn}
                        onClick={() => void handleCopySummary()}
                      >
                        <Copy size={12} strokeWidth={1.8} aria-hidden="true" />
                        <span>复制摘要</span>
                      </button>

                      {detail ? (
                        <button
                          type="button"
                          className={s.secBtn}
                          onClick={() => {
                            try {
                              downloadDiagnostic(detail, active ? clock : null);
                              flashNotice("已导出脱敏诊断文件");
                            } catch {
                              flashNotice("导出失败，请重试");
                            }
                          }}
                        >
                          <Download size={12} strokeWidth={1.8} aria-hidden="true" />
                          <span>{detail.status === "running" ? "导出快照" : "导出诊断"}</span>
                        </button>
                      ) : null}

                      <button
                        type="button"
                        className={s.secBtn}
                        aria-expanded={showAdvanced}
                        aria-controls={advancedId}
                        onClick={() => {
                          setConfirmDeleteFor(null);
                          setAdvancedFor(showAdvanced ? null : targetKey);
                        }}
                      >
                        <span>更多</span>
                        <ChevronDown
                          size={12}
                          strokeWidth={1.8}
                          className={s.chevron}
                          data-open={showAdvanced || undefined}
                          aria-hidden="true"
                        />
                      </button>
                    </div>

                    {currentNotice ? (
                      <span className={s.notice} role="status">
                        {currentNotice}
                      </span>
                    ) : (
                      <span className={s.kbdHint} aria-hidden="true">
                        ↑↓ 逐项核查 · Esc 关闭
                      </span>
                    )}
                  </div>
                </footer>
              </motion.section>
            </DialogPrimitive.Content>
          </DialogPrimitive.Portal>
        ) : null}
      </AnimatePresence>
    </DialogPrimitive.Root>
  );
}
