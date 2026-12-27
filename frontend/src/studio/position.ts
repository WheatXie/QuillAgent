import type { PDFViewerHandle } from "@/components/extend/pdf-viewer";
import type { Box, Origin, Paragraph } from "./protocol";

const line = 0.25; // 阅读器的 scrollToPageArea 也把引用放在视口 25% 处。

type Reading = { page: number; fraction?: number; rotation?: number };
export type DraftPlace = {
  id: string;
  origin: Origin | null;
  active: boolean;
  offset: number;
};
export type Entry = { reading: Reading; resume?: DraftPlace };
export type ReturnPlace = { place: DraftPlace; page: number; top: number; left: number };

export function enterDraft(
  viewport: HTMLElement | null,
  page: number,
  previous: ReturnPlace | null,
): Entry {
  const reading: Reading = { page };
  if (!viewport) return { reading };
  // 原文没有移动才沿用上次段落。目录、页码、同页手动滚动都比旧断点优先。
  const pageFrame = (number: number) =>
    viewport.querySelector<HTMLElement>(`[data-pdf-viewer-page="${number}"]`);
  let resume: DraftPlace | undefined;
  if (
    previous &&
    Math.abs(previous.top - viewport.scrollTop) < 2 &&
    Math.abs(previous.left - viewport.scrollLeft) < 2
  ) {
    if (page === previous.page) resume = previous.place;
    else {
      // 回查页尾时，阅读器可能把占屏更多的下一页显示为当前页。
      const source = pageFrame(previous.page)?.getBoundingClientRect();
      if (source) {
        const view = viewport.getBoundingClientRect();
        if (source.bottom > view.top && source.top < view.bottom) resume = previous.place;
      }
    }
  }
  const frame = pageFrame(page);
  if (frame) {
    const rect = frame.getBoundingClientRect();
    const view = viewport.getBoundingClientRect();
    const y = view.top + view.height * line;
    if (rect.height > 0 && view.height > 0) {
      reading.fraction =
        page === 1 && viewport.scrollTop === 0
          ? 0
          : Math.max(0, Math.min(1, (y - rect.top) / rect.height));
      reading.rotation = Number(frame.dataset.pdfViewerRotation) || 0;
    }
  }
  return { reading, resume };
}

/** 来源已在未旋转页的坐标系，交回 PDF 时只转百分比。 */
export function showSource(
  pdf: PDFViewerHandle | null,
  page: number,
  origin: Origin | null,
  explicit: boolean,
) {
  if (!pdf || !origin) return;
  if (origin.box) {
    const [x, y] = origin.box;
    pdf.scrollToPageArea(origin.page, { left: x * 100, top: y * 100 }, { behavior: "auto" });
  } else if (explicit || origin.page !== page) {
    pdf.scrollToPage(origin.page, { behavior: "auto" });
  }
}

/** 来源框沿未旋转原页归一化，比较时投影到用户眼前这一页的纵轴。 */
function vertical([x, y, r, b]: Box, rotation = 0) {
  if (rotation === 90) return [x, r];
  if (rotation === 180) return [1 - b, 1 - y];
  if (rotation === 270) return [1 - r, 1 - x];
  return [y, b];
}

export function draftTarget(blocks: Paragraph[], { reading, resume }: Entry) {
  if (resume) {
    const saved = blocks.find((p) => p.id === resume.id);
    if (saved) return saved;
    const original = resume.origin;
    if (original) {
      const replacement = blocks.find(
        (p) => p.origin?.page === original.page && p.origin.block_id === original.block_id,
      );
      if (replacement) return replacement;
    }
  }
  const { page, fraction, rotation } = reading;
  if (page === 1 && !fraction) return;
  let best: Paragraph | undefined;
  let distance = Infinity;
  for (const item of blocks) {
    if (item.origin?.page !== page) continue;
    best ??= item; // 老稿件只有页码，退回该页首段。
    if (!item.origin.box || fraction === undefined) continue;
    const [top, bottom] = vertical(item.origin.box, rotation);
    const gap = Math.max(0, top - fraction, fraction - bottom);
    if (gap < distance) {
      distance = gap;
      best = item;
    }
  }
  return best;
}

export function placeDraft(sheet: HTMLElement, blocks: Paragraph[], entry: Entry) {
  const host = sheet.parentElement;
  const target = draftTarget(blocks, entry);
  if (!host || !target) return;
  const block = sheet.querySelector<HTMLElement>(`[data-block-id="${CSS.escape(target.id)}"]`);
  if (!block) return;
  const offset = entry.resume?.id === target.id ? entry.resume.offset : line;
  host.scrollTop +=
    block.getBoundingClientRect().top -
    host.getBoundingClientRect().top -
    offset * host.clientHeight;
}

/** 切换时才测量，选中的段落若已被卷出视野，以当前实际阅读位置为准。 */
export function draftPlace(
  sheet: HTMLElement,
  blocks: Paragraph[],
  explicit: boolean,
): DraftPlace | null {
  const host = sheet.parentElement;
  if (!host || !host.clientHeight) return null;
  const view = host.getBoundingClientRect();
  const active = sheet.querySelector<HTMLElement>('[data-current="true"]');
  const rect = active?.getBoundingClientRect();
  const visible = rect && rect.bottom > view.top && rect.top < view.bottom;
  let node = explicit || visible ? active : null;
  if (!node) {
    // 文稿可能很长，只读取二分路径上各段的布局。
    const items = sheet.querySelectorAll<HTMLElement>("[data-block-id]");
    let lo = 0,
      hi = items.length - 1;
    const y = view.top + host.clientHeight * line;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (items[mid].getBoundingClientRect().bottom < y) lo = mid + 1;
      else hi = mid;
    }
    node = items[lo];
  }
  const block = blocks.find((b) => b.id === node?.dataset.blockId);
  if (!node || !block) return null;
  return {
    id: block.id,
    origin: block.origin,
    active: node === active,
    offset:
      explicit && !visible
        ? line
        : (node.getBoundingClientRect().top - view.top) / host.clientHeight,
  };
}
