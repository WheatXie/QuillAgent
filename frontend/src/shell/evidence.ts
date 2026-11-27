/**
 * 「看原文」的临时入口只认这一篇样本里的这一条证据。
 * 文件名对得上、第 5 页存在、行文字包含引文，三条同时成立才给入口；
 * 任一条缺失就按普通文件处理，不猜位置也不误跳。
 */
import type { BBox, BlocksPayload, FileNode } from "@/api";
import { frameOf, rotationOf, type FrameSize } from "./geometry";

/** 样本与证据：换样本只改这里，不碰页面里的任何 id */
export const EVIDENCE = {
  fileName: "Attention Is All You Need.pdf",
  page: 5,
  quote: "In this work we employ h = 8 parallel attention layers, or heads.",
} as const;

/** 命中的行框与所在页的换算前提，高亮和跳转都从这里取 */
export interface EvidenceHit {
  page: number;
  bbox: BBox;
  frame: FrameSize;
  rotation: number;
}

/** 比对用：换行、多余空格、大小写和连字符写法都不该影响匹配 */
function normalize(text: string): string {
  return text
    .replace(/[\u00ad\u2010\u2011\u2012\u2013\u2014]/g, "-")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
}

/** 文件名也按归一化比，避免大小写或尾随空格让入口莫名消失 */
export function isEvidenceFile(file: FileNode): boolean {
  return normalize(file.name) === normalize(EVIDENCE.fileName);
}

/** 在指定页按行找引文，返回第一处命中；行框缺失或为零面积时当作没找到 */
export function findEvidence(file: FileNode, payload: BlocksPayload | null): EvidenceHit | null {
  if (!payload || !isEvidenceFile(file)) return null;
  const frame = frameOf(payload, EVIDENCE.page);
  if (!frame) return null;

  const want = normalize(EVIDENCE.quote);
  const blocks = [...payload.blocks].sort((a, b) => a.reading_order - b.reading_order);
  for (const block of blocks) {
    if (block.page !== EVIDENCE.page) continue;
    for (const line of block.lines) {
      if (!normalize(line.text).includes(want)) continue;
      const [x0, y0, x1, y1] = line.bbox;
      if (x1 <= x0 || y1 <= y0) continue;
      return {
        page: EVIDENCE.page,
        bbox: line.bbox,
        frame,
        rotation: rotationOf(payload, EVIDENCE.page),
      };
    }
  }
  return null;
}
