import type { RunDetail, RunNode } from "@/api";

interface Usage {
  calls: number;
  pending: number;
  reported: number;
  tokens: number | null;
}

function empty(): Usage {
  return { calls: 0, pending: 0, reported: 0, tokens: null };
}

function add(usage: Usage, node: RunNode, live: boolean) {
  usage.calls++;
  if (live && node.status === "running") usage.pending++;
  // 显式零值有效。没有返回用量时，调用仍计入次数。
  const n = node.tokens;
  if (n !== null && Number.isSafeInteger(n) && n >= 0 && n <= 10 ** 10) {
    usage.tokens = (usage.tokens ?? 0) + n;
    usage.reported++;
  }
}

/** 一次追踪对应一次请求。断点回执可能带入先前的助手和记忆用量，不与当前节点相加。 */
export function runUsage(detail: RunDetail) {
  const nodes = new Map(detail.nodes.map((node) => [node.node_id, node]));
  const total = empty(),
    main = empty(),
    helpers = empty(),
    unknown = empty();
  const history = empty(),
    rewrite = empty();
  const live = detail.status === "running";
  function owner(node: RunNode) {
    let id = node.parent_id;
    const seen = new Set<string>();
    while (id && id !== detail.run_id) {
      const parent = nodes.get(id);
      if (!parent || seen.has(id)) return unknown;
      if (parent.kind === "agent") return helpers;
      seen.add(id);
      id = parent.parent_id;
    }
    return main;
  }
  for (const node of nodes.values()) {
    if (node.kind !== "model" || node.status === "skipped") continue;
    const branch = owner(node);
    add(total, node, live);
    add(branch, node, live);
    if (branch === main && node.name === "history") add(history, node, live);
    if (branch === main && node.name === "rewrite") add(rewrite, node, live);
  }
  if (!total.calls) return;
  const partial =
    detail.truncated || detail.reason === "local_snapshot" || detail.reason === "stop_unconfirmed";
  return { total, main, helpers, unknown, history, rewrite, partial, live };
}

export function tokenLabel(usage: Usage) {
  if (usage.tokens === null) return usage.pending ? "等待用量" : "用量未返回";
  const amount = usage.tokens.toLocaleString("zh-CN") + "\u00a0tokens";
  return usage.reported === usage.calls ? amount : "已返回 " + amount;
}

export function usageLabel(usage: NonNullable<ReturnType<typeof runUsage>>, resumed: boolean) {
  const scope = resumed ? "本次接续" : "本次";
  const qualifier = usage.partial ? "仅记录" : usage.live ? "已记录" : "";
  return `${scope}${qualifier} ${usage.total.calls} 次模型调用 · ${tokenLabel(usage.total)}`;
}
