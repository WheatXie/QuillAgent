"use client";

// Adapted from Arc Kit agent-timeline (d333200). See ../LICENSE.

import {
  Fragment,
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type {
  CSSProperties,
  MutableRefObject,
  PointerEvent as ReactPointerEvent,
  ReactNode,
  RefObject,
} from "react";
import {
  AnimatePresence,
  animate,
  motion,
  useInView,
  useMotionValue,
  useReducedMotion,
} from "motion/react";
import {
  ArrowLeft,
  ArrowRight,
  Bot,
  CircleX,
  CornerDownRight,
  Pause,
  Play,
  RotateCw,
  RotateCcw,
  Wrench,
} from "lucide-react";
import Button from "../button/button";
import SegmentedControl from "../segmented-control/segmented-control";
import TextShimmer from "../text-shimmer/text-shimmer";
import { motionTokens } from "../lib/motion-tokens";
import styles from "./agent-timeline.module.css";

export type AgentTimelineKind = "thinking" | "tool" | "waiting";

/** One row of the timeline: an agent and its model. */
export interface AgentTimelineAgent {
  id: string;
  name: string;
  model?: string;
  role?: string;
  /** Series color for the row. Defaults to neutral for the orchestrator and --series-1 to --series-4 after it. */
  color?: string;
  /** Mark shown before the model name. Defaults to a generic icon when omitted. */
  mark?: ReactNode;
}

/** One stretch of work on an agent's lane. Times are seconds from the start of the run. */
export interface AgentTimelineSpan {
  id?: string;
  agentId: string;
  kind: AgentTimelineKind;
  start: number;
  /** Leave out while the span is open in a live run. */
  end?: number;
  label: string;
  detail?: string;
  tool?: string | { name: string; mark?: ReactNode };
  tokens?: number;
  status?: "ok" | "failed";
  retry?: boolean;
}

/** Work passed between two agents. The connector shape is inferred from the spans around it. */
export interface AgentTimelineHandoff {
  from: string;
  to: string;
  at: number;
  label?: string;
}

export interface AgentTimelineRun {
  title?: string;
  agents: AgentTimelineAgent[];
  spans: AgentTimelineSpan[];
  handoffs?: AgentTimelineHandoff[];
  duration?: number;
  /** Epoch ms the live run started, so a late mount still counts from the real start. */
  startedAt?: number;
}

export interface AgentTimelineProps {
  /** The run to display. */
  run: AgentTimelineRun;
  /** Heading. Defaults to run.title, then "执行时间线". */
  title?: string;
  /** Replay from zero when the timeline scrolls into view. Defaults to false. */
  autoPlay?: boolean;
  /** Starting playback speed. 1 is real time. */
  speed?: number;
  /** Options in the speed control. The control hides when only one speed remains. */
  speeds?: number[];
  /** Follow a run in progress. */
  live?: boolean;
  /** Called when a span is pinned, with the span, or unpinned, with null. */
  onSpanSelect?: (span: AgentTimelineSpan | null) => void;
  /** Called once each time a replay reaches the end or a live run ends. */
  onComplete?: () => void;
  className?: string;
  style?: CSSProperties;
}

interface PlacedSpan extends AgentTimelineSpan {
  id: string;
  index: number;
  row: number;
  open: boolean;
  toolInfo?: { name: string; mark?: ReactNode };
}

interface Connector {
  id: string;
  handoff: AgentTimelineHandoff;
  from: number;
  to: number;
  at: number;
  shape: "in" | "out" | "line";
  up: boolean;
  color: string;
  x0: number;
  x1: number;
  sourceSpan?: string;
  targetSpan?: string;
}

interface TimelineModel {
  agents: (AgentTimelineAgent & { index: number; color: string })[];
  spans: PlacedSpan[];
  byRow: PlacedSpan[][];
  connectors: Connector[];
  duration: number;
}

const SERIES = ["var(--series-1)", "var(--series-2)", "var(--series-3)", "var(--series-4)"];

/** Seconds as "42ms" under 1s, "7.4s" under 100s, or "1m 12s" beyond that. */
function formatTime(seconds: number) {
  const clamped = Math.max(0, seconds);
  const ms = Math.round(clamped * 1000);
  if (ms < 1000) return `${ms}ms`;
  if (clamped < 100) return `${clamped.toFixed(1)}s`;
  const minutes = Math.floor(clamped / 60);
  const rest = Math.floor(clamped % 60);
  return `${minutes}m ${String(rest).padStart(2, "0")}s`;
}

const tokenFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 });
const formatTokens = (value: number) => tokenFormat.format(Math.round(value));
/** Sub-second spans stay in ms; longer spans match formatTime precision. */
const formatSpanTime = (seconds: number) => formatTime(seconds);

/** The axis keeps headroom past the last event and rounds to a tick step that never crowds the labels. */
function niceAxis(end: number, extra: number) {
  const padded = Math.max(end + 4, extra + 1, 10);
  const step = padded <= 30 ? 10 : padded <= 120 ? 30 : 60;
  return Math.ceil(padded / step) * step;
}

/** Vertical center of a row's bar, in plot pixels. */
const rowCenter = (row: number) => 6 + 44 * row + 22;
const timeOffset = (time: number) => `${time} / var(--axis) * 100%`;
const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));
const subscribeHydration = () => () => {};

const KIND_LABEL: Record<AgentTimelineKind, string> = {
  thinking: "处理",
  tool: "工具",
  waiting: "等待",
};

const enterEase = [...motionTokens.ease.enter] as [number, number, number, number];
const standardEase = [...motionTokens.ease.standard] as [number, number, number, number];

function modelMark(agent: AgentTimelineAgent) {
  if (agent.mark) return agent.mark;
  return <Bot aria-hidden="true" strokeWidth={1.75} />;
}

function toolMark(tool: { name: string; mark?: ReactNode }) {
  if (tool.mark) return tool.mark;
  return <Wrench aria-hidden="true" strokeWidth={1.75} />;
}

/** The play and pause glyphs share one cell, so the button never changes size. */
function PlayGlyph({ playing }: { playing: boolean }) {
  return (
    <span className={styles.glyph} data-playing={playing || undefined} aria-hidden="true">
      <Play className={styles.glyphPlay} fill="currentColor" strokeWidth={1.75} />
      <Pause className={styles.glyphPause} fill="currentColor" strokeWidth={1.75} />
    </span>
  );
}

