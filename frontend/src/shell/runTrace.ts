import type { CitationAudit, ResearchRun, RunDetail, RunNode, RunStatus, TraceEvent } from "@/api";
import type { ToolCallData, ToolCallStatus } from "@/components/arc/tool-call/tool-call";

export type TimedCall = ToolCallData & { observedAt?: number };

export function mergeTrace(current: RunDetail | undefined, event: TraceEvent): RunDetail {
  const { run, node } = event;
  const nodes = current?.run_id === run.run_id ? [...current.nodes] : [];
  const index = nodes.findIndex((item) => item.node_id === node.node_id);
  if (index === -1) nodes.push(node);
  else nodes[index] = node;
  return { ...run, nodes };
}

const kinds: Record<RunNode["kind"], string> = {
  run: "研究过程",
  prepare: "准备上下文",
  model: "模型生成",
  tool: "工具调用",
  approval: "审批",
  compression: "压缩上下文",
  verification: "核查依据",
  retrieval: "检索文献",
  save: "保存回答",
  agent: "协作助手",
};
const names = new Map(
  Object.entries({
    propose_studio: "预演 PDF 改动",
    read_annotations: "读取文件标记",
    reading_context: "读取阅读上下文",
    active_file: "核对活动文件",
    studio_preview: "生成预演",
    list_files: "查看目录",
    search_project: "检索文献",
    read_file: "精读段落",
    run_python: "运行 Python",
    write_note: "写入笔记",
    history: "筛选历史",
    rewrite: "改写检索词",
    evidence_scout: "找依据",
    claim_reviewer: "查局限",
  }),
);
const reasons = new Map(
  Object.entries({
    provider_timeout: "模型响应超时",
    provider_rejected: "模型服务拒绝请求",
    provider_unavailable: "模型服务不可用",
    invalid_request: "请求无效",
    stream_error: "回答流中断",
    tool_error: "工具执行失败",
    no_annotations: "暂无标记，请先圈选需要讨论的位置",
    studio_conflict: "原件、图层或审批版本已变化，未采纳",
    studio_invalid: "无法核对这次改动，未采纳",
    studio_ambiguous: "目标不够明确，请指出具体页码或标记",
    studio_unsafe: "无法安全展示全部差异，未采纳",
    studio_failed: "未能生成预演，未采纳",
    studio_revoked: "收到追加要求，旧预演已撤销",
    studio_busy: "当前文件正在编辑，请稍后重试",
    invalid_path: "请使用不含路径的笔记文件名",
    sandbox_unavailable: "离线容器未就绪，请检查 Docker 与本地镜像",
    sandbox_busy: "两项计算均在运行，稍后再试",
    invalid_input: "代码或输入数据不合要求",
    execution_failed: "计算未成功，请检查程序",
    timeout: "计算超时",
    over_limit: "超出执行上限",
    user_rejected: "未获批准",
    approval_revoked: "审批已撤销，未执行",
    steering_cancelled: "因中途纠偏已撤销，未执行",
    no_change: "未产生改动",
    unverified: "未能核实依据",
    insufficient_evidence: "模型判断证据不足",
    no_evidence: "未找到可引用的依据",
    empty_answer: "模型未返回正文",
    missing_citation: "已有证据，回答未引用",
    unknown_citation: "出现未登记的引用编号",
    missing_locator: "引用缺少原文位置",
    missing_inline: "部分引用未在正文标注",
    restart: "服务已重启，计时截至最后快照",
    missing_end: "未收到步骤结束记录",
    producer_cancelled: "生成任务中断",
    local_snapshot: "本机最后快照，服务端终态未知",
    stop_unconfirmed: "已请求停止，尚未收到回执",
    cancelled: "用户停止",
    disconnected: "连接中断",
  }),
);
export const statusLabels: Record<RunStatus, string> = {
  running: "进行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已停止",
  disconnected: "连接中断",
  interrupted: "意外中断",
  paused: "已暂停",
  rejected: "已拒绝",
  skipped: "已跳过",
};

