import {
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertCircle,
  Check,
  ChevronDown,
  CircleDashed,
  Copy,
  CornerDownRight,
  Download,
  Lock,
  Pause,
  RotateCcw,
  ShieldQuestion,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { api, ApiFailure, type ResearchContext, type ResearchRun, type RunDetail } from "@/api";
import { motionTokens } from "@/components/arc/lib/motion-tokens";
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
  deriveInlineSummary,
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

export interface TimelineTurnData {
  turnId: string;
  versionId: string;
  assistantId?: string;
  trace?: RunDetail;
  calls: PublicToolCall[];
  team?: Team;
  resumed?: boolean;
  live: boolean;
  stopped: boolean;
  stopping: boolean;
  reconnecting?: boolean;
  needsVerify?: boolean;
  steeringSummary?: TimelineSteeringSummary;
  refCount: number;
}

export interface TimelineFloatProps {
  target: TimelineTarget | null;
  turnData?: TimelineTurnData;
  archivedRun?: ResearchRun;
  onClose: () => void;
  onReturnFocus: () => void;
}

const shortTime = (ms: number) =>
  ms < 1000
    ? `${Math.round(ms)}ms`
    : ms < 60_000
      ? `${(ms / 1000).toFixed(1)}s`
      : `${Math.floor(ms / 60_000)}m ${Math.floor((ms / 1000) % 60)}s`;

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

function StepIcon({ step, reduced }: { step: TimelineStep; reduced: boolean }) {
  if (step.status === "running") {
    if (step.kind === "approval") {
      return <ShieldQuestion size={14} strokeWidth={1.8} aria-hidden="true" />;
    }
    return (
      <CircleDashed
        size={14}
        strokeWidth={1.8}
        className={reduced ? undefined : s.spin}
        aria-hidden="true"
      />
    );
  }
  if (step.status === "completed") {
    return <Check size={14} strokeWidth={2} aria-hidden="true" />;
  }
  if (step.status === "paused") {
    return <Pause size={13} strokeWidth={1.8} aria-hidden="true" />;
  }
  if (step.status === "cancelled") {
    return <Square size={11} strokeWidth={0} fill="currentColor" aria-hidden="true" />;
  }
  if (step.status === "failed" || step.status === "interrupted" || step.status === "disconnected") {
    return <AlertCircle size={14} strokeWidth={1.8} aria-hidden="true" />;
  }
  return <X size={14} strokeWidth={1.9} aria-hidden="true" />;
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

function TeamSummary({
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
    <div className={s.teamStrip} data-partial={partial || undefined}>
      <span>
        找依据 {labels[team.evidence_scout]} · 查局限 {labels[team.claim_reviewer]}
      </span>
      <span>
        {previous ? "接续前的助手" : "协作助手"}登记 {team.registered} 条依据
      </span>
      {receipt ? (
        <span>
          助手回执 · {team.calls} 次调用 ·{" "}
          {team.tokens != null
            ? `已返回 ${team.tokens.toLocaleString("zh-CN")}\u00a0tokens`
            : "用量未返回"}
        </span>
      ) : null}
      {timing ? (
        <span>
          并行用时 {durationLabel(timing.elapsed)} · 分支合计 {durationLabel(timing.combined)}
        </span>
      ) : null}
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

  const stepButtonsRef = useRef<Map<string, HTMLButtonElement>>(new Map());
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
  const inlineSummary = deriveInlineSummary({
    run: targetRun,
    detail,
    steps,
    calls,
    live,
    stopped,
    stopping,
    reconnecting: Boolean(turnData?.reconnecting),
    needsVerify: Boolean(turnData?.needsVerify),
    durationMs: duration,
    refCount: turnData?.refCount ?? 0,
  });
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

  const scale = Math.max(
    1,
    duration ?? 0,
    ...steps.map((step) => (step.start ?? 0) + (step.duration ?? 0)),
  );
  const timed = duration !== null && steps.some((step) => step.start !== null);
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

  function handleStepKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>, currentIndex: number) {
    if (steps.length === 0) return;
    let nextIndex = -1;
    if (event.key === "ArrowDown") {
      nextIndex = (currentIndex + 1) % steps.length;
    } else if (event.key === "ArrowUp") {
      nextIndex = (currentIndex - 1 + steps.length) % steps.length;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = steps.length - 1;
    }
    if (nextIndex === -1) return;
    event.preventDefault();
    const targetStep = steps[nextIndex];
    if (!targetStep) return;
    setSelection({ targetKey, stepId: targetStep.id });
    const node = stepButtonsRef.current.get(targetStep.id);
    if (node) {
      node.focus();
      node.scrollIntoView({ block: "nearest" });
    }
  }

  async function handleCopySummary() {
    const text = formatSanitizedCopySummary({
      mode: current?.mode,
      statusLabel: inlineSummary.statusLabel,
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
                      <span className={s.modeTag}>{modeTitle(current?.mode)}</span>
                      {readOnly ? (
                        <span className={s.readOnlyTag} title="历史记录只读，不可重放或重新审批">
                          <Lock size={11} strokeWidth={1.8} aria-hidden="true" />
                          <span>只读</span>
                        </span>
                      ) : null}
                    </div>
                    <DialogPrimitive.Description className={s.subtitle}>
                      <span className={s.statusPill} data-tone={inlineSummary.tone}>
                        {inlineSummary.statusLabel}
                      </span>
                      {inlineSummary.headline &&
                      inlineSummary.headline !== inlineSummary.statusLabel ? (
                        <span className={s.headline}>
                          {inlineSummary.headline.startsWith(`${inlineSummary.statusLabel}，`)
                            ? inlineSummary.headline.slice(inlineSummary.statusLabel.length + 1)
                            : inlineSummary.headline.startsWith(`${inlineSummary.statusLabel} · `)
                              ? inlineSummary.headline.slice(inlineSummary.statusLabel.length + 3)
                              : inlineSummary.headline}
                        </span>
                      ) : null}
                      {duration !== null ? (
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

                <div className={s.overview}>
                  <div className={s.overviewRow}>
                    <span>{steps.length > 0 ? `共 ${steps.length} 步` : "暂无细分步骤"}</span>
                    {usageText ? <span className={s.usageText}>{usageText}</span> : null}
                  </div>
                  {steeringSummaryLabel ? (
                    <p className={s.steeringNote} role="status">
                      {steeringSummaryLabel}
                    </p>
                  ) : null}
                  {inlineSummary.tone === "waiting" ? (
                    <p className={s.policyNote}>
                      审批预演与批准/拒绝操作在对话内进行，时间线仅同步状态。
                    </p>
                  ) : null}
                  {current?.truncated ? (
                    <p className={s.policyNote}>步骤较多，服务端仅保留前段关键节点。</p>
                  ) : null}
                  {team ? (
                    <TeamSummary
                      team={team}
                      timing={timing}
                      receipt={!detail && (!targetRun || fetchFailed)}
                      previous={previousTeam}
                    />
                  ) : null}
                </div>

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

                  {steps.length > 0 ? (
                    <ol
                      className={s.stepList}
                      aria-label="逐步执行过程"
                      style={{ "--axis": scale } as CSSProperties}
                    >
                      {steps.map((step, index) => {
                        const isSelected = selectedStep?.id === step.id;
                        const depth = Math.min(step.parents.length, 2);
                        const linked =
                          Boolean(selectedStep?.parents.includes(step.id)) ||
                          Boolean(selectedStep && step.parents.includes(selectedStep.id));
                        return (
                          <li
                            key={step.id}
                            className={s.stepItem}
                            data-status={step.status}
                            data-kind={step.kind}
                            data-depth={depth || undefined}
                          >
                            <button
                              ref={(node) => {
                                if (node) stepButtonsRef.current.set(step.id, node);
                                else stepButtonsRef.current.delete(step.id);
                              }}
                              type="button"
                              className={s.stepBtn}
                              aria-pressed={isSelected}
                              data-selected={isSelected || undefined}
                              data-linked={linked || undefined}
                              onClick={() =>
                                setSelection({
                                  targetKey,
                                  stepId: selectedId === step.id ? null : step.id,
                                })
                              }
                              onFocus={(event) => {
                                if (event.currentTarget.matches(":focus-visible")) {
                                  setSelection({ targetKey, stepId: step.id });
                                }
                              }}
                              onKeyDown={(event) => handleStepKeyDown(event, index)}
                            >
                              <span className={s.stepRail} aria-hidden="true">
                                <span className={s.stepIcon}>
                                  <StepIcon step={step} reduced={reduced} />
                                </span>
                                {index < steps.length - 1 ? <span className={s.stepSpine} /> : null}
                              </span>

                              <span className={s.stepContent}>
                                <span className={s.stepTop}>
                                  <span className={s.stepName}>
                                    {depth > 0 ? (
                                      <CornerDownRight
                                        size={12}
                                        strokeWidth={1.75}
                                        className={s.branchIcon}
                                        aria-hidden="true"
                                      />
                                    ) : null}
                                    <span>{step.label}</span>
                                  </span>
                                  <span className={s.stepStatus}>{step.statusLabel}</span>
                                  {step.duration !== null ? (
                                    <span className={s.stepTime}>{shortTime(step.duration)}</span>
                                  ) : null}
                                </span>

                                {step.summary ? (
                                  <span className={s.stepSummary}>{step.summary}</span>
                                ) : null}

                                {step.locationBadges.length > 0 ? (
                                  <span className={s.badgeRow}>
                                    {step.locationBadges.map((badge) => (
                                      <span key={badge} className={s.locBadge}>
                                        {badge}
                                      </span>
                                    ))}
                                  </span>
                                ) : null}

                                {timed && step.start !== null && step.duration !== null ? (
                                  <span className={s.ganttTrack} aria-hidden="true">
                                    <span
                                      className={s.ganttBar}
                                      data-running={step.status === "running" || undefined}
                                      style={
                                        {
                                          "--s": step.start,
                                          "--d": step.duration,
                                        } as CSSProperties
                                      }
                                    />
                                  </span>
                                ) : null}
                              </span>
                            </button>
                          </li>
                        );
                      })}
                    </ol>
                  ) : null}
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
                      <span>
                        {selectedStep.reasonLabel
                          ? `${selectedStep.statusLabel} · ${selectedStep.reasonLabel}`
                          : selectedStep.statusLabel}
                      </span>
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
                    {selectedStep.approvalNote ? (
                      <p className={s.inspectorLine}>{selectedStep.approvalNote}</p>
                    ) : null}
                    {selectedStep.citationSummary ? (
                      <p className={s.inspectorLine}>{selectedStep.citationSummary}</p>
                    ) : null}
                    {selectedStep.quantitySummary ? (
                      <p className={s.inspectorLine}>{selectedStep.quantitySummary}</p>
                    ) : null}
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