function Separator() {
  return (
    <>
      <span className={styles.sep} aria-hidden="true">
        {"\u00a0\u00b7"}
      </span>{" "}
    </>
  );
}

/** Counters reserve the width of their final value, so the header never shifts while it counts. */
function Count({ value, reserve }: { value: string; reserve?: string }) {
  return (
    <span className={styles.count}>
      {reserve && reserve.length > value.length ? (
        <span className={styles.countSizer} aria-hidden="true">
          {reserve}
        </span>
      ) : null}
      <span className={styles.countValue}>{value}</span>
    </span>
  );
}

interface SpanButtonProps {
  span: PlacedSpan;
  agentName: string;
  state: "active" | "done";
  dim: boolean;
  pinned: boolean;
  tabbable: boolean;
  showIcon: boolean;
  onHover: (id: string) => void;
  onLeave: () => void;
  onFocusSpan: (id: string, visible: boolean) => void;
  onBlurSpan: () => void;
  onPick: (id: string) => void;
}

/** One bar on a lane. The width comes from --now, so a replay never re-renders it per frame. */
const SpanButton = memo(function SpanButton({
  span,
  agentName,
  state,
  dim,
  pinned,
  tabbable,
  showIcon,
  onHover,
  onLeave,
  onFocusSpan,
  onBlurSpan,
  onPick,
}: SpanButtonProps) {
  const failed = span.status === "failed" && state === "done";
  const tool = span.toolInfo;
  const kindLabel =
    tool && tool.name.trim() !== span.label.trim()
      ? `${KIND_LABEL[span.kind]}，${tool.name}`
      : KIND_LABEL[span.kind];
  const range = span.open
    ? `自 ${formatTime(span.start)} 起，进行中`
    : `${formatTime(span.start)} 至 ${formatTime(span.end ?? span.start)}`;
  const label = `${agentName}，${kindLabel}${failed ? "，失败" : ""}：${span.label}，${range}${span.tokens ? `，${formatTokens(span.tokens)} tokens` : ""}`;
  return (
    <button
      type="button"
      className={styles.span}
      data-kind={span.kind}
      data-state={state}
      data-failed={failed || undefined}
      data-dim={dim || undefined}
      data-span-id={span.id}
      aria-pressed={pinned}
      aria-label={label}
      tabIndex={tabbable ? 0 : -1}
      style={
        {
          "--s": span.start,
          "--d": span.open ? 1e5 : (span.end ?? span.start) - span.start,
        } as CSSProperties
      }
      onPointerEnter={(event) => {
        if (event.pointerType === "mouse") onHover(span.id);
      }}
      onPointerLeave={(event) => {
        if (event.pointerType === "mouse") onLeave();
      }}
      onFocus={(event) => onFocusSpan(span.id, event.currentTarget.matches(":focus-visible"))}
      onBlur={onBlurSpan}
      onClick={() => onPick(span.id)}
    >
      {state === "done" && showIcon ? (
        failed ? (
          <CircleX className={styles.spanIcon} aria-hidden="true" strokeWidth={2} />
        ) : span.retry ? (
          <RotateCw className={styles.spanIcon} aria-hidden="true" strokeWidth={2} />
        ) : null
      ) : null}
    </button>
  );
});

interface SpanCardProps {
  span: PlacedSpan;
  model: TimelineModel;
  now: number;
  layoutKey: string;
  reduced: boolean;
  rootRef: RefObject<HTMLElement | null>;
  plotRef: React.RefObject<HTMLDivElement | null>;
  axisRef: MutableRefObject<number>;
}

