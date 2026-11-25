/** 解析状态的文案与色相：状态标记、信息栏、提示共用这一张表 */
import type { ParseStatus } from "@/api";

export const STATUS: Record<
  ParseStatus,
  { label: string; tone: "neutral" | "info" | "success" | "danger" | "warning" }
> = {
  pending: { label: "排队中", tone: "neutral" },
  parsing: { label: "解析中", tone: "info" },
  ready: { label: "已解析", tone: "success" },
  failed: { label: "解析失败", tone: "danger" },
  stale: { label: "待重解析", tone: "warning" },
};
