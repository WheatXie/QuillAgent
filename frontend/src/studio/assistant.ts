import type { Content, Draft, Notes } from "./protocol";

export interface Job {
  version: number;
  lease: string;
}
export interface ProposalStep {
  /** 同组首项的 0 基索引；旧后端未下发时省略，保持整批接口 */
  group?: number;
  operation:
    | "reply"
    | "annotate"
    | "diagram"
    | "draw"
    | "illustrate"
    | "layout"
    | "replace"
    | "insert_after"
    | "format";
  ids: string[];
  page?: number | null;
  before: string;
  after: string;
}
export interface Proposal {
  proposal_id: string;
  summary: string;
  steps: ProposalStep[];
  content: Content | null;
  skills: string[];
  skipped: string[];
  model: string;
  expires_at: string;
  vision: boolean;
}
export const actionNames: Record<ProposalStep["operation"], string> = {
  reply: "回复批注",
  annotate: "标注原文",
  diagram: "绘制关系图",
  draw: "添加图示",
  illustrate: "手绘插画",
  layout: "调整版式",
  replace: "修改原句",
  insert_after: "插入段落",
  format: "设置段落",
};
const drawRequest = "请在本页留白处手绘插画，避开原文。描述多处时，每处画成独立的一组。\n";
export const subjectLimit = 2400 - drawRequest.length;
export function artRequest(description: string) {
  return drawRequest + description.trim();
}

export interface Instruction {
  instruction: string;
  vision: boolean;
  page: number;
  selected: string | null;
}
export type Phase = "base" | "planning" | "playing" | "review" | "accepting" | "message";
export interface Stage {
  phase: Phase;
  title: string;
  illustration?: boolean;
  message?: string;
  proposal?: Proposal;
  count: number;
  current: number;
  parallel?: number;
  original?: Content;
  compare?: boolean;
  expires?: number;
  /** 手动逐条审批时的当前选中 0 基索引集合；省略表示沿用整批 */
  selected?: number[];
  /** 40970 拆组或越界时的保留态可恢复提示 */
  selectionError?: string;
}

/** 预览从已保存版本派生。等待落笔的标记也需要可测量位置，保持隐藏直到指针到达。 */
export function showChanges(stage: Stage | null): {
  draft?: Draft;
  notes?: Notes;
  pending?: Set<string>;
} {
  const proposal = stage?.proposal;
  const after = proposal?.content;
  const before = stage?.original;
  if (!stage || !proposal || !after || !before || stage.compare) return {};
  const hasSubset =
    stage.selected !== undefined &&
    stage.count >= proposal.steps.length &&
    stage.selected.length < proposal.steps.length;
  if (stage.count >= proposal.steps.length && !hasSubset)
    return after.kind === "draft" ? { draft: after } : { notes: after };
  const reached = hasSubset
    ? proposal.steps.filter((_, index) => stage.selected!.includes(index))
    : proposal.steps.slice(0, stage.count);
  const shown = new Set(reached.flatMap((s) => s.ids));
  if (after.kind === "draft" && before.kind === "draft") {
    const oldById = new Map(before.blocks.map((b) => [b.id, b]));
    const touched = new Set(
      reached.flatMap((s) =>
        hasSubset ? s.ids : s.operation === "insert_after" ? s.ids.slice(1) : s.ids,
      ),
    );
    return {
      draft: {
        ...before,
        layout: reached.some((s) => s.operation === "layout") ? after.layout : before.layout,
        blocks: after.blocks.flatMap((b) => (touched.has(b.id) ? [b] : (oldById.get(b.id) ?? []))),
      },
    };
  }
  if (after.kind === "notes" && before.kind === "notes") {
    const oldById = new Map(before.items.map((m) => [m.id, m]));
    if (hasSubset) {
      return {
        notes: {
          ...after,
          items: after.items.flatMap((m) => (shown.has(m.id) ? [m] : (oldById.get(m.id) ?? []))),
        },
      };
    }
    const pending = new Set(
      after.items.filter((m) => !shown.has(m.id) && !oldById.has(m.id)).map((m) => m.id),
    );
    return {
      pending,
      notes: {
        ...after,
        items: after.items.map((m) => (shown.has(m.id) ? m : (oldById.get(m.id) ?? m))),
      },
    };
  }
  return {};
}

export function stepElement(root: HTMLElement | null, step: ProposalStep, final = false) {
  if (!root) return null;
  const id = final && step.operation === "insert_after" ? step.ids.at(-1) : step.ids[0];
  if (step.operation === "layout") return root.querySelector("[data-paper-layout]");
  const key = step.page ? "data-mark" : "data-block-id";
  return id ? root.querySelector("[" + key + '="' + CSS.escape(id) + '"]') : null;
}
