import type {
  AgentTimelineAgent,
  AgentTimelineHandoff,
  AgentTimelineKind,
  AgentTimelineRun,
  AgentTimelineSpan,
} from "@/components/arc/agent-timeline/agent-timeline";
import type { TimelineStep } from "./timelineModel";

const MAIN_ID = "main";
const SERIES = [
  "var(--series-2)",
  "var(--series-3)",
  "var(--series-4)",
  "var(--series-1)",
] as const;
const FAILED = new Set<string>(["failed", "disconnected", "interrupted"]);
const ABNORMAL = new Set<string>([...FAILED, "cancelled"]);

type Timed = { step: TimelineStep; startMs: number; endMs: number | null; open: boolean };
type BranchRange = { startMs: number; endMs: number; open: boolean };
const isNonNeg = (v: number | null): v is number =>
  typeof v === "number" && Number.isFinite(v) && v >= 0;
const toKind = (k: TimelineStep["kind"]): AgentTimelineKind =>
  k === "tool" || k === "retrieval" ? "tool" : k === "approval" ? "waiting" : "thinking";

function nearestAgent(parents: readonly string[], ids: ReadonlySet<string>): string {
  for (let i = parents.length - 1; i >= 0; i -= 1) if (ids.has(parents[i])) return parents[i];
  return MAIN_ID;
}

function toSpan({ step, startMs, endMs, open }: Timed, agentId: string): AgentTimelineSpan {
  const kind = toKind(step.kind);
  const detail = step.reasonLabel?.trim() || step.statusLabel.trim() || undefined;
  const span: AgentTimelineSpan = {
    id: step.id,
    agentId,
    kind,
    start: startMs / 1000,
    label: step.label,
  };
  if (!open && endMs !== null) span.end = endMs / 1000;
  if (detail) span.detail = detail;
  if (kind === "tool" && step.label) span.tool = step.label;
  if (
    step.kind === "model" &&
    step.tokens !== null &&
    Number.isSafeInteger(step.tokens) &&
    step.tokens >= 0
  )
    span.tokens = step.tokens;
  if (FAILED.has(step.status)) span.status = "failed";
  return span;
}

function buildMainWaits(
  branches: readonly BranchRange[],
  busy: readonly [number, number][],
): AgentTimelineSpan[] {
  let waits: BranchRange[] = [];
  for (const b of [...branches].sort((a, c) => a.startMs - c.startMs)) {
    if (!b.open && b.endMs <= b.startMs) continue;
    const prev = waits[waits.length - 1];
    if (prev && b.startMs <= prev.endMs) {
      if (b.endMs > prev.endMs) {
        prev.endMs = b.endMs;
        prev.open = b.open;
      } else if (b.endMs === prev.endMs) {
        prev.open ||= b.open;
      }
    } else waits.push({ ...b });
  }
  for (const [bs, be] of busy) {
    if (be <= bs) continue;
    const next: BranchRange[] = [];
    for (const w of waits) {
      if (
        w.endMs === w.startMs ? be <= w.startMs || bs > w.startMs : be <= w.startMs || bs >= w.endMs
      ) {
        next.push(w);
        continue;
      }
      if (bs > w.startMs) next.push({ startMs: w.startMs, endMs: bs, open: false });
      if (be < w.endMs) next.push({ startMs: be, endMs: w.endMs, open: w.open });
    }
    waits = next;
  }
  return waits.map((w): AgentTimelineSpan => ({
    agentId: MAIN_ID,
    kind: "waiting",
    start: w.startMs / 1000,
    ...(w.open ? {} : { end: w.endMs / 1000 }),
    label: "等待协作",
  }));
}

