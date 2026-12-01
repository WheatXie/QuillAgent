/**
 * 回答里的引用：把消息 refs 变成可点的条目，并按文件与页合并；
 * 点开时再用真实块的行框算出高亮位置，算不出来就不给位置，不猜行。
 */
import type { BBox, BlocksPayload, FileNode, MessageRef } from "@/api";
import type { ChatRef } from "@/components/arc/ai-chat/ai-chat";
import { frameOf, rotationOf, type FrameSize } from "./geometry";

/** 一条引用指向的目标，点击后按它核对文件、快照、块与页 */
export interface RefTarget {
  fileId: string;
  parseRevision: number | null;
  blockId: string;
  page: number;
  snippet: string;
}

/** 引用在回答下方的一条：组件只读展示字段，target 跟着条目交回调用方 */
export interface RefChip extends ChatRef {
  target?: RefTarget;
  /** 同文件同页共用一个分组，页码只显示一次 */
  group?: string;
  groupLabel?: string;
  /** 组内第几块，从 1 开始；只有组内多于一块时才用 */
  order?: number;
}

/** 定位成功的高亮范围，坐标与缩放换算都交给 ReaderPanel */
export interface RefHighlight {
  fileId: string;
  page: number;
  bbox: BBox;
  frame: FrameSize;
  rotation: number;
  /** 每次点击递增，重复点同一处也能重置高亮计时 */
  token: number;
}

/** 展示用文件名：去掉扩展名，太长截断 */
function shortName(file: FileNode): string {
  const name = file.name.replace(/\.pdf$/i, "");
  return name.length > 12 ? `${name.slice(0, 12)}…` : name;
}

/** 条目在 DOM 与 React 里的稳定标识；同一文件同一块同一页只该有一个 */
function chipId(target: RefTarget): string {
  return `${target.fileId}|${target.parseRevision ?? ""}|${target.blockId}|${target.page}`;
}

function targetOf(ref: MessageRef): RefTarget | null {
  if (ref.kind !== "evidence" || !ref.file_id || !ref.block_id || !ref.page) return null;
  return {
    fileId: ref.file_id,
    parseRevision: ref.parse_revision ?? null,
    blockId: ref.block_id,
    page: ref.page,
    snippet: ref.snippet ?? "",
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
  const seen = new Set<string>();

  for (const ref of refs) {
    const target = targetOf(ref);
    if (!target) {
      // 定位失败的条目没有页与块，只留一个不可点的说明，不补页码
      if (ref.kind !== "evidence" || !ref.block_id) continue;
      const key = `missing|${ref.block_id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      groups.set(key, [{ id: key, label: "无法定位", disabled: true }]);
      continue;
    }
    const key = chipId(target);
    if (seen.has(key)) continue;
    seen.add(key);

    const file = files.find((item) => item.id === target.fileId) ?? null;
    const prefix = file && target.fileId !== currentFileId ? `${shortName(file)} · ` : "";
    const chip: RefChip = {
      id: key,
      label: `${prefix}第 ${target.page} 页`,
      hint: target.snippet || undefined,
      disabled: ref.locatable === false || file === null,
      target,
    };
    const groupKey = `${target.fileId}:${target.page}:${prefix}`;
    const group = groups.get(groupKey);
    if (group) group.push(chip);
    else groups.set(groupKey, [chip]);
  }

  // 同页多块归到一组，页码只在组首出现一次，组内各块单独可点
  const chips: RefChip[] = [];
  for (const [key, group] of groups) {
    group.forEach((chip, index) => {
      chip.group = key;
      chip.groupLabel = group[0].label;
      chip.order = index + 1;
      chip.label = group[0].label;
      chips.push(chip);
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

function usable(box: BBox): boolean {
  return box[2] > box[0] && box[3] > box[1];
}

/** 一页里所有行框的外接框，块的 line 缺失时退回块框 */
function linesBox(block: BlocksPayload["blocks"][number]): BBox | null {
  const boxes = block.lines.map((line) => line.bbox).filter(usable);
  if (!boxes.length) return usable(block.bbox) ? block.bbox : null;
  return [
    Math.min(...boxes.map((box) => box[0])),
    Math.min(...boxes.map((box) => box[1])),
    Math.max(...boxes.map((box) => box[2])),
    Math.max(...boxes.map((box) => box[3])),
  ];
}

/** 片段只剩一个行框能对上时才落到那一行；对不上唯一行就返回 null，交给块范围 */
function lineBoxOf(block: BlocksPayload["blocks"][number], snippet: string): BBox | null {
  const want = normalize(snippet);
  if (!want) return null;
  const lines = block.lines.filter((line) => usable(line.bbox) && normalize(line.text));
  const prefix = lines.filter((line) => want.startsWith(normalize(line.text)));
  if (prefix.length === 1 && usable(prefix[0].bbox)) return prefix[0].bbox;
  const inside = lines.filter((line) => {
    const text = normalize(line.text);
    return text.length >= 12 && want.includes(text);
  });
  if (inside.length === 1 && usable(inside[0].bbox)) return inside[0].bbox;
  return null;
}

/**
 * 按目标在产物里找块：文件、快照、页、块四样都对上才算定位成功。
 * 任何一样对不上都返回 null，调用方据此提示失效，不退回别的页或别的块。
 */
export function locateRef(
  target: RefTarget,
  doc: BlocksPayload | null,
): Omit<RefHighlight, "token"> | null {
  if (!doc || doc.file_id !== target.fileId) return null;
  if (target.parseRevision !== null && doc.parse_revision !== target.parseRevision) return null;
  const frame = frameOf(doc, target.page);
  if (!frame) return null;
  const block = doc.blocks.find((item) => item.id === target.blockId);
  if (!block || block.page !== target.page) return null;
  const box = lineBoxOf(block, target.snippet) ?? linesBox(block);
  if (!box || !usable(box)) return null;
  // 框跑出页面就是坐标对不上，宁可不画也不在错误位置做标记
  if (box[0] < 0 || box[1] < 0 || box[2] > frame.width + 1 || box[3] > frame.height + 1)
    return null;
  return {
    fileId: target.fileId,
    page: target.page,
    bbox: box,
    frame,
    rotation: rotationOf(doc, target.page),
  };
}
