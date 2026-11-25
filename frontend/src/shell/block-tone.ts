/** 块类型 → 分类色：信息栏的类型标签和阅读器上的高亮层要同一套色，所以单独放一份 */
import type { BlockType } from "@/api";

/** 分类色取自共享 tone 家族，只有六种，十二种块类型按语义合并 */
export type BlockTone = "sky" | "violet" | "teal" | "orchid" | "amber" | "rose";

/** 文字块类型 → 颜色。只做分类，不表意，十二种都要给到 */
export const TYPE_TONE: Record<BlockType, BlockTone> = {
  title: "violet",
  text: "sky",
  formula: "rose",
  table: "teal",
  figure: "amber",
  caption: "orchid",
  reference: "teal",
  list: "sky",
  aside: "violet",
  footnote: "amber",
  header: "orchid",
  page_number: "rose",
};