export function explainStatus(status: RunStatus, reason: string | null) {
  const extra = reason && reasons.get(reason);
  const label = Object.hasOwn(statusLabels, status) ? statusLabels[status] : "状态未知";
  return extra && extra !== label ? label + " · " + extra : label;
}

function labelOf(node: RunNode) {
  const name = names.get(node.name);
  if (node.kind === "approval" && name) return "审批 · " + name;
  return name ?? kinds[node.kind] ?? "研究步骤";
}

export interface RunStep {
  id: string;
  parents: string[];
  label: string;
  kind: RunNode["kind"];
  status: RunStatus;
  reason: string | null;
  start: number | null;
  duration: number | null;
  tokens: number | null;
  citationSummary?: string;
  quantitySummary?: string;
}

function quantitiesOf(audit: CitationAudit) {
  if (!audit.quantities) return;
  const { checked, missing, sources } = audit.quantities;
  if (
    !Number.isSafeInteger(checked) ||
    checked <= 0 ||
    checked > 64 ||
    !Number.isSafeInteger(missing) ||
    missing < 0 ||
    missing > checked
  )
    return;
  const known =
    missing > 0 &&
    Array.isArray(sources) &&
    sources.length <= 4 &&
    sources.every((n) => Number.isSafeInteger(n) && n > 0 && n <= audit.registered);
  return { checked, missing, sources: known ? [...new Set(sources)] : [] };
}

// 展示与导出共用同一个白名单，不带出未知字段、模型给的字符串或文件标识。
function citationsOf(node: RunNode, mode: ResearchRun["mode"]): CitationAudit | undefined {
  if (node.kind !== "verification" || !node.citations) return;
  const { registered, cited, inline, unknown, retained, locators } = node.citations;
  const counts = { registered, cited, inline, unknown, retained, locators };
  if (!Object.values(counts).every((n) => Number.isSafeInteger(n) && n >= 0)) return;
  const ids = (items: number[]) =>
    Array.isArray(items)
      ? items.filter((n) => Number.isSafeInteger(n) && n > 0 && n <= registered).slice(0, 4)
      : [];
  const quantities =
    mode === "agent" && node.status === "completed" ? quantitiesOf(node.citations) : undefined;
  return {
    ...counts,
    ...(quantities && { quantities }),
    evidence_scout: ids(node.citations.evidence_scout),
    claim_reviewer: ids(node.citations.claim_reviewer),
    team_retained: ids(node.citations.team_retained),
  };
}

function citationSummary(check?: CitationAudit) {
  if (!check) return;
  const ids = (numbers: number[]) => numbers.map((n) => "E" + n).join("、");
  return [
    "登记 " + check.registered,
    "引用 " + check.cited,
    "正文标注 " + check.inline,
    check.unknown && "未知编号 " + check.unknown,
    "保留 " + check.retained,
    "定位 " + check.locators + " 处",
    check.evidence_scout.length && "找依据 " + ids(check.evidence_scout),
    check.claim_reviewer.length && "查局限 " + ids(check.claim_reviewer),
    check.team_retained.length && "采纳助手证据 " + ids(check.team_retained),
  ]
    .filter(Boolean)
    .join(" · ");
}

function quantitySummary(check: CitationAudit["quantities"]) {
  if (!check) return;
  const { checked, missing, sources } = check;
  const related = sources.length
    ? "（相关引文 " + sources.map((n) => "E" + n).join("、") + "）"
    : "";
  const result = missing ? "所引摘录中未找到 " + missing + " 个" + related : "均在所引摘录中找到";
  return "逐句核对 " + checked + " 个数值，" + result + "。数值相同不能证明说法正确。";
}

export function elapsed(row: ResearchRun | RunNode, now: number | null): number | null {
  const dur =
    typeof row.duration_ms === "number" && Number.isFinite(row.duration_ms) && row.duration_ms >= 0
      ? row.duration_ms
      : null;
  if (row.status === "running" && now !== null && Number.isFinite(now)) {
    const start = Date.parse(row.started_at);
    if (Number.isFinite(start)) return Math.max(dur ?? 0, now - start, 0);
  }
  return dur;
}

