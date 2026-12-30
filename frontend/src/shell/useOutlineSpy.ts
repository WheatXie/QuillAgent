/**
 * 目录跟随滚动：算出参考线上方最后一个目录条目，把它当「当前章节」。
 * PDF 参考线取视口高度 25% 处，与 scrollToPageArea 的 alignY 一致——
 * 点条目滚过去之后，刚点的条目正好压在参考线上，选中态不会立刻跳走。
 */
import { useEffect, useState } from "react";
import type { BlocksPayload } from "@/api";
import { frameOf } from "./geometry";
import { activeHeading } from "./markdownSource";
import type { OutlineRow } from "./outline";

/** 参考线位置：占视口高度的比例 */
const ANCHOR_RATIO = 0.25;

interface SpyOptions {
  /** 阅读器给的容器，可能是包装层，真正滚动的元素由 scrollHost 再认一次 */
  viewport: HTMLDivElement | null;
  readerPage: number;
  payload: BlocksPayload | null;
  rows: readonly OutlineRow[];
  /** 只在目录视图可见时测量，切到文字块就别再算 */
  enabled: boolean;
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

/** 页号沿用阅读器按可见比例选出的当前页，只在页内比较坐标。 */
export function pdfOutlineKey(
  host: HTMLElement,
  payload: BlocksPayload,
  rows: readonly OutlineRow[],
  page: number,
): string | null {
  const frame = frameOf(payload, page);
  const rect = host.querySelector(`[data-pdf-viewer-page="${page}"]`)?.getBoundingClientRect();
  if (!rect || rect.height <= 0 || !frame) return null;

  const viewport = host.getBoundingClientRect();
  const top = Math.max(viewport.top, 0);
  const height = Math.min(viewport.bottom, window.innerHeight) - top;
  // 跳转距离取整，虚拟页起点仍保留小数。误差按 CSS 像素计算，不随缩放放大。
  const sameAxis = Math.abs(rect.width / frame.width - rect.height / frame.height) < 0.01;
  const pointAt = (ratio: number) =>
    sameAxis ? ((top + height * ratio + 1 - rect.top) / rect.height) * frame.height : 0;
  const line = pointAt(ANCHOR_RATIO);
  const middle = pointAt(0.5);

  let previous = rows[0]?.entry.key ?? null;
  let bookmark = null;
  let firstTitle = true;
  let current = null;
  for (const { entry } of rows) {
    if (entry.page < page) previous = entry.key;
    if (entry.page !== page) continue;
    if (entry.topPt === null) {
      bookmark ??= entry.key;
      continue;
    }
    // 改变窗口尺寸后，本页首个标题可能还在参考线下方。只对首个标题放宽到上半屏。
    if (entry.topPt <= (firstTitle ? middle : line)) current = entry.key;
    firstTitle = false;
  }
  // 本页只有页码书签时才按页兜底，避免无坐标条目抢走同页精确的章节。
  return current ?? (firstTitle ? bookmark : null) ?? previous;
}

export function useOutlineSpy({
  viewport,
  readerPage,
  payload,
  rows,
  enabled,
}: SpyOptions): string | null {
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
      if (headings) setActive(activeHeading(host, headings));
      else {
        const key = pdfOutlineKey(host, payload, rows, readerPage);
        // 虚拟页尚未挂载时保持上次位置，等待下一次测量。
        if (key !== null) setActive(key);
      }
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
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(schedule) : null;
    observer?.observe(host);
    return () => {
      if (frame !== 0) window.cancelAnimationFrame(frame);
      window.clearTimeout(settle);
      document.removeEventListener("scroll", schedule, capture);
      window.removeEventListener("resize", schedule);
      observer?.disconnect();
    };
  }, [viewport, readerPage, payload, rows, enabled]);

  return active;
}
