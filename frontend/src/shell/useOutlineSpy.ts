/**
 * 目录跟随滚动：算出参考线上方最后一个目录条目，把它当「当前章节」。
 * 参考线取视口高度 25% 处，与 scrollToPageArea 的 alignY 一致——
 * 点条目滚过去之后，刚点的条目正好压在参考线上，选中态不会立刻跳走。
 */
import { useEffect, useState } from "react";
import type { BlocksPayload } from "@/api";
import { frameOf } from "./geometry";
import type { OutlineRow } from "./outline";

/** 参考线位置：占视口高度的比例 */
const ANCHOR_RATIO = 0.25;

interface SpyOptions {
  /** 阅读器给的容器，可能是包装层，真正滚动的元素由 scrollHost 再认一次 */
  viewport: HTMLDivElement | null;
  payload: BlocksPayload | null;
  rows: readonly OutlineRow[];
  /** 只在目录视图可见时测量，切到文字块就别再算 */
  enabled: boolean;
}

/** 滚动位置换算成「读到第几页的第几 pt」，后面拿它跟条目的 (page, topPt) 比 */
interface ScrollAnchor {
  page: number;
  topPt: number;
}

function isScrollable(element: HTMLElement): boolean {
  return (
    /(auto|scroll)/.test(getComputedStyle(element).overflowY) &&
    element.scrollHeight > element.clientHeight + 1
  );
}

/**
 * 认滚动容器。getViewportElement 交出来的那层不一定是真在滚的那个——
 * 大文档里页码能变、大纲却不动，就是因为监听挂在了不滚的包装层上。
 */
function scrollHost(start: HTMLElement): HTMLElement {
  if (isScrollable(start)) return start;
  const inner = [...start.querySelectorAll<HTMLElement>("div")].find(
    (element) => isScrollable(element) && element.querySelector("[data-pdf-viewer-page]"),
  );
  if (inner) return inner;
  for (let node = start.parentElement; node; node = node.parentElement) {
    if (isScrollable(node) && node.querySelector("[data-pdf-viewer-page]")) return node;
  }
  return start;
}

/**
 * 参考线落在哪一页的哪个位置。只认页号与页内比例，不用逐条量位置：
 * 阅读器给长文档做虚拟滚动，当前页之外的条目量不到坐标，逐条比会一直停在开头。
 */
function anchorOf(host: HTMLElement, payload: BlocksPayload): ScrollAnchor | null {
  // 拿宿主与窗口的交集算可视高度：宿主可能是包含整篇文档的高层，直接用它的高度会把参考线推到文档中部
  const rect = host.getBoundingClientRect();
  const top = Math.max(rect.top, 0);
  const visible = Math.max(0, Math.min(rect.bottom, window.innerHeight) - top);
  const line = top + visible * ANCHOR_RATIO;
  let best: ScrollAnchor | null = null;
  host.querySelectorAll<HTMLElement>("[data-pdf-viewer-page]").forEach((element) => {
    const page = Number(element.dataset.pdfViewerPage);
    const frame = frameOf(payload, page);
    if (!frame || frame.height <= 0) return;
    const rect = element.getBoundingClientRect();
    if (rect.top > line) return;
    // 页被用户转过 90° 时纵向长度对应载荷的宽轴，页内比例不再成立，只能算到页顶
    const sameAxis = Math.abs(rect.width / frame.width - rect.height / frame.height) < 0.01;
    const topPt = sameAxis
      ? Math.min(frame.height, ((line - rect.top) / rect.height) * frame.height)
      : 0;
    if (!best || page > best.page) best = { page, topPt };
  });
  return best;
}

/**
 * 文档顺序里最后一个走到参考线之前的条目；同页条目靠 topPt 分先后。
 * 书签没配上同页标题块时 topPt 为空，这种条目排不出页内先后——
 * 只要还有能定位的条目，就不让它们在当前页顶上算数，免得页内几条互相抢。
 */
function indexAt(rows: readonly OutlineRow[], anchor: ScrollAnchor | null): number {
  if (!anchor) return 0;
  const hasTops = rows.some((row) => row.entry.topPt !== null);
  let found = -1;
  rows.forEach((row, index) => {
    const { page, topPt } = row.entry;
    if (page > anchor.page) return;
    if (page < anchor.page) {
      found = index;
      return;
    }
    if (topPt === null) {
      if (!hasTops) found = index;
      return;
    }
    if (topPt <= anchor.topPt) found = index;
  });
  return found < 0 ? 0 : found;
}

/** Markdown 标题全都在正文里，按当前真实排版二分查找参考线前的最后一项。 */
function markdownIndex(host: HTMLElement, headings: NodeListOf<HTMLElement>): number {
  const line = host.getBoundingClientRect().top + host.clientHeight * ANCHOR_RATIO;
  let low = 0;
  let high = headings.length;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (headings[mid].getBoundingClientRect().top <= line) low = mid + 1;
    else high = mid;
  }
  return Math.max(0, low - 1);
}

export function useOutlineSpy({ viewport, payload, rows, enabled }: SpyOptions): string | null {
  const [active, setActive] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled || !viewport || !payload || rows.length === 0) {
      // 收起选中态也放到下一帧：effect 体内同步 setState 会多一轮渲染，这里没有必须当帧生效的理由
      const idle = window.requestAnimationFrame(() => setActive(null));
      return () => window.cancelAnimationFrame(idle);
    }

    const headings =
      payload.engine === "markdown"
        ? viewport.querySelectorAll<HTMLElement>("[data-source-block][data-heading]")
        : null;
    const host = headings ? viewport : scrollHost(viewport);
    let frame = 0;
    let settle = 0;
    const measure = () => {
      const index = headings
        ? markdownIndex(host, headings)
        : indexAt(rows, anchorOf(host, payload));
      setActive(rows[index]?.entry.key ?? null);
    };
    // 滚完那一下，虚拟滚动还没把新页挂上来，量到的是上一批页的位置；
    // 隔一拍再量一次就追上了，比连续重算便宜
    const followUp = () => {
      window.clearTimeout(settle);
      settle = window.setTimeout(measure, 120);
    };
    const schedule = () => {
      if (frame !== 0) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        measure();
        followUp();
      });
    };

    measure();
    followUp();
    // 滚动发生在阅读器内层的 div 上，scroll 不冒泡，只能在 document 上捕获，才能收到任意层容器的滚动
    const capture = { capture: true, passive: true } as const;
    document.addEventListener("scroll", schedule, capture);
    window.addEventListener("resize", schedule);
    const observer =
      headings && typeof ResizeObserver !== "undefined" ? new ResizeObserver(schedule) : null;
    observer?.observe(host);
    return () => {
      if (frame !== 0) window.cancelAnimationFrame(frame);
      window.clearTimeout(settle);
      document.removeEventListener("scroll", schedule, capture);
      window.removeEventListener("resize", schedule);
      observer?.disconnect();
    };
  }, [viewport, payload, rows, enabled]);

  return active;
}
