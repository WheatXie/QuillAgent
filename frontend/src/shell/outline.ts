/**
 * 目录树的来源有两处：PDF 自带书签准但不全（很多论文没有），
 * 解析产物里的标题块有坐标但带噪音。有书签用书签，没有才用标题块，
 * 两处都不搞「level 连续」的假设，因为编号标题会出现 1 直接跳到 3 的情况。
 */
import type { BBox, BlockOut, BlocksPayload } from "@/api";
import { clipBox, frameOf } from "./geometry";

/** 目录条目。bbox/topPt 有值就能落到块的位置，没有就退到页顶 */
export interface OutlineEntry {
  key: string;
  title: string;
  page: number;
  paragraph?: number;
  level: number;
  blockId: string | null;
  /** 标题块的真实外框，旋转页跳转靠它算页内锚点 */
  bbox: BBox | null;
  /** 块在页内的纵向位置，pt，方向与块坐标一致 */
  topPt: number | null;
  children: OutlineEntry[];
}

/** 文本比对用：换行、连字符两侧的空格、大小写都不该影响匹配 */
function normalize(text: string): string {
  return text.replace(/\s+/g, " ").replace(/- /g, "").trim().toLowerCase();
}

/** 显示用：中文标题块会把编号和标题放在两行，压成一行更省宽度 */
function display(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** 按 level 挂树：弹到第一个 level 更小的祖先为止，不做 level-1 的等差假设 */
function pushByLevel(
  roots: OutlineEntry[],
  stack: OutlineEntry[],
  entry: OutlineEntry,
): OutlineEntry[] {
  while (stack.length > 0 && stack[stack.length - 1].level >= entry.level) stack.pop();
  const parent = stack[stack.length - 1];
  if (parent) parent.children.push(entry);
  else roots.push(entry);
  stack.push(entry);
  return roots;
}

/** 书签转树。PDF 大纲本身是树，level 只是深度，跳号也只是深度变大 */
function fromBookmarks(payload: BlocksPayload): OutlineEntry[] {
  const roots: OutlineEntry[] = [];
  const stack: OutlineEntry[] = [];
  // 书签只有页号没有坐标，用同页标题块的文本把它对上，点条目才能跳到标题那一行
  const titles = payload.blocks.filter((block) => block.type === "title");
  payload.outline.forEach((item, index) => {
    const want = normalize(item.title);
    const match = titles.find(
      (block) => block.page === item.page && normalize(block.text).includes(want),
    );
    pushByLevel(roots, stack, {
      key: `bm-${item.page}-${index}`,
      title: display(item.title) || `第 ${item.page} 页`,
      page: item.page,
      level: Math.max(1, item.level),
      blockId: match?.id ?? null,
      bbox: match?.bbox ?? null,
      topPt: match && Number.isFinite(match.bbox[1]) ? match.bbox[1] : null,
      children: [],
    });
  });
  return roots;
}

/**
 * 第一页最像主标题的那一块：页眉、作者单位、日期常被判成 title，全收进来
 * 目录第一屏就全是噪音。载荷不带字号，用 level 替代——后端按编号深度定 level，
 * 一级锚点取该页最大字号，所以 level 最小、同 level 取阅读顺序最前的，
 * 等于「字号最大且在最上面」。
 */
function headOf(blocks: readonly BlockOut[]): BlockOut | null {
  return blocks
    .filter((block) => block.page === 1 && block.type === "title" && display(block.text).length > 0)
    .sort((a, b) => a.reading_order - b.reading_order)
    .reduce<BlockOut | null>((best, block) => {
      if (!best) return block;
      if (block.level !== best.level) return block.level < best.level ? block : best;
      return best;
    }, null);
}

/** 标题块转树。第一页只留主标题一条，其余从第二页开始 */
function fromTitles(blocks: BlockOut[], markdown = false): OutlineEntry[] {
  const titles = blocks
    .filter((block) => block.type === "title" && display(block.text).length > 0)
    .sort((a, b) => a.reading_order - b.reading_order);
  const head = markdown ? null : headOf(blocks);

  const roots: OutlineEntry[] = [];
  const stack: OutlineEntry[] = [];
  for (const block of titles) {
    if (!markdown && block.page === 1 && block !== head) continue;
    pushByLevel(roots, stack, {
      key: block.id,
      title: display(block.text),
      page: block.page,
      paragraph: markdown ? block.reading_order + 1 : undefined,
      level: Math.max(1, block.level),
      blockId: block.id,
      bbox: markdown ? null : block.bbox,
      topPt: !markdown && Number.isFinite(block.bbox[1]) ? block.bbox[1] : null,
      children: [],
    });
  }
  return roots;
}

/**
 * 书签通常从第一个章节开始，论文主标题不在里面。目录第一屏直接从「Motivations」
 * 起跳会让人不知道在读什么，所以把第一页那块最大的字补在最前面，章节挂到它下面。
 */
function withMainTitle(roots: OutlineEntry[], blocks: readonly BlockOut[]): OutlineEntry[] {
  const head = headOf(blocks);
  if (!head) return roots;
  const text = display(head.text);
  const known = normalize(text);
  const exists = roots.some((item) => normalize(item.title).includes(known));
  if (exists) return roots;
  return [
    {
      key: head.id,
      title: text,
      page: 1,
      level: 1,
      blockId: head.id,
      bbox: head.bbox,
      topPt: Number.isFinite(head.bbox[1]) ? head.bbox[1] : null,
      children: roots,
    },
  ];
}

/** 目录树。书签优先（它比字号判据准），没有书签才回头用标题块 */
export function buildOutline(payload: BlocksPayload): OutlineEntry[] {
  // Markdown 不做 PDF 首页去噪或书签文本匹配。同名章节仍有各自的段落身份。
  if (payload.engine === "markdown") return fromTitles(payload.blocks, true);
  const roots = payload.outline.length > 0 ? fromBookmarks(payload) : fromTitles(payload.blocks);
  return withMainTitle(roots, payload.blocks);
}

/** 带层级的一行，缩进量由 depth 算，列表本身保持单层以便滚动定位按文档顺序走 */
export interface OutlineRow {
  entry: OutlineEntry;
  depth: number;
}

/** 拍平成文档顺序。滚动高亮与缩进渲染共用这一份顺序，避免两处各拍一次排错位 */
export function outlineRows(entries: OutlineEntry[]): OutlineRow[] {
  const rows: OutlineRow[] = [];
  const walk = (list: OutlineEntry[], depth: number) => {
    for (const entry of list) {
      rows.push({ entry, depth });
      walk(entry.children, depth + 1);
    }
  };
  walk(entries, 0);
  return rows;
}

/**
 * 取目录条目在目标页上的真实块框；缺页、块跨页、框退化或完全越界都返回 null，
 * 由调用方安全降级为仅跳页顶。
 */
export function outlineBox(entry: OutlineEntry, doc: BlocksPayload | null): BBox | null {
  if (!doc) return null;
  const frame = frameOf(doc, entry.page);
  if (!frame) return null;
  const block = entry.blockId ? doc.blocks.find((item) => item.id === entry.blockId) : null;
  if (entry.blockId && (!block || block.page !== entry.page)) return null;
  const raw = block ? block.bbox : entry.bbox;
  return raw ? clipBox(raw, frame) : null;
}
