import { uniqueId, type BlockKind, type Draft, type Layout, type Paragraph } from "./protocol.ts";

export const kinds: Record<BlockKind, string> = {
  title: "论文题名",
  heading: "章节标题",
  text: "正文",
  quote: "引文",
  list: "列表",
  figure: "原图",
  caption: "图注",
  formula: "公式",
  table: "表格",
  footnote: "注释",
  reference: "参考文献",
  break: "分页符",
};
export const templates: Record<Layout["preset"], string> = {
  thesis: "学位论文",
  journal: "期刊",
  plain: "简约",
};
export function preset(value: Layout["preset"], layout: Layout): Layout {
  const paper = {
    ...layout,
    preset: value,
    paper: "A4",
    font: "serif",
    size: 12,
    line_height: 1.618,
    spacing: 0,
    paragraph_gap: 2,
    indent: 2,
    top: 25,
    bottom: 25,
    left: 28,
    right: 24,
    numbering: true,
    heading_numbers: false,
  } satisfies Layout;
  if (value === "journal")
    return {
      ...paper,
      size: 10.5,
      line_height: 1.45,
      left: 20,
      right: 20,
      top: 20,
      bottom: 20,
      paragraph_gap: 1.5,
    };
  if (value === "plain")
    return { ...paper, indent: 0, font: "sans", left: 22, right: 22, paragraph_gap: 3 };
  return paper;
}
export function sequence(blocks: Paragraph[], enabled: boolean) {
  const labels: Record<string, string> = Object.create(null) as Record<string, string>;
  if (!enabled) return labels;
  const counts = [0, 0, 0, 0, 0, 0];
  for (const b of blocks) {
    if (b.kind !== "heading") continue;
    for (let i = 0; i < b.level - 1; i++) counts[i] = Math.max(1, counts[i]);
    counts[b.level - 1]++;
    counts.fill(0, b.level);
    labels[b.id] = counts.slice(0, b.level).join(".") + " ";
  }
  return labels;
}
export function blank(
  kind: BlockKind = "text",
  text = "",
  origin: Paragraph["origin"] = null,
): Paragraph {
  return { id: uniqueId(), kind, text, level: 1, origin };
}
export function insert(draft: Draft, anchor: string | null, block: Paragraph): Draft {
  const index = anchor ? draft.blocks.findIndex((b) => b.id === anchor) : -1;
  if (anchor && index < 0) return draft;
  return {
    ...draft,
    blocks: draft.blocks.toSpliced(anchor ? index + 1 : draft.blocks.length, 0, block),
  };
}
export function alter(draft: Draft, id: string, change: Partial<Paragraph>): Draft {
  const item = draft.blocks.find((b) => b.id === id);
  if (
    !item ||
    Object.entries(change).every(([key, value]) => item[key as keyof Paragraph] === value)
  )
    return draft;
  return { ...draft, blocks: draft.blocks.map((b) => (b.id === id ? { ...b, ...change } : b)) };
}
export function move(draft: Draft, id: string, step: -1 | 1): Draft {
  const i = draft.blocks.findIndex((b) => b.id === id),
    j = i + step;
  if (i < 0 || j < 0 || j >= draft.blocks.length) return draft;
  const blocks = draft.blocks.slice();
  [blocks[i], blocks[j]] = [blocks[j], blocks[i]];
  return { ...draft, blocks };
}
export function figureUrl(file: string, origin: NonNullable<Paragraph["origin"]>) {
  const [x, y, r, b] = origin.box ?? [0, 0, 1, 1];
  const params = new URLSearchParams({
    x: String(x),
    y: String(y),
    r: String(r),
    b: String(b),
    page: String(origin.page),
    width: "1080",
  });
  return "/api/files/" + encodeURIComponent(file) + "/studio/figure?" + params.toString();
}