export function timelineRun(
  steps: readonly TimelineStep[],
  duration: number | null,
  live: boolean,
): AgentTimelineRun | null {
  const isSafeMs = (v: number | null): v is number => isNonNeg(v) && v <= Number.MAX_SAFE_INTEGER;
  if (duration !== null && !isSafeMs(duration)) return null;
  const agentMap = new Map<string, TimelineStep>();
  const timed: Timed[] = [];
  let maxEndMs = 0;
  let hasOpen = false;
  for (const step of steps) {
    if (step.kind === "agent") agentMap.set(step.id, step);
    if (step.status === "skipped") continue;
    if (!isSafeMs(step.start)) continue;
    const open = live && step.status === "running";
    if (open ? step.duration !== null && !isSafeMs(step.duration) : !isSafeMs(step.duration))
      continue;
    const endMs = step.duration !== null ? step.start + step.duration : null;
    if (endMs !== null && !isSafeMs(endMs)) continue;
    const reachMs = endMs ?? step.start;
    if (reachMs > maxEndMs) maxEndMs = reachMs;
    if (open) hasOpen = true;
    timed.push({ step, startMs: step.start, endMs, open });
  }
  const totalMs = Math.max(duration ?? 0, maxEndMs);
  if (timed.length === 0 || (totalMs <= 0 && !hasOpen)) return null;

  const parentIds = new Set(timed.flatMap((t) => t.step.parents));
  const agentIds = new Set(agentMap.keys());
  const timedAgents = new Map<string, Timed>();
  const laneStart = new Map<string, number>();
  const mainBusy: [number, number][] = [];
  const spans: AgentTimelineSpan[] = [];
  for (const item of timed) {
    if (item.step.kind === "agent") {
      timedAgents.set(item.step.id, item);
      continue;
    }
    if (item.step.kind !== "model" && parentIds.has(item.step.id)) continue;
    const lane = nearestAgent(item.step.parents, agentIds);
    spans.push(toSpan(item, lane));
    if (lane === MAIN_ID)
      mainBusy.push([item.startMs, item.open ? totalMs : (item.endMs ?? item.startMs)]);
    const prev = laneStart.get(lane);
    if (prev === undefined || item.startMs < prev) laneStart.set(lane, item.startMs);
  }
  for (const [id, item] of timedAgents)
    if (!laneStart.has(id)) {
      spans.push(toSpan(item, id));
      laneStart.set(id, item.startMs);
    }
  if (spans.length === 0) return null;

  const startOf = (id: string) => timedAgents.get(id)?.startMs ?? laneStart.get(id) ?? 0;
  const endOf = (id: string) => {
    const item = timedAgents.get(id);
    return item && !item.open && item.endMs !== null ? item.endMs : Infinity;
  };
  const compareAgents = (a: string, b: string) => {
    const ea = endOf(a);
    const eb = endOf(b);
    return ea !== eb ? (ea < eb ? -1 : 1) : startOf(a) - startOf(b);
  };
  const activeSet = new Set([...agentMap.keys()].filter((id) => laneStart.has(id)));
  const children = new Map<string, string[]>();
  for (const id of activeSet) {
    const parents = (agentMap.get(id)?.parents ?? []).filter((p) => p !== id);
    const parent = nearestAgent(parents, activeSet);
    const list = children.get(parent);
    if (list) list.push(id);
    else children.set(parent, [id]);
  }
  const activeIds: string[] = [];
  const seen = new Set<string>();
  const visit = (parent: string) => {
    for (const id of (children.get(parent) ?? []).sort(compareAgents)) {
      if (seen.has(id)) continue;
      seen.add(id);
      activeIds.push(id);
      visit(id);
    }
  };
  visit(MAIN_ID);
  for (const id of [...activeSet].sort(compareAgents)) {
    if (seen.has(id)) continue;
    seen.add(id);
    activeIds.push(id);
    visit(id);
  }
  const agents: AgentTimelineAgent[] = [
    { id: MAIN_ID, name: "主助手" },
    ...activeIds.map((id, i) => ({
      id,
      name: agentMap.get(id)?.label ?? id,
      color: SERIES[i % SERIES.length],
    })),
  ];
  const handoffs: AgentTimelineHandoff[] = [];
  const mainBranches: BranchRange[] = [];
  for (const id of activeIds) {
    const item = timedAgents.get(id);
    if (!item) continue;
    const parent = nearestAgent(item.step.parents, activeSet);
    handoffs.push({ from: parent, to: id, at: item.startMs / 1000, label: "开始协作" });
    if (!item.open && item.endMs !== null) {
      const label =
        ABNORMAL.has(item.step.status) && item.step.statusLabel.trim()
          ? item.step.statusLabel.trim()
          : "结束协作";
      handoffs.push({ from: id, to: parent, at: item.endMs / 1000, label });
    }
    if (parent === MAIN_ID) {
      const endMs = item.open ? totalMs : (item.endMs ?? item.startMs);
      if (item.open || endMs > item.startMs)
        mainBranches.push({ startMs: item.startMs, endMs, open: item.open });
    }
  }
  spans.push(...buildMainWaits(mainBranches, mainBusy));
  spans.sort((a, b) => a.start - b.start);
  handoffs.sort((a, b) => a.at - b.at);
  return { agents, spans, ...(handoffs.length ? { handoffs } : {}), duration: totalMs / 1000 };
}