/** The hover card. It glides between spans, flips below the row when there is no room above, and springs to a new height. */
function SpanCard({
  span,
  model,
  now,
  layoutKey,
  reduced,
  rootRef,
  plotRef,
  axisRef,
}: SpanCardProps) {
  const x = useMotionValue(0);
  const y = useMotionValue(0);
  const flip = useMotionValue("0%");
  const height = useMotionValue<number | "auto">("auto");
  const anchor = useRef<{ id: string; above: boolean } | null>(null);
  const bodyRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const root = rootRef.current;
    const plot = plotRef.current;
    if (!root || !plot) return;
    const rootBox = root.getBoundingClientRect();
    const plotBox = plot.getBoundingClientRect();
    const width = Math.min(280, rootBox.width - 16);
    const left =
      plotBox.left - rootBox.left + (span.start / Math.max(axisRef.current, 0.001)) * plotBox.width;
    const top = plotBox.top - rootBox.top + rowCenter(span.row) - 8;
    const above = top - 10 - 120 > 0;
    const nextX = clamp(left - 12, 8, rootBox.width - width - 8);
    const nextY = above ? top - 8 : top + 16 + 8;
    const last = anchor.current;
    anchor.current = { id: span.id, above };
    if (!last || reduced || last.above !== above || last.id === span.id) {
      x.jump(nextX);
      y.jump(nextY);
      flip.jump(above ? "-100%" : "0%");
      return;
    }
    animate(x, nextX, { type: "spring", visualDuration: 0.26, bounce: 0 });
    animate(y, nextY, { type: "spring", visualDuration: 0.26, bounce: 0 });
  }, [span.id, span.start, span.row, layoutKey, reduced, rootRef, plotRef, axisRef, x, y, flip]);

  useEffect(() => {
    const node = bodyRef.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    let first = true;
    const observer = new ResizeObserver(([entry]) => {
      const next = entry?.borderBoxSize?.[0]?.blockSize ?? node.offsetHeight;
      if (first || reduced) {
        height.jump(next);
        first = false;
        return;
      }
      animate(height, next, motionTokens.spring.smooth);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [height, reduced]);

  const agent = model.agents[span.row];
  const tool = span.toolInfo;
  const ended = !span.open && now >= (span.end ?? 0);
  const failed = span.status === "failed" && ended;
  const elapsed = span.open
    ? Math.max(0, now - span.start)
    : Math.min(now, span.end ?? now) - span.start;
  const handoffs = model.connectors
    .filter(
      (connector) =>
        (connector.targetSpan === span.id && connector.to === span.row) ||
        (connector.sourceSpan === span.id && connector.from === span.row),
    )
    .filter((connector) => connector.at <= now + 0.01);

  return (
    <motion.div
      className={styles.cardLayer}
      style={{ x, y }}
      initial={{ opacity: 0 }}
      animate={{
        opacity: 1,
        transition: { duration: motionTokens.duration.fast, ease: enterEase },
      }}
      exit={{
        opacity: 0,
        transition: { duration: motionTokens.duration.instant, ease: standardEase },
      }}
      aria-hidden="true"
    >
      <motion.div style={{ y: flip }}>
        <motion.div
          className={styles.card}
          style={{ height }}
          initial={reduced ? false : { y: 3 }}
          animate={{ y: 0 }}
          transition={motionTokens.spring.smooth}
        >
          <div ref={bodyRef}>
            <AnimatePresence mode="popLayout" initial={false}>
              <motion.div
                key={span.id}
                className={styles.cardBody}
                initial={{ opacity: 0 }}
                animate={{
                  opacity: 1,
                  transition: { duration: motionTokens.duration.fast, ease: enterEase },
                }}
                exit={{ opacity: 0, transition: { duration: 0.1 } }}
              >
                <p className={styles.cardHead} style={{ "--c": agent.color } as CSSProperties}>
                  <span className={styles.dot} />
                  <span className={styles.cardAgent}>{agent.name}</span>
                  {agent.model ? <span className={styles.cardModel}>{agent.model}</span> : null}
                </p>
                <p className={styles.cardLabel}>{span.label}</p>
                <p className={styles.cardMeta}>
                  {tool ? (
                    <span className={styles.cardTool}>
                      <span className={styles.mark}>{toolMark(tool)}</span>
                      {tool.name.trim() === span.label.trim() ? KIND_LABEL[span.kind] : tool.name}
                    </span>
                  ) : (
                    <span>{KIND_LABEL[span.kind]}</span>
                  )}
                  <span className={styles.sep}>{"\u00b7"}</span>
                  <span className={styles.tabular}>
                    {ended ? formatSpanTime(elapsed) : `已用 ${formatSpanTime(elapsed)}`}
                  </span>
                  {span.tokens ? (
                    <>
                      <span className={styles.sep}>{"\u00b7"}</span>
                      <span className={styles.tabular}>{formatTokens(span.tokens)} tokens</span>
                    </>
                  ) : null}
                </p>
                {failed ? (
                  <p className={styles.cardFailed}>
                    <CircleX aria-hidden="true" strokeWidth={1.75} />
                    <span>{`失败${span.detail ? `：${span.detail}` : ""}`}</span>
                  </p>
                ) : null}
                {!failed && span.detail && ended ? (
                  <p className={styles.cardNote}>
                    {span.retry ? <RotateCw aria-hidden="true" strokeWidth={1.75} /> : null}
                    <span>{span.detail}</span>
                  </p>
                ) : null}
                {handoffs.length > 0 && handoffs.length <= 2
                  ? handoffs.map((connector) => {
                      const incoming =
                        connector.targetSpan === span.id && connector.to === span.row;
                      const other = model.agents[incoming ? connector.from : connector.to];
                      const Icon = incoming ? ArrowRight : ArrowLeft;
                      return (
                        <p key={connector.id} className={styles.cardNote}>
                          <Icon aria-hidden="true" strokeWidth={1.75} />
                          <span>{`${incoming ? "来自" : "交接至"} ${other.name}${connector.handoff.label ? `：${connector.handoff.label}` : ""}`}</span>
                        </p>
                      );
                    })
                  : null}
                {handoffs.length > 2 ? (
                  <p className={styles.cardNote}>
                    <ArrowRight aria-hidden="true" strokeWidth={1.75} />
                    <span>{`此阶段包含 ${handoffs.length} 次交接`}</span>
                  </p>
                ) : null}
              </motion.div>
            </AnimatePresence>
          </div>
        </motion.div>
      </motion.div>
    </motion.div>
  );
}

const EMPTY_HANDOFFS: AgentTimelineHandoff[] = [];

/**
 * A compact timeline of one orchestrated agent run. Each row is an agent with a color dot, its name and its model,
 * the orchestrator on top. Spans on a shared axis show processing, tool calls and waiting, thin elbows show handoffs,
 * and a playhead replays the run while the header tracks elapsed time and reported tokens.
 */
export function AgentTimeline({
  run,
  title,
  autoPlay,
  speed = 1,
  speeds = [1, 2],
  live = false,
  onSpanSelect,
  onComplete,
  className,
  style,
}: AgentTimelineProps) {
  const activeRun = run;
  const sourceAgents = activeRun.agents;
  const sourceSpans = activeRun.spans;
  const sourceHandoffs = activeRun.handoffs ?? EMPTY_HANDOFFS;

  const model = useMemo<TimelineModel>(() => {
    const rowOf = new Map<string, number>();
    const placedAgents = sourceAgents.map((agent, index) => {
      rowOf.set(agent.id, index);
      return {
        ...agent,
        index,
        color:
          agent.color ??
          (index === 0 ? "var(--text-secondary)" : SERIES[(index - 1) % SERIES.length]),
      };
    });

    const placedSpans: PlacedSpan[] = [];
    sourceSpans.forEach((span, index) => {
      const row = rowOf.get(span.agentId);
      if (row === undefined) return;
      placedSpans.push({
        ...span,
        id: span.id ?? `${span.agentId}-${index}`,
        index: placedSpans.length,
        row,
        open: span.end === undefined,
        toolInfo:
          span.tool == null
            ? undefined
            : typeof span.tool === "string"
              ? { name: span.tool }
              : span.tool,
      });
    });
    placedSpans.sort((a, b) => a.start - b.start || a.row - b.row);
    placedSpans.forEach((span, index) => {
      span.index = index;
    });

    const byRow = placedAgents.map(() => [] as PlacedSpan[]);
    placedSpans.forEach((span) => byRow[span.row].push(span));

    const longestSpan = Math.max(
      0,
      ...placedSpans.map((span) => span.end ?? span.start),
      ...sourceHandoffs.map((handoff) => handoff.at),
    );
    const duration = activeRun?.duration ?? longestSpan;

    /** Connectors are inferred: a dispatch drops from the source at `at` and enters the target's next span, a result leaves the source's last span and rises into the target. */
    const connectors: Connector[] = [];
    sourceHandoffs.forEach((handoff, index) => {
      const from = rowOf.get(handoff.from);
      const to = rowOf.get(handoff.to);
      if (from === undefined || to === undefined || from === to) return;
      const at = handoff.at;
      const sourceRow = byRow[from];
      const targetRow = byRow[to];
      const up = to < from;
      const openIn = (row: PlacedSpan[]) =>
        row.find((span) => span.start <= at && (span.open || at < (span.end ?? at)));
      const lastEnding = openIn(sourceRow)
        ? undefined
        : sourceRow
            .filter(
              (span) => !span.open && (span.end ?? 0) <= at + 0.01 && (span.end ?? 0) >= at - 1.5,
            )
            .at(-1);
      const nextStart = targetRow.find((span) => span.start >= at - 0.01 && span.start <= at + 2);
      const gapOut = lastEnding ? at - (lastEnding.end ?? at) : 0;
      const gapIn = nextStart ? nextStart.start - at : 0;
      const shape: Connector["shape"] = up
        ? lastEnding && gapOut > 0.05
          ? "in"
          : "line"
        : nextStart && gapIn > 0.05
          ? "out"
          : "line";
      const color = up ? placedAgents[from].color : placedAgents[to].color;
      connectors.push({
        id: `h${index}`,
        handoff,
        from,
        to,
        at,
        shape,
        up: to < from,
        color,
        x0: shape === "in" ? (lastEnding?.end ?? at) : at,
        x1: shape === "out" ? (nextStart?.start ?? at) : at,
        sourceSpan: (shape === "in" ? lastEnding : (openIn(sourceRow) ?? lastEnding))?.id,
        targetSpan: (nextStart ?? openIn(targetRow))?.id,
      });
    });

    return {
      agents: placedAgents,
      spans: placedSpans,
      byRow,
      connectors,
      duration,
    };
  }, [sourceAgents, sourceSpans, sourceHandoffs, activeRun.duration]);

  const duration = Math.max(model.duration, 0.001);
  const startedAt = activeRun.startedAt;
  const lastEnd = useMemo(
    () => Math.max(0, ...model.spans.map((span) => span.end ?? span.start)),
    [model],
  );
  const heading = title ?? activeRun.title ?? "执行时间线";
  const shouldAutoPlay = autoPlay ?? false;
  const uid = useId();
  const hydrated = useSyncExternalStore(
    subscribeHydration,
    () => true,
    () => false,
  );
  const reducedMotion = useReducedMotion();
  const reduced = hydrated && !!reducedMotion;

  const rootRef = useRef<HTMLElement>(null);
  const scrollerRef = useRef<HTMLDivElement>(null);
  const plotRef = useRef<HTMLDivElement>(null);
  const knobRef = useRef<HTMLSpanElement>(null);
  const nowRef = useRef(shouldAutoPlay || live ? 0 : duration);
  const axisRef = useRef(live ? niceAxis(0, 0) : duration);
  const lastRender = useRef(0);
  const speedRef = useRef(speed);
  const pointer = useRef<{ id: number } | null>(null);
  const metrics = useRef({ auto: 0, manualUntil: 0, plotLeft: 0, plotWidth: 360, labels: 0 });
  const hoverTimer = useRef(0);
  const liveStart = useRef(0);
  const completed = useRef(!(shouldAutoPlay || live));
  const inView = useInView(rootRef, { amount: 0.2 });

  const [now, setNow] = useState(() => (shouldAutoPlay || live ? 0 : duration));
  const [playing, setPlaying] = useState(shouldAutoPlay && !live);
  const [interacted, setInteracted] = useState(false);
  const [playbackSpeed, setPlaybackSpeed] = useState(speed);
  const [scrubbing, setScrubbing] = useState(false);
  const [axis, setAxis] = useState(() => (live ? niceAxis(0, 0) : duration));
  const [plotWidth, setPlotWidth] = useState(360);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [focusedId, setFocusedId] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [cardSpanId, setCardSpanId] = useState<string | null>(null);
  const [scrollTick, setScrollTick] = useState(0);
  const [wasLive, setWasLive] = useState(live);

  if (wasLive !== live) {
    setWasLive(live);
    if (!live) {
      setNow(duration);
      setPlaying(false);
      setAxis(duration);
    }
  }

  const autoPlaying = reduced && shouldAutoPlay && !interacted && !live;
  const shownNow = autoPlaying ? duration : live ? now : Math.min(now, duration);
  const shownAxis = live ? axis : duration;
  const finished = !live && shownNow >= duration - 1e-6;
  const settled = (playing && !autoPlaying) || live;

  useEffect(() => {
    speedRef.current = playbackSpeed;
  }, [playbackSpeed]);

  useEffect(() => () => window.clearTimeout(hoverTimer.current), []);

  const writeClock = useCallback((next: number, force = false) => {
    nowRef.current = next;
    plotRef.current?.style.setProperty("--now", next.toFixed(3));
    const stamp = performance.now();
    if (force || stamp - lastRender.current >= 48) {
      lastRender.current = stamp;
      setNow(next);
    }
  }, []);

  const followPlayhead = useCallback((time: number) => {
    const scroller = scrollerRef.current;
    const metricsNow = metrics.current;
    if (
      !scroller ||
      scroller.scrollWidth <= scroller.clientWidth + 1 ||
      performance.now() < metricsNow.manualUntil
    )
      return;
    const x =
      metricsNow.plotLeft + (time / Math.max(axisRef.current, 0.001)) * metricsNow.plotWidth;
    const visible = scroller.clientWidth - metricsNow.labels;
    const target = clamp(
      x - metricsNow.labels - 0.62 * visible,
      0,
      scroller.scrollWidth - scroller.clientWidth,
    );
    if (target > scroller.scrollLeft + 0.5) {
      metricsNow.auto = target;
      scroller.scrollLeft = target;
    }
  }, []);

  useEffect(() => {
    if (!playing || autoPlaying || live || scrubbing || !inView) return;
    let frame = 0;
    let last = performance.now();
    const step = (stamp: number) => {
      const delta = clamp((stamp - last) / 1000, 0, 0.1);
      last = stamp;
      const next = Math.min(duration, nowRef.current + delta * speedRef.current);
      writeClock(next, next >= duration);
      followPlayhead(next);
      if (next >= duration) setPlaying(false);
      else frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [playing, autoPlaying, live, scrubbing, inView, duration, writeClock, followPlayhead]);

  useEffect(() => {
    if (!live) return;
    if (!liveStart.current) liveStart.current = Date.now();
    const started = startedAt ?? liveStart.current;
    const plot = plotRef.current;
    let frame = 0;
    let last = performance.now();
    let current = axisRef.current;
    const step = (stamp: number) => {
      const delta = clamp((stamp - last) / 1000, 0, 0.1);
      last = stamp;
      const elapsed = Math.max(0, (Date.now() - started) / 1000);
      const target = niceAxis(elapsed, lastEnd);
      if (target !== current) {
        current = target;
        setAxis(target);
      }
      const eased = reduced
        ? current
        : axisRef.current + (current - axisRef.current) * (1 - Math.exp(-(7 * delta)));
      axisRef.current = Math.abs(current - eased) < 0.005 ? current : eased;
      plot?.style.setProperty("--axis", axisRef.current.toFixed(3));
      writeClock(elapsed);
      followPlayhead(elapsed);
      frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => {
      cancelAnimationFrame(frame);
      plot?.style.removeProperty("--axis");
    };
  }, [live, startedAt, lastEnd, reduced, writeClock, followPlayhead]);

  useEffect(() => {
    if (!live) axisRef.current = duration;
  }, [live, duration]);

  useLayoutEffect(() => {
    if (settled || scrubbing) return;
    nowRef.current = shownNow;
    plotRef.current?.style.setProperty("--now", shownNow.toFixed(3));
  }, [settled, scrubbing, shownNow]);

  useEffect(() => {
    if (finished && !completed.current) {
      completed.current = true;
      onComplete?.();
    }
    if (!finished) completed.current = false;
  }, [finished, onComplete]);

  useEffect(() => {
    const plot = plotRef.current;
    const scroller = scrollerRef.current;
    if (!plot || !scroller || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      const plotBox = plot.getBoundingClientRect();
      const scrollerBox = scroller.getBoundingClientRect();
      const labels = scroller.querySelector<HTMLElement>(`.${styles.labels}`)?.offsetWidth ?? 0;
      Object.assign(metrics.current, {
        plotLeft: plotBox.left - scrollerBox.left + scroller.scrollLeft,
        plotWidth: plotBox.width,
        labels,
      });
      setPlotWidth(Math.round(plotBox.width));
    });
    observer.observe(plot);
    observer.observe(scroller);
    return () => observer.disconnect();
  }, []);

  const spansById = useMemo(() => new Map(model.spans.map((span) => [span.id, span])), [model]);

  /** Pinning a span dims everything off its handoff path: a dispatch's whole subtree, or one agent's stretch between two handoffs. */
  const trace = useMemo(() => {
    if (!selectedId) return null;
    const focus = model.spans.find((span) => span.id === selectedId);
    if (!focus) return null;
    const spans = new Set([focus.id]);
    const links = new Set<string>();
    const end = focus.end ?? Infinity;
    if (focus.row === 0) {
      model.connectors.forEach((connector) => {
        if (connector.sourceSpan !== focus.id && connector.targetSpan !== focus.id) return;
        links.add(connector.id);
        if (connector.sourceSpan) spans.add(connector.sourceSpan);
        if (connector.targetSpan) spans.add(connector.targetSpan);
      });
    } else {
      const incoming = model.connectors
        .filter((connector) => connector.to === focus.row && connector.at <= focus.start + 0.01)
        .at(-1);
      const outgoing = model.connectors.find(
        (connector) => connector.from === focus.row && connector.at >= end - 0.01,
      );
      const from = incoming?.at ?? -Infinity;
      const to = outgoing?.at ?? Infinity;
      model.byRow[focus.row].forEach((span) => {
        if (span.start >= from - 0.01 && (span.end ?? Infinity) <= to + 0.01) spans.add(span.id);
      });
      [incoming, outgoing].forEach((connector) => {
        if (!connector) return;
        links.add(connector.id);
        if (connector.sourceSpan) spans.add(connector.sourceSpan);
        if (connector.targetSpan) spans.add(connector.targetSpan);
      });
    }
    return { spans, links };
  }, [model, selectedId]);

  const started = useCallback((span: PlacedSpan) => span.start <= shownNow + 1e-6, [shownNow]);
  const cardId = hoveredId ?? focusedId ?? selectedId;
  const cardTarget = cardId ? spansById.get(cardId) : undefined;
  const cardSpan = cardTarget && started(cardTarget) ? cardTarget : undefined;
  const firstStarted = model.spans.find(started);
  const tabbableId =
    cardSpanId && spansById.get(cardSpanId) && started(spansById.get(cardSpanId) as PlacedSpan)
      ? cardSpanId
      : (firstStarted?.id ?? null);

  const [visibleAtMount] = useState(
    () =>
      new Set(
        model.connectors
          .filter((connector) => connector.at <= (shouldAutoPlay || live ? 0 : duration))
          .map((connector) => connector.id),
      ),
  );

  const hoverSpan = useCallback((id: string) => {
    window.clearTimeout(hoverTimer.current);
    setHoveredId(id);
  }, []);
  const leaveSpan = useCallback(() => {
    window.clearTimeout(hoverTimer.current);
    hoverTimer.current = window.setTimeout(() => setHoveredId(null), 80);
  }, []);
  const focusSpan = useCallback((id: string, visible: boolean) => {
    setCardSpanId(id);
    if (visible) setFocusedId(id);
  }, []);
  const blurSpan = useCallback(() => setFocusedId(null), []);
  const pickSpan = useCallback(
    (id: string) => {
      const next = selectedId === id ? null : id;
      setSelectedId(next);
      setCardSpanId(id);
      onSpanSelect?.(next ? (spansById.get(next) ?? null) : null);
    },
    [selectedId, onSpanSelect, spansById],
  );
  const unpin = () => {
    if (!selectedId) return;
    setSelectedId(null);
    onSpanSelect?.(null);
  };

  const timeFrom = (clientX: number) => {
    const box = plotRef.current?.getBoundingClientRect();
    if (!box || box.width <= 0) return nowRef.current;
    return clamp((clientX - box.left) / box.width, 0, 1) * duration;
  };

  const endScrub = (event: ReactPointerEvent) => {
    if (pointer.current?.id !== event.pointerId) return;
    pointer.current = null;
    setScrubbing(false);
    writeClock(nowRef.current, true);
    if (nowRef.current >= duration) setPlaying(false);
  };

  let shownTokens = 0;
  let totalTokens = 0;
  const working = new Set<number>();
  for (const span of model.spans) {
    if ((live || !span.open) && typeof span.tokens === "number" && span.tokens > 0) {
      totalTokens += span.tokens;
      if (live || (span.end ?? span.start) <= shownNow) shownTokens += span.tokens;
    }
    if (
      span.kind !== "waiting" &&
      span.start <= shownNow &&
      (span.open || shownNow < (span.end ?? shownNow))
    )
      working.add(span.row);
  }
  const summaryParts = [
    `${model.agents.length} 个助手`,
    formatTime(duration),
    totalTokens > 0 ? `已报告 ${formatTokens(totalTokens)} tokens` : null,
  ].filter((part): part is string => Boolean(part));
  const status = settled ? "running" : shownNow <= 0 ? "ready" : "paused";
  const liveText = finished
    ? `时间线：${summaryParts.join("，")}`
    : settled && interacted
      ? live
        ? "实时跟踪中"
        : `${playbackSpeed}x 回放中`
      : interacted && !scrubbing
        ? `已暂停于 ${formatTime(shownNow)}`
        : "";

  const tickStep = (() => {
    const steps = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
    const axis = Number.isFinite(shownAxis) && shownAxis > 0 ? shownAxis : 0.001;
    const pxPerSecond = plotWidth / Math.max(axis, 0.001);
    const minStep = Math.max(pxPerSecond > 0 ? 56 / pxPerSecond : 0, axis / 31);
    const fixed = steps.find((step) => step >= minStep);
    if (fixed !== undefined) return fixed;
    const base = 10 ** Math.floor(Math.log10(minStep));
    return ([1, 2, 5, 10].find((m) => m * base >= minStep) ?? 10) * base;
  })();
  const ticks: number[] = [];
  const axisLimit = Number.isFinite(shownAxis) && shownAxis >= 0 ? shownAxis : 0;
  for (let i = 0; i <= 32; i += 1) {
    const tick = i * tickStep;
    if (tick > axisLimit + 1e-6) break;
    ticks.push(tickStep >= 1 ? Math.round(tick) : Math.round(100 * tick) / 100);
  }
  const pxPerSecond = plotWidth / Math.max(shownAxis, 0.001);
  const drawLinks = hydrated && !reduced;
  const speedOptions = Array.from(new Set([...speeds, speed]))
    .sort((a, b) => a - b)
    .map((value) => ({ value: String(value), label: `${value}x` }));
  const rowsHeight = 6 + 44 * model.agents.length;
  const layoutKey = `${scrollTick}:${plotWidth}:${axis}`;

  return (
    <section
      ref={rootRef}
      className={[styles.root, className].filter(Boolean).join(" ")}
      style={style}
      aria-labelledby={`${uid}-title`}
      onKeyDown={(event) => {
        if (event.key === "Escape" && selectedId && !(event.target as HTMLElement).dataset?.spanId)
          unpin();
      }}
    >
      <div className={styles.inner}>
        <header className={styles.header}>
          <h3 id={`${uid}-title`} className={styles.title}>
            {heading}
          </h3>
          <div className={styles.status}>
            <p
              className={styles.layer}
              data-on={finished ? undefined : true}
              aria-hidden={finished || undefined}
            >
              <span className={styles.word}>
                <span className={styles.wordItem} data-on={status === "running" || undefined}>
                  <TextShimmer active={settled && !reduced}>{live ? "实时" : "回放中"}</TextShimmer>
                </span>
                {!live && (
                  <span className={styles.wordItem} data-on={status === "paused" || undefined}>
                    已暂停
                  </span>
                )}
                {!live && (
                  <span className={styles.wordItem} data-on={status === "ready" || undefined}>
                    待回放
                  </span>
                )}
              </span>
              <Separator />
              <span className={styles.part}>
                <Count
                  value={formatTime(shownNow)}
                  reserve={live ? undefined : formatTime(duration)}
                />
              </span>
              {shownTokens > 0 ? (
                <>
                  <Separator />
                  <span className={styles.part}>
                    <span className={styles.unit}>已报告</span>{" "}
                    <Count
                      value={formatTokens(shownTokens)}
                      reserve={live ? undefined : formatTokens(totalTokens)}
                    />{" "}
                    <span className={styles.unit}>tokens</span>
                  </span>
                </>
              ) : null}
              {working.size > 0 && settled ? (
                <span className={styles.srOnly}>{`，${working.size} 个助手运行中`}</span>
              ) : null}
            </p>
            <p
              className={styles.layer}
              data-on={finished || undefined}
              aria-hidden={finished ? undefined : true}
            >
              {summaryParts.map((part, index) => (
                <Fragment key={part}>
                  {index > 0 && <Separator />}
                  <span className={styles.part}>{part}</span>
                </Fragment>
              ))}
            </p>
          </div>
        </header>

        <div
          ref={scrollerRef}
          className={styles.scroller}
          onScroll={() => {
            const scroller = scrollerRef.current;
            if (!scroller) return;
            scroller.toggleAttribute("data-scrolled", scroller.scrollLeft > 1);
            if (Math.abs(scroller.scrollLeft - metrics.current.auto) > 2)
              metrics.current.manualUntil = performance.now() + 2500;
            if (cardSpan) setScrollTick((value) => value + 1);
          }}
        >
          <div
            className={styles.body}
            style={
              {
                "--now": shownNow,
                "--axis": shownAxis,
                "--rows-h": `${rowsHeight}px`,
                "--row": "44px",
                "--bar": "16px",
                "--pad": "6px",
                "--axis-h": "30px",
              } as CSSProperties
            }
          >
            <div className={styles.labels}>
              {model.agents.map((agent) => (
                <div
                  key={agent.id}
                  id={`${uid}-row-${agent.index}`}
                  className={styles.label}
                  style={{ "--c": agent.color } as CSSProperties}
                >
                  <span className={styles.dot} aria-hidden="true" />
                  <span className={styles.labelText}>
                    <span className={styles.name}>{agent.name}</span>
                    {agent.model && (
                      <span className={styles.model}>
                        <span className={styles.mark} aria-hidden="true">
                          {modelMark(agent)}
                        </span>
                        <span className={styles.modelName}>{agent.model}</span>
                      </span>
                    )}
                  </span>
                </div>
              ))}
            </div>
            <div className={styles.track}>
              <div
                ref={plotRef}
                className={styles.plot}
                data-path={trace ? "" : undefined}
                onKeyDown={(event) => {
                  const targetId = (event.target as HTMLElement).dataset?.spanId;
                  const span = targetId ? spansById.get(targetId) : undefined;
                  if (!span) return;
                  if (event.key === "Escape") {
                    if (selectedId) {
                      event.preventDefault();
                      unpin();
                    }
                    return;
                  }
                  const startedInRow = (row: number) => model.byRow[row].filter(started);
                  const middle = (item: PlacedSpan) =>
                    (item.start + Math.min(item.end ?? shownNow, shownNow)) / 2;
                  const row = startedInRow(span.row);
                  const index = row.findIndex((item) => item.id === span.id);
                  let next: PlacedSpan | undefined;
                  if (event.key === "ArrowRight") next = row[index + 1];
                  else if (event.key === "ArrowLeft") next = row[index - 1];
                  else if (event.key === "Home") next = row[0];
                  else if (event.key === "End") next = row.at(-1);
                  else {
                    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
                    const direction = event.key === "ArrowDown" ? 1 : -1;
                    for (
                      let r = span.row + direction;
                      r >= 0 && r < model.agents.length && !next;
                      r += direction
                    ) {
                      next = startedInRow(r).reduce<PlacedSpan | undefined>(
                        (best, item) =>
                          !best ||
                          Math.abs(middle(item) - middle(span)) <
                            Math.abs(middle(best) - middle(span))
                            ? item
                            : best,
                        undefined,
                      );
                    }
                  }
                  event.preventDefault();
                  if (!next) return;
                  setCardSpanId(next.id);
                  plotRef.current
                    ?.querySelector<HTMLElement>(`[data-span-id="${CSS.escape(next.id)}"]`)
                    ?.focus();
                }}
                onClick={(event) => {
                  const target = event.target as HTMLElement;
                  if (!target.closest("button") && !target.closest(`.${styles.axis}`)) unpin();
                }}
              >
                <div className={styles.grid} aria-hidden="true">
                  {ticks.map((tick) => (
                    <span
                      key={tick}
                      className={styles.gridline}
                      style={{ left: `calc(${timeOffset(tick)})` }}
                    />
                  ))}
                </div>
                <div className={styles.links} aria-hidden="true">
                  {model.connectors
                    .filter((connector) => connector.at <= shownNow + 1e-6)
                    .map((connector) => {
                      let top: number;
                      let bottom: number;
                      if (connector.shape === "out") {
                        [top, bottom] = connector.up
                          ? [rowCenter(connector.to) - 0.75, rowCenter(connector.from) - 8]
                          : [rowCenter(connector.from) + 8, rowCenter(connector.to) + 0.75];
                      } else if (connector.shape === "in") {
                        [top, bottom] = connector.up
                          ? [rowCenter(connector.to) + 8, rowCenter(connector.from) + 0.75]
                          : [rowCenter(connector.from) - 0.75, rowCenter(connector.to) - 8];
                      } else {
                        [top, bottom] = connector.up
                          ? [rowCenter(connector.to) + 8, rowCenter(connector.from) - 8]
                          : [rowCenter(connector.from) + 8, rowCenter(connector.to) - 8];
                      }
                      const inset = 0.75 * (connector.shape === "in" ? 0 : 1);
                      return (
                        <span
                          key={connector.id}
                          className={styles.link}
                          data-shape={connector.shape}
                          data-dir={connector.up ? "up" : "down"}
                          data-draw={
                            (drawLinks &&
                              (interacted || live || !visibleAtMount.has(connector.id))) ||
                            undefined
                          }
                          data-hot={trace?.links.has(connector.id) || undefined}
                          style={
                            {
                              "--c": connector.color,
                              top,
                              height: Math.max(0, bottom - top),
                              left: `calc(${timeOffset(connector.x0)} - ${inset}px)`,
                              width:
                                connector.shape === "line"
                                  ? 1.5
                                  : `calc(${timeOffset(connector.x1 - connector.x0)} + 0.75px)`,
                            } as CSSProperties
                          }
                        />
                      );
                    })}
                </div>
                {model.agents.map((agent) => (
                  <div
                    key={agent.id}
                    role="group"
                    aria-labelledby={`${uid}-row-${agent.index}`}
                    className={styles.row}
                    style={{ "--c": agent.color, top: 6 + 44 * agent.index } as CSSProperties}
                  >
                    {model.byRow[agent.index].filter(started).map((span) => {
                      const state: "active" | "done" = span.open
                        ? live
                          ? "active"
                          : "done"
                        : shownNow < (span.end ?? shownNow)
                          ? "active"
                          : "done";
                      return (
                        <SpanButton
                          key={span.id}
                          span={span}
                          agentName={agent.name}
                          state={state}
                          dim={!!trace && !trace.spans.has(span.id)}
                          pinned={selectedId === span.id}
                          tabbable={tabbableId === span.id}
                          showIcon={
                            !span.open &&
                            ((span.end ?? span.start) - span.start) * pxPerSecond >= 15
                          }
                          onHover={hoverSpan}
                          onLeave={leaveSpan}
                          onFocusSpan={focusSpan}
                          onBlurSpan={blurSpan}
                          onPick={pickSpan}
                        />
                      );
                    })}
                  </div>
                ))}
                <div className={styles.ports} aria-hidden="true">
                  {model.connectors
                    .filter((connector) => connector.at <= shownNow + 1e-6)
                    .map((connector) => {
                      const row = connector.shape === "in" ? connector.to : connector.from;
                      const top =
                        connector.shape === "in"
                          ? connector.up
                            ? rowCenter(row) + 8
                            : rowCenter(row) - 8
                          : connector.up
                            ? rowCenter(row) - 8
                            : rowCenter(row) + 8;
                      return (
                        <span
                          key={connector.id}
                          className={styles.port}
                          data-draw={
                            (drawLinks &&
                              (interacted || live || !visibleAtMount.has(connector.id))) ||
                            undefined
                          }
                          data-hot={trace?.links.has(connector.id) || undefined}
                          style={
                            {
                              "--c": connector.color,
                              top,
                              left: `calc(${timeOffset(connector.at)})`,
                              "--delay": connector.shape === "in" ? "260ms" : "0ms",
                            } as CSSProperties
                          }
                        />
                      );
                    })}
                </div>
                <div
                  className={styles.playhead}
                  data-settled={(finished && !scrubbing) || undefined}
                  aria-hidden="true"
                />
                <div
                  className={styles.axis}
                  data-live={live || undefined}
                  onPointerDown={(event) => {
                    if (live || event.button !== 0) return;
                    event.preventDefault();
                    event.currentTarget.setPointerCapture(event.pointerId);
                    knobRef.current?.focus({ preventScroll: true });
                    pointer.current = { id: event.pointerId };
                    setInteracted(true);
                    setScrubbing(true);
                    if (autoPlaying) setPlaying(false);
                    writeClock(timeFrom(event.clientX), true);
                  }}
                  onPointerMove={(event) => {
                    if (pointer.current?.id !== event.pointerId) return;
                    writeClock(timeFrom(event.clientX));
                  }}
                  onPointerUp={endScrub}
                  onPointerCancel={endScrub}
                >
                  {ticks.map((tick) => (
                    <span
                      key={tick}
                      className={styles.tick}
                      style={{ left: `calc(${timeOffset(tick)})` }}
                      aria-hidden="true"
                    >
                      {tick < 60
                        ? `${tick}s`
                        : (() => {
                            const minutes = Math.floor(tick / 60);
                            const rest = Math.round(tick % 60);
                            return rest ? `${minutes}m ${rest}s` : `${minutes}m`;
                          })()}
                    </span>
                  ))}
                  <span
                    ref={knobRef}
                    className={styles.knob}
                    data-active={scrubbing || undefined}
                    role="slider"
                    tabIndex={live ? -1 : 0}
                    aria-label="执行时间"
                    aria-valuemin={0}
                    aria-valuemax={Number(Math.max(duration, shownNow).toFixed(3))}
                    aria-valuenow={Number(shownNow.toFixed(3))}
                    aria-valuetext={`当前 ${formatTime(shownNow)}，共 ${formatTime(live ? Math.max(duration, shownNow) : duration)}`}
                    aria-disabled={live || undefined}
                    onKeyDown={(event) => {
                      if (live) return;
                      const step = event.shiftKey ? 5 : 0.5;
                      const from = autoPlaying ? duration : nowRef.current;
                      const next =
                        event.key === "ArrowRight" || event.key === "ArrowUp"
                          ? from + step
                          : event.key === "ArrowLeft" || event.key === "ArrowDown"
                            ? from - step
                            : event.key === "PageUp"
                              ? from + 5
                              : event.key === "PageDown"
                                ? from - 5
                                : event.key === "Home"
                                  ? 0
                                  : event.key === "End"
                                    ? duration
                                    : null;
                      if (next === null) return;
                      event.preventDefault();
                      setInteracted(true);
                      if (autoPlaying) setPlaying(false);
                      writeClock(clamp(next, 0, duration), true);
                    }}
                  />
                </div>
              </div>
            </div>
          </div>
        </div>

        <footer className={styles.footer}>
          {!live && (
            <div className={styles.controls}>
              <Button
                variant="secondary"
                size="sm"
                className={styles.iconButton}
                aria-label={settled ? "暂停" : finished || autoPlaying ? "回放" : "播放"}
                onClick={() => {
                  setInteracted(true);
                  if (settled && !live) {
                    writeClock(nowRef.current, true);
                    setPlaying(false);
                    return;
                  }
                  if (finished || autoPlaying) {
                    writeClock(0, true);
                    unpin();
                    setHoveredId(null);
                    metrics.current.manualUntil = 0;
                    scrollerRef.current?.scrollTo({
                      left: 0,
                      behavior: reduced ? "auto" : "smooth",
                    });
                  }
                  setPlaying(true);
                }}
              >
                <PlayGlyph playing={settled} />
              </Button>
              <Button
                variant="ghost"
                size="sm"
                className={styles.iconButton}
                aria-label="从头回放"
                onClick={() => {
                  setInteracted(true);
                  writeClock(0, true);
                  unpin();
                  setHoveredId(null);
                  metrics.current.manualUntil = 0;
                  scrollerRef.current?.scrollTo({ left: 0, behavior: reduced ? "auto" : "smooth" });
                  setPlaying(true);
                }}
              >
                <RotateCcw aria-hidden="true" strokeWidth={1.75} />
              </Button>
              {speedOptions.length > 1 && (
                <SegmentedControl
                  label="回放速度"
                  options={speedOptions}
                  value={String(playbackSpeed)}
                  onValueChange={(next) => setPlaybackSpeed(Number(next))}
                />
              )}
            </div>
          )}
          <ul className={styles.legend} aria-label="图例">
            <li>
              <span className={styles.swatch} data-kind="thinking" aria-hidden="true" />
              处理
            </li>
            <li>
              <span className={styles.swatch} data-kind="tool" aria-hidden="true" />
              工具
            </li>
            <li>
              <span className={styles.swatch} data-kind="waiting" aria-hidden="true" />
              等待
            </li>
            {model.connectors.length > 0 && (
              <li>
                <CornerDownRight
                  className={styles.legendIcon}
                  aria-hidden="true"
                  strokeWidth={1.75}
                />
                交接
              </li>
            )}
            {model.spans.some((span) => span.status === "failed") && (
              <li>
                <CircleX className={styles.legendFailed} aria-hidden="true" strokeWidth={1.75} />
                失败
              </li>
            )}
          </ul>
        </footer>
      </div>
      <AnimatePresence>
        {cardSpan && (
          <SpanCard
            key="card"
            span={cardSpan}
            model={model}
            now={shownNow}
            layoutKey={layoutKey}
            reduced={reduced}
            rootRef={rootRef}
            plotRef={plotRef}
            axisRef={axisRef}
          />
        )}
      </AnimatePresence>
      <p className={styles.srOnly} aria-live="polite">
        {liveText}
      </p>
    </section>
  );
}

export default AgentTimeline;
