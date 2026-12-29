/**
 * 回答里的引用：把消息 refs 变成可点的条目，并按文件与页合并；
 * 点开时再用真实块的行框算出高亮位置，算不出来就不给位置，不猜行。
 */
import { inkFor, type Ink } from "@/studio/ink";
import type { BBox, BlocksPayload, FileNode, MessageRef } from "@/api";
import type { ChatRef } from "@/components/arc/ai-chat/ai-chat";
import { clipBox, frameOf, rotationOf, type FrameSize } from "./geometry";
import { isMarkdown, paragraphNumber } from "./markdownSource";

/** 一条引用指向的目标，点击后按它核对文件、快照、块、页与可选精确行范围 */
export interface RefTarget {
  ink?: Ink;
  fileId: string;
  parseRevision: number | null;
  blockId: string;
  paragraph?: number;
  page: number;
  snippet: string;
  lineStart: number | null;
  lineEnd: number | null;
}

/** 引用在回答下方的一条：组件只读展示字段，target 跟着条目交回调用方 */
export interface RefChip extends ChatRef {
  evidenceIds?: string[];
  /** 完整来源供读屏与悬停使用。行号从对应原文块的首行算起。 */
  location?: string;
  badge?: string;
  target?: RefTarget;
  /** 发问时的范围与后端判定不变，展示时另外核对当前文件树。 */
  origin?: { currentFileId: string | null; locatable: boolean };
  /** 同文件同页共用一个分组，页码只显示一次 */
  group?: string;
  groupLabel?: string;
  /** 组内第几块，从 1 开始；只有组内多于一块时才用 */
  order?: number;
}

/** 定位成功的跳转与高亮范围；缺页框或块框无效时 bbox/frame 为空，调用方仅跳页顶、不画高亮 */
export interface RefHighlight {
  ink?: Ink;
  fileId: string;
  blockId?: string;
  parseRevision?: number;
  /** 仅 Markdown 原文使用。找不到唯一摘录时仍定位到已核验的段落。 */
  snippet?: string;
  page: number;
  bbox: BBox | null;
  frame: FrameSize | null;
  rotation: number;
  /** 每次点击递增，重复点同一处也能重置高亮计时 */
  token: number;
}

/** 展示用文件名：去掉扩展名，太长截断 */
function shortName(file: FileNode): string {
  const name = file.name.replace(/\.(?:pdf|md)$/i, "");
  return name.length > 12 ? `${name.slice(0, 12)}…` : name;
}

/** 条目在 DOM 与 React 里的稳定标识；同块不同行范围不能误合并 */
function chipId(target: RefTarget): string {
  return `${target.fileId}|${target.parseRevision ?? ""}|${target.blockId}|${target.page}|${target.lineStart ?? ""}|${target.lineEnd ?? ""}`;
}

function parseLineIndex(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isInteger(value) ? value : null;
}

export function lineRangeLabel(lineStart: number | null, lineEnd: number | null): string | null {
  if (
    lineStart === null ||
    lineEnd === null ||
    !Number.isInteger(lineStart) ||
    !Number.isInteger(lineEnd) ||
    lineStart < 0 ||
    lineStart > lineEnd
  ) {
    return null;
  }
  const from = lineStart + 1;
  const to = lineEnd + 1;
  return from === to ? `块内第 ${from} 行` : `块内第 ${from}–${to} 行`;
}

function targetOf(ref: MessageRef): RefTarget | null {
  if (ref.kind !== "evidence" || !ref.file_id || !ref.block_id || !ref.page) return null;
  return {
    fileId: ref.file_id,
    parseRevision: ref.parse_revision ?? null,
    blockId: ref.block_id,
    paragraph: paragraphNumber(ref.block_id),
    page: ref.page,
    snippet: ref.snippet ?? "",
    lineStart: parseLineIndex(ref.line_start),
    lineEnd: parseLineIndex(ref.line_end),
  };
}