function offset(run: ResearchRun, node: RunNode) {
  const delta = Date.parse(node.started_at) - Date.parse(run.started_at);
  return Number.isFinite(delta) ? Math.max(0, delta) : null;
}

export function localSnapshot(detail: RunDetail, stopped: boolean): RunDetail {
  // 服务不可达时冻结最后一帧，保留真实已完成步骤，不推断服务端是否仍在工作。
  const reason = stopped ? "stop_unconfirmed" : "local_snapshot";
  return {
    ...detail,
    status: "interrupted",
    reason,
    nodes: detail.nodes.map((node) => {
      if (node.status !== "running") return node;
      const start = offset(detail, node);
      const duration = start === null ? 0 : detail.duration_ms - start;
      return {
        ...node,
        status: "interrupted",
        reason,
        duration_ms: Math.max(node.duration_ms, duration),
      };
    }),
  };
}

function settled(detail: RunDetail, node: RunNode): RunNode {
  // 断流或旧快照可能只有整轮的回执。不能继续计时，也不能虚构子步骤成功。
  if (node.status !== "running" || detail.status === "running") return node;
  return {
    ...node,
    status: "interrupted",
    reason: detail.reason === "restart" ? "restart" : "missing_end",
  };
}

export function recordedSteps(detail: RunDetail, now: number | null): RunStep[] {
  const nodes = detail.nodes.filter((node) => node.kind !== "run").map((n) => settled(detail, n));
  const byId = new Map(nodes.map((node) => [node.node_id, node]));
  return nodes.map((node) => {
    const citations = citationsOf(node, detail.mode);
    const parents: string[] = [];
    let parent = node.parent_id;
    while (parent && byId.has(parent) && parent !== node.node_id && !parents.includes(parent)) {
      parents.unshift(parent);
      parent = byId.get(parent)?.parent_id ?? null;
    }
    return {
      id: node.node_id,
      parents,
      label: labelOf(node),
      kind: node.kind,
      status: node.status,
      reason: node.reason,
      start: offset(detail, node),
      duration: elapsed(node, detail.status === "running" ? now : null),
      tokens: node.tokens,
      citationSummary: citationSummary(citations),
      quantitySummary: quantitySummary(citations?.quantities),
    };
  });
}

const legacyStatus: Record<ToolCallStatus, RunStatus> = {
  running: "running",
  approval: "running",
  success: "completed",
  denied: "rejected",
  error: "failed",
};

// 旧事件只有工具结果可能携带耗时，不拼接或推断它们在整轮里的开始时间。
export function observedSteps(calls: TimedCall[], now: number | null): RunStep[] {
  return calls.map((call) => {
    const status = legacyStatus[call.status];
    const started = call.observedAt;
    return {
      id: call.id,
      parents: [],
      label: typeof call.tool === "string" ? call.title : call.tool.name,
      kind: call.status === "approval" ? "approval" : "tool",
      status,
      reason: null,
      start: null,
      duration:
        status === "running" && started !== undefined && now !== null
          ? Math.max(0, now - started)
          : (call.durationMs ?? null),
      tokens: null,
    };
  });
}

export function durationLabel(ms: number) {
  if (ms < 1000) return Math.round(ms) + " 毫秒";
  if (ms < 60000) return (ms / 1000).toFixed(1) + " 秒";
  return Math.floor(ms / 60000) + " 分 " + Math.floor((ms % 60000) / 1000) + " 秒";
}

export function runHistory(rows: ResearchRun[], onlyIssues: boolean) {
  const current = rows.filter((row) => row.status === "running");
  const previous = rows.filter((row) => row.status !== "running");
  const issues = previous.filter(
    (row) =>
      row.status === "failed" ||
      row.status === "interrupted" ||
      row.status === "disconnected" ||
      (row.status === "paused" && row.reason === "disconnected"),
  );
  const filtered = onlyIssues && issues.length ? issues : previous;
  return { current, previous, filtered, issueCount: issues.length };
}

