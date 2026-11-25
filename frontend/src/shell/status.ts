/** 解析状态的文案与色相：状态标记、信息栏、提示共用这一张表 */
import type { Engine, ParseStatus } from "@/api";

export const STATUS: Record<
  ParseStatus,
  { label: string; tone: "neutral" | "info" | "success" | "danger" | "warning" }
> = {
  pending: { label: "排队中", tone: "neutral" },
  parsing: { label: "解析中", tone: "info" },
  ready: { label: "已解析", tone: "success" },
  // 快通道那版已经能读，慢通道在补公式与表格，仍算进行中
  enriching: { label: "补公式表格", tone: "info" },
  failed: { label: "解析失败", tone: "danger" },
  stale: { label: "待重解析", tone: "warning" },
};

/**
 * 解析器说明。hybrid 是一份产物里两路各管一段，光看名字看不出分工，
 * 所以每条都带一句它管什么，信息栏直接把这句话显示出来。
 */
export const ENGINE: Record<Engine, { label: string; hint: string }> = {
  pymupdf: { label: "PyMuPDF", hint: "整页由 PyMuPDF 抽文本与坐标" },
  mineru: { label: "MinerU", hint: "整页由 MinerU 出版面与公式" },
  hybrid: { label: "混合", hint: "正文 PyMuPDF，公式表格 MinerU" },
};

/** 没解析过的文件 engine 是空串，查不到就不显示 */
export function engineInfo(engine: string): { label: string; hint: string } | null {
  return Object.hasOwn(ENGINE, engine) ? ENGINE[engine as Engine] : null;
}