/** 已缓存的聊天线程不会随文件树重建。重解析、软删和撤回都应立即更新引用状态。 */
export function liveRef(
  chip: RefChip,
  files: readonly FileNode[],
  cited?: readonly string[],
): RefChip {
  const { target, origin } = chip;
  if (!target || !origin) return chip;
  const file = files.find((item) => item.id === target.fileId);
  const md = !!target.paragraph || (!!file && isMarkdown(file.name));
  const stale =
    (md && (!target.paragraph || target.parseRevision === null)) ||
    (!!file?.parse_revision &&
      target.parseRevision !== null &&
      file.parse_revision !== target.parseRevision);
  const state = !file
    ? "已删除"
    : stale
      ? "旧版"
      : md && file.status && file.status !== "ready"
        ? "原文未就绪"
        : "";
  // 同一个落点可被多个编号复用。行内只展示当前句子实际引用的编号。
  const evidenceIds = cited
    ? [...new Set(cited.filter((id) => chip.evidenceIds?.includes(id)))]
    : chip.evidenceIds;
  const evidence = evidenceIds?.join(" / ");
  const prefix = file && target.fileId !== origin.currentFileId ? shortName(file) : "";
  const position = target.paragraph
    ? "第 " + target.paragraph + " 段"
    : md
      ? "Markdown 原文"
      : "第 " + target.page + " 页";
  const label = [evidence, prefix, position, state].filter(Boolean).join(" · ");
  const reason = !file
    ? "原文已删除"
    : stale
      ? "文献版本已变化，请重新核对"
      : state || (!origin.locatable ? "无法定位" : "");
  const location = [
    evidence,
    file?.name,
    position,
    lineRangeLabel(target.lineStart, target.lineEnd),
    reason,
  ]
    .filter(Boolean)
    .join(" · ");
  const hint = [location, target.snippet].filter(Boolean).join(" · ");
  const place = target.paragraph ? target.paragraph + "段" : md ? "" : target.page + "页";
  const badge = [evidenceIds?.join("/"), place].filter(Boolean).join("·");
  return {
    ...chip,
    evidenceIds,
    location,
    badge,
    label,
    groupLabel: label,
    hint,
    disabled: !!state || !origin.locatable,
  };
}

/**
 * 消息 refs → 回答下方的条目。
 * 同一文件同一页的块排在一起并共用页码，每个块仍各自可点；定位失败的只留一句说明。
 * currentFileId 用于判断要不要在条目前补文件名，切了文件还能认出手里这条属于哪篇。
 */
export function refChips(
  refs: readonly MessageRef[],
  files: readonly FileNode[],
  currentFileId: string | null,
): RefChip[] {
  const groups = new Map<string, RefChip[]>();
  const seen = new Map<string, RefChip>();
  const palette = new Map<string, Ink>();

  for (const ref of refs) {
    const target = targetOf(ref);
    if (!target) {
      // 定位失败的条目没有页与块，只留一个不可点的说明，不补页码
      if (ref.kind !== "evidence" || !ref.block_id) continue;
      const key = `missing|${ref.block_id}`;
      if (seen.has(key)) continue;
      const id = /^E\d+$/.test(ref.block_id) ? ref.block_id + " " : "";
      const missing = {
        id: key,
        label: id + "无法定位",
        disabled: true,
        evidenceIds: id ? [ref.block_id] : [],
      };
      seen.set(key, missing);
      groups.set(key, [missing]);
      continue;
    }
    const key = chipId(target);
    const evidenceIds = [
      ...new Set(ref.evidence_ids?.map((id) => id.toUpperCase()).filter((id) => /^E\d+$/.test(id))),
    ];
    const duplicate = seen.get(key);
    if (duplicate) {
      duplicate.evidenceIds = [...new Set([...(duplicate.evidenceIds ?? []), ...evidenceIds])];
      continue;
    }
    const first = evidenceIds[0];
    if (first) {
      target.ink = palette.get(first) ?? inkFor(palette.size);
      for (const id of evidenceIds) palette.set(id, target.ink);
    }

    const evidence = ref.evidence_ids?.join(" / ");
    const chip: RefChip = {
      evidenceIds,
      id: key,
      label: "",
      origin: { currentFileId, locatable: ref.locatable !== false },
      target,
    };
    seen.set(key, chip);
    const groupKey = target.paragraph
      ? key
      : `${target.fileId}:${target.parseRevision}:${target.page}:${evidence ?? ""}`;
    const group = groups.get(groupKey);
    if (group) group.push(chip);
    else groups.set(groupKey, [chip]);
  }

  // 同页多块归到一组，页码只在组首出现一次，组内各块单独可点
  const chips: RefChip[] = [];
  for (const [key, group] of groups) {
    group.forEach((chip, index) => {
      chips.push(liveRef({ ...chip, group: key, order: index + 1 }, files));
    });
  }
  return chips;
}

/** 比对用：换行、连字符写法、大小写都不该影响片段与行的对应 */
function normalize(text: string): string {
  return text
    .replace(/[\u00ad\u2010-\u2014]/g, "-")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
}