export function attention(steps: RunStep[]) {
  const running = steps.filter((step) => step.status === "running");
  const ancestors = new Set(running.flatMap((step) => step.parents));
  const pending = running.filter((step) => !ancestors.has(step.id));
  // 待确认需要用户操作。其他并行分支优先展示等待最久的实际步骤。
  const active =
    pending.find((step) => step.kind === "approval") ??
    pending.sort((a, b) => (a.duration ?? -1) - (b.duration ?? -1)).at(-1);
  // 子节点终止可能引发父节点一起终止，优先定位实际停下的最深一步。
  function latest(statuses: RunStatus[]) {
    const matches = steps.filter((step) => statuses.includes(step.status));
    const parents = new Set(matches.flatMap((step) => step.parents));
    const end = (step: RunStep) => (step.start ?? 0) + (step.duration ?? 0);
    return matches
      .filter((step) => !parents.has(step.id))
      .sort((a, b) => end(a) - end(b))
      .at(-1);
  }
  const failed = latest(["failed"]);
  const stopped = latest(["cancelled", "disconnected", "interrupted", "paused"]);
  const longest = steps
    .filter((step) => step.duration !== null && step.kind !== "agent")
    .sort((a, b) => (b.duration ?? 0) - (a.duration ?? 0))[0];
  return { active, failed, longest, stopped };
}

// 并行助手的事件可能交错返回。按所属分支排列行，横向仍然使用同一条真实时间轴。
export function laneOrder(steps: RunStep[]) {
  const children = new Map<string | undefined, RunStep[]>();
  for (const step of steps) {
    const parent = step.parents.at(-1);
    const group = children.get(parent) ?? [];
    group.push(step);
    children.set(parent, group);
  }
  const result = new Set<RunStep>();
  function append(step: RunStep) {
    if (result.has(step)) return;
    result.add(step);
    children.get(step.id)?.forEach(append);
  }
  children.get(undefined)?.forEach(append);
  steps.forEach(append);
  return [...result];
}

export function teamTiming(steps: RunStep[]) {
  const branches = steps.filter((step) => step.kind === "agent");
  if (branches.length !== 2 || branches.some((step) => step.status === "running")) return;
  const [a, b] = branches;
  if (a.start === null || b.start === null || a.duration === null || b.duration === null) return;
  return {
    elapsed: Math.max(a.start + a.duration, b.start + b.duration) - Math.min(a.start, b.start),
    combined: a.duration + b.duration,
  };
}

// 导出仅保留相对时间、固定枚举、计数和本地编号。即使协议将来增加原文也不会被展开。
export function diagnostic(detail: RunDetail, now: number | null = null) {
  const numbers = new Map(detail.nodes.map((node, i) => [node.node_id, i + 1]));
  const { active, failed, stopped, longest } = attention(recordedSteps(detail, now));
  const timing = (row: RunNode | ResearchRun) => ({
    status: Object.hasOwn(statusLabels, row.status) ? row.status : "unknown",
    duration_ms: Number.isFinite(row.duration_ms) ? elapsed(row, now) : null,
    reason: row.reason && reasons.has(row.reason) ? row.reason : null,
  });
  return {
    ...timing(detail),
    truncated: detail.truncated === true,
    focus: {
      active: active && numbers.get(active.id),
      failed: failed && numbers.get(failed.id),
      stopped: stopped && numbers.get(stopped.id),
      longest: longest && numbers.get(longest.id),
    },
    steps: detail.nodes.map((node) => ({
      step: numbers.get(node.node_id),
      parent: node.parent_id ? (numbers.get(node.parent_id) ?? null) : null,
      kind: Object.hasOwn(kinds, node.kind) ? node.kind : "unknown",
      name: names.has(node.name) ? node.name : undefined,
      start_ms: offset(detail, node),
      ...timing(settled(detail, node)),
      tokens: Number.isFinite(node.tokens) ? node.tokens : null,
      citations: citationsOf(node, detail.mode),
    })),
  };
}
