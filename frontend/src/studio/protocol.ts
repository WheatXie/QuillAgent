import type { Ink } from "./ink";

export type Mode = "read" | "notes" | "draft";
export type Kind = Exclude<Mode, "read">;
/** 全部标注按未旋转原页，左上为零。显示缩放和滚动不改变原点。 */
export type Point = [number, number];
export type Box = [number, number, number, number];
export type MarkKind =
  "note" | "label" | "box" | "ellipse" | "arrow" | "line" | "highlight" | "pen";
export interface Mark {
  id: string;
  kind: MarkKind;
  page: number;
  points: Point[];
  pressures?: number[] | null;
  ink: Ink;
  width: number;
  text: string;
  author: "user" | "agent";
  group_id?: string | null;
  stroke_style?: "precise" | "hand";
  bend?: number | null;
  quote?: string;
  regions?: Box[];
}
export interface Notes {
  kind: "notes";
  format: 1;
  items: Mark[];
}
export interface Origin {
  block_id: string;
  page: number;
  box: Box | null;
}
export type BlockKind =
  | "title"
  | "heading"
  | "text"
  | "quote"
  | "formula"
  | "table"
  | "figure"
  | "caption"
  | "reference"
  | "footnote"
  | "list"
  | "break";
export interface Paragraph {
  id: string;
  kind: BlockKind;
  text: string;
  level: number;
  origin: Origin | null;
}
export interface Layout {
  preset: "thesis" | "journal" | "plain";
  paper: "A4" | "Letter";
  font: "serif" | "sans" | "kai";
  size: number;
  line_height: number;
  spacing: number;
  paragraph_gap: number;
  indent: number;
  top: number;
  bottom: number;
  left: number;
  right: number;
  header: string;
  footer: string;
  numbering: boolean;
  heading_numbers: boolean;
}
export interface Draft {
  kind: "draft";
  format: 1;
  blocks: Paragraph[];
  layout: Layout;
}
export type Content = Notes | Draft;
export interface HistoryItem {
  version: number;
  changed_by: "agent" | "user" | "restore" | "import";
  updated_at: string;
}
export interface Snapshot<T extends Content = Content> extends HistoryItem {
  file_id: string;
  source_revision: number;
  source_hash: string;
  page_count: number;
  content: T;
  busy: boolean;
}
export type SearchMode = "auto" | "literal" | "keywords" | "semantic";
export interface Hit {
  block_id: string;
  match: Exclude<SearchMode, "auto">;
  excerpt: string;
}
export interface Matches {
  version: number;
  hits: Hit[];
  embedded: number;
  reused: number;
}

export function uniqueId() {
  return (
    crypto.randomUUID?.() ??
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) =>
      v.toString(16).padStart(2, "0"),
    ).join("")
  );
}