/** 精确行范围裁剪到页内后的最小外接框；行号缺失、非法或越界返回 null */
export function exactLinesBox(
  block: BlocksPayload["blocks"][number],
  lineStart: number | null,
  lineEnd: number | null,
  frame: FrameSize,
): BBox | null {
  if (
    typeof lineStart !== "number" ||
    typeof lineEnd !== "number" ||
    !Number.isInteger(lineStart) ||
    !Number.isInteger(lineEnd) ||
    lineStart < 0 ||
    lineStart > lineEnd ||
    lineEnd >= block.lines.length
  ) {
    return null;
  }
  const boxes = block.lines
    .slice(lineStart, lineEnd + 1)
    .map((line) => clipBox(line.bbox, frame))
    .filter((box): box is BBox => box !== null);
  if (!boxes.length) return null;
  return [
    Math.min(...boxes.map((box) => box[0])),
    Math.min(...boxes.map((box) => box[1])),
    Math.max(...boxes.map((box) => box[2])),
    Math.max(...boxes.map((box) => box[3])),
  ];
}

/** 一页里所有行框裁剪到页内后的外接框，行框缺失或无效时退回块框 */
function linesBox(block: BlocksPayload["blocks"][number], frame: FrameSize): BBox | null {
  const boxes = block.lines
    .map((line) => clipBox(line.bbox, frame))
    .filter((box): box is BBox => box !== null);
  if (!boxes.length) return clipBox(block.bbox, frame);
  return [
    Math.min(...boxes.map((box) => box[0])),
    Math.min(...boxes.map((box) => box[1])),
    Math.max(...boxes.map((box) => box[2])),
    Math.max(...boxes.map((box) => box[3])),
  ];
}

/** 片段只剩一个行框能对上时才落到那一行；对不上唯一行就返回 null，交给块范围 */
function lineBoxOf(
  block: BlocksPayload["blocks"][number],
  snippet: string,
  frame: FrameSize,
): BBox | null {
  const want = normalize(snippet);
  if (!want) return null;
  const lines = block.lines
    .map((line) => ({ text: normalize(line.text), box: clipBox(line.bbox, frame) }))
    .filter((item): item is { text: string; box: BBox } => Boolean(item.text) && item.box !== null);
  const prefix = lines.filter((item) => want.startsWith(item.text));
  if (prefix.length === 1) return prefix[0].box;
  const inside = lines.filter((item) => item.text.length >= 12 && want.includes(item.text));
  if (inside.length === 1) return inside[0].box;
  return null;
}

/**
 * 按目标在产物里找块：文件、快照、页范围与块身份必须对上，否则返回 null 提示失效。
 * 命中后若缺页框、块跨页、块框完全越界或退化，降级为仅跳目标页顶（bbox/frame 为空），不崩也不丢跳转。
 */
export function locateRef(
  target: RefTarget,
  doc: BlocksPayload | null,
): Omit<RefHighlight, "token"> | null {
  if (!doc || doc.file_id !== target.fileId) return null;
  if (target.parseRevision !== null && doc.parse_revision !== target.parseRevision) return null;
  if (!Number.isInteger(target.page) || target.page < 1) return null;
  if (doc.page_count > 0 && target.page > doc.page_count) return null;
  const block = doc.blocks.find((item) => item.id === target.blockId);
  if (!block) return null;

  const pageOnly: Omit<RefHighlight, "token"> = {
    fileId: target.fileId,
    ink: target.ink,
    page: target.page,
    bbox: null,
    frame: null,
    rotation: 0,
  };
  if (doc.engine === "markdown") {
    if (
      target.parseRevision === null ||
      block.page !== target.page ||
      block.parse_revision !== doc.parse_revision
    )
      return null;
    return {
      ...pageOnly,
      blockId: block.id,
      parseRevision: doc.parse_revision,
      snippet: target.snippet,
    };
  }
  const frame = frameOf(doc, target.page);
  if (!frame || block.page !== target.page) return pageOnly;
  const box =
    exactLinesBox(block, target.lineStart, target.lineEnd, frame) ??
    lineBoxOf(block, target.snippet, frame) ??
    linesBox(block, frame);
  if (!box) return pageOnly;
  return {
    fileId: target.fileId,
    ink: target.ink,
    page: target.page,
    bbox: box,
    frame,
    rotation: rotationOf(doc, target.page),
  };
}
