import { hasPayload, send, type FileNode, type Message } from "../api.ts";

export const preferences: Record<string, string[]> = {
  pressure_unit: ["压力单位", "Pa", "kPa", "MPa"],
  duration_unit: ["时间单位", "ms", "s"],
  memory_unit: ["内存单位", "MB", "GB"],
  language: ["语言", "中文", "英文"],
  format: ["格式", "表格", "列表", "段落"],
  term: ["术语"],
  unit: ["自定义单位"],
};

export const behaviors = {
  source_before_claim: "下结论前核对出处",
  units_before_comparison: "比较前核对单位",
  surface_conflict: "核对冲突证据",
  check_sample_scope: "核对样本范围",
  mark_evidence_limitations: "说明证据局限",
};
export const signals = { confirmation: "确认", correction: "纠正", conflict: "有冲突" };

interface Agreement {
  id: string;
  key: string;
  value: string;
  confirmed: boolean;
  status: "pending" | "confirmed" | "conflict" | "stale";
  origin: "manual" | "extracted";
  session_id: string | null;
  message_id: string | null;
  file_id: string | null;
  file_revision: number | null;
}

interface Procedure {
  behavior: keyof typeof behaviors;
  label: string;
  status: "observing" | "pending" | "approved" | "conflict" | "stale" | "rejected" | "revoked";
  sources: {
    session_id: string;
    message_id: string;
    signal: keyof typeof signals;
    tool: string;
    evidence_id: string;
    file_id: string;
    file_revision: number;
    block_id: string;
  }[];
}

export function procedureActions(status: Procedure["status"]) {
  const forget = { forget: "遗忘" };
  if (status === "pending") return { approve: "批准只读建议", reject: "拒绝", ...forget };
  if (status === "approved") return { revoke: "撤销批准", ...forget };
  return forget;
}

interface Gate {
  enabled: boolean;
  version: number;
}

interface View {
  enabled: boolean;
  version: string;
}
export interface Agreements extends View {
  global_enabled: boolean;
  items: Agreement[];
}
export interface Procedures extends View {
  eligible_message_ids?: string[];
  items: Procedure[];
}

export type Review = Procedures | (Agreements & { gate: Gate });

export function memoryReview(projectId: string, sessionId?: string) {
  const path = sessionId
    ? `/api/sessions/${encodeURIComponent(sessionId)}/procedures`
    : `/api/projects/${encodeURIComponent(projectId)}/memory`;
  const read = async (signal?: AbortSignal, updated?: Gate) => {
    if (sessionId) return send<Procedures>("GET", path, undefined, signal);
    const [view, gate] = await Promise.all([
      send<Agreements>("GET", path, undefined, signal),
      updated ?? send<Gate>("GET", "/api/memory", undefined, signal),
    ]);
    if (view.global_enabled !== gate.enabled) throw new Error("全局设置已变化，请重新读取");
    return { ...view, gate };
  };
  return {
    read,
    async global(gate: Gate) {
      const updated = await send<Gate>("PUT", "/api/memory", {
        version: gate.version,
        enabled: !gate.enabled,
      });
      return read(undefined, updated);
    },
    async change(view: Review, suffix: string, body?: object): Promise<Review> {
      const { version } = view;
      const method = suffix ? "POST" : "PUT";
      if (!("gate" in view)) return send<Procedures>(method, path + suffix, { version, ...body });
      const next = body
        ? await send<Agreements>(method, path + suffix, { version, ...body })
        : await send<Agreements>(
            "DELETE",
            path + suffix + "?version=" + encodeURIComponent(version),
          );
      return { ...next, gate: view.gate };
    },
  };
}

export function feedbackAnswers(
  messages: Message[],
  files: FileNode[],
  sessionId: string,
  eligibleIds?: string[],
) {
  // 后端核验启用时间和只读操作，前端再排除本地已失效的引用。
  if (!eligibleIds?.length) return [];
  const eligible = new Set(eligibleIds);
  return messages.filter(
    (row) =>
      row.session_id === sessionId &&
      row.role === "assistant" &&
      eligible.has(row.id) &&
      row.research_context?.enabled &&
      row.refs.some(
        (ref) =>
          ref.kind === "evidence" &&
          ref.locatable &&
          ref.file_hash &&
          ref.block_id &&
          ref.parse_revision != null &&
          ref.evidence_ids?.length &&
          files.some(
            (file) =>
              file.id === ref.file_id &&
              hasPayload(file.status) &&
              file.parse_revision === ref.parse_revision,
          ),
      ),
  );
}
