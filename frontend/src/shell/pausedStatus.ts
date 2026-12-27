import type { PausedResearch } from "@/api";

/** 主助手的工具轮次不包含协作助手已取回的证据。 */
export function pausedStatus(task: PausedResearch) {
  if (task.action_unconfirmed) return "操作可能已执行。请先核对结果，丢弃进度后重新提问。";
  if (!task.resumable) return "对话、设置或文献已变化，请重新提问。";
  if (task.steps) return `已查 ${task.steps} 轮 · ${task.evidence} 条证据`;
  if (task.evidence) return `已保存 ${task.evidence} 条协作证据`;
  return "已保存问题";
}
