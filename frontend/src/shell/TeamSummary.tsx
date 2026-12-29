import type { ResearchContext, TeamMeter } from "@/api";
import { durationLabel, type teamTiming } from "./runTrace";

const status = {
  completed: "已完成",
  failed: "失败",
  timeout: "超时",
  unverified: "未通过核验",
  empty: "未找到依据",
};
const strategy = { parallel: "并行核对", dependent: "先找依据再复核", single: "单助手" };
const reason = {
  simple: "问题无需分工",
  budget: "预算不足",
  timeout: "超时",
  steering: "收到追加要求",
  unavailable: "助手不可用",
  stale: "依据已过期",
};

function budget({ limits, calls, tools, tokens, elapsed_ms, stop }: TeamMeter) {
  return [
    `调用 ${calls}/${limits.calls}`,
    `工具 ${tools}/${limits.tools}`,
    `${(elapsed_ms / 1000).toFixed(1)}/${limits.seconds} 秒`,
    tokens == null ? "用量未返回" : `${tokens.toLocaleString()} tokens`,
    stop && reason[stop],
  ]
    .filter(Boolean)
    .join(" · ");
}

interface Props {
  team: NonNullable<ResearchContext["team"]>;
  className: string;
  compact?: boolean;
  timing?: ReturnType<typeof teamTiming>;
  receipt?: boolean;
  previous?: boolean;
}

export function TeamSummary({ team, className, compact, timing, receipt, previous }: Props) {
  const { fallback, branches, conflicts, duplicates, turn_budget } = team;
  const partial = team.evidence_scout !== "completed" || team.claim_reviewer !== "completed";
  if (compact && !partial && !fallback && !conflicts?.length && !turn_budget?.stop) return null;
  return (
    <div className={className} data-partial={(partial && fallback !== "simple") || undefined}>
      <span>
        {team.strategy ? strategy[team.strategy] : "协作核对"}
        {fallback && `（${reason[fallback]}）`}
        {!branches &&
          ` · 找依据 ${status[team.evidence_scout]} · 查局限 ${status[team.claim_reviewer]}`}
      </span>
      <span>
        {previous && "接续前"}登记 {team.registered} 条依据
        {duplicates != null && ` · 重复 ${duplicates} 条`}
      </span>
      {!!conflicts?.length && (
        <span>
          冲突待核 {conflicts.map((pair) => pair.map((id) => `[E${id}]`).join(" ↔ ")).join("、")}
        </span>
      )}
      {!compact && turn_budget && <span>整轮 · {budget(turn_budget)}</span>}
      {branches?.map(({ role, status: result, meter }) => (
        <span key={role}>
          {role === "evidence_scout" ? "找依据" : "查局限"}{" "}
          {fallback && !meter.calls && !meter.tools && result === "empty"
            ? "未派发"
            : status[result]}
          {!compact && ` · ${budget(meter)}`}
        </span>
      ))}
      {!branches && receipt && (
        <span>
          助手回执 · {team.calls} 次调用 ·{" "}
          {team.tokens == null ? "用量未返回" : `${team.tokens.toLocaleString()} tokens`}
        </span>
      )}
      {timing && !branches && (
        <span>
          并行用时 {durationLabel(timing.elapsed)} · 分支合计 {durationLabel(timing.combined)}
        </span>
      )}
    </div>
  );
}
