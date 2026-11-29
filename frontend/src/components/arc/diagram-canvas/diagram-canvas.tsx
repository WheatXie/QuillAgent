"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";
import { Maximize2, Minus, Plus, Scan } from "lucide-react";
import { Dialog, DialogContent } from "../dialog/dialog";
import { Tooltip } from "../tooltip/tooltip";
import styles from "./diagram-canvas.module.css";

export interface DiagramCanvasProps {
  /** pele 已经画好的 SVG 字符串 */
  svg: string;
  /** 给读屏与展开弹窗用的名字 */
  label: string;
  /** 画布高度，单位 px；不给就用样式表里的默认值 */
  height?: number;
  /** 展开态：视口撑到 62vh，给弹窗用 */
  expanded?: boolean;
  /** 工具条是否给全屏入口：弹窗里那一层关掉它，免得一层套一层 */
  allowFullscreen?: boolean;
  className?: string;
}

const MIN = 0.4;
const MAX = 4;
/** 缩到能看全，但不低于这个比例：再小流程图里的字就废了 */
const READABLE = 0.45;

/** 把任意比例夹到可读区间 */
const clamp = (value: number, lo = MIN, hi = MAX) => Math.min(hi, Math.max(lo, value));

/** 一张能滚轮缩放、拖动平移的图画布：ai-chat 里的流程图用它 */
export function DiagramCanvas({
  svg,
  label,
  height,
  expanded = false,
  allowFullscreen = true,
  className,
}: DiagramCanvasProps) {
  const [view, setView] = useState({ scale: 1, x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const [open, setOpen] = useState(false);
  const viewport = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; y: number; originX: number; originY: number } | null>(null);
  const fitted = useRef(false);
  const touched = useRef(false);

  /** 量一次图的原始宽度，按可读的下限居中：宽图不缩成一条线，窄图不放大 */
  const fit = useCallback(() => {
    const box = viewport.current;
    // pele 的 svg 可能被包了一层，直接找 svg
    const inner = stage.current?.querySelector("svg");
    if (!box || !inner) return false;
    const boxWidth = box.clientWidth;
    const boxHeight = box.clientHeight;
    // 优先用 viewBox 当原始尺寸：svg 可能被样式拉伸过，量 rect 得到的不是它自己的坐标
    const viewBox = inner
      .getAttribute("viewBox")
      ?.split(/[\s,]+/)
      .map(Number);
    const natural =
      viewBox && viewBox.length === 4 && viewBox[2] > 0
        ? viewBox[2]
        : inner.getBoundingClientRect().width / (view.scale || 1);
    const naturalHeight =
      viewBox && viewBox.length === 4 && viewBox[3] > 0
        ? viewBox[3]
        : inner.getBoundingClientRect().height / (view.scale || 1);
    if (!natural || !naturalHeight) return false;
    // 先保证整张图看得全：弹窗里允许放大铺开，内嵌时只缩不放
    const room = Math.min(boxWidth / natural, boxHeight / naturalHeight);
    const scale = clamp(Math.max(READABLE, Math.min(expanded ? 2 : 1, room)));
    touched.current = false;
    setView({
      scale,
      x: Math.max(0, (boxWidth - natural * scale) / 2),
      y: Math.max(0, (boxHeight - naturalHeight * scale) / 2),
    });
    return true;
  }, [expanded, view.scale]);

  // 首帧 svg 可能还没进 DOM，fit 失败就留待下一帧再试，别把「已适配」写死
  useLayoutEffect(() => {
    if (fitted.current) return;
    fitted.current = fit();
  }, [fit]);

  // 面板被拖宽拖窄时跟着重算；用户自己缩放过就不再插手
  useLayoutEffect(() => {
    const box = viewport.current;
    if (!box) return;
    const observer = new ResizeObserver(() => {
      if (touched.current) return;
      fit();
    });
    observer.observe(box);
    return () => observer.disconnect();
  }, [fit]);

  /** 以指针为中心按倍数缩放：指针下的那一点缩放前后不动 */
  const zoomBy = useCallback((factor: number, originX: number, originY: number) => {
    touched.current = true;
    setView((current) => {
      const scale = clamp(current.scale * factor);
      const ratio = scale / current.scale;
      return {
        scale,
        x: originX - (originX - current.x) * ratio,
        y: originY - (originY - current.y) * ratio,
      };
    });
  }, []);

  // 滚轮要真的拦住浏览器缩放，合成事件是 passive 的，只能挂原生监听
  useEffect(() => {
    const box = viewport.current;
    if (!box) return;
    const onWheel = (event: WheelEvent) => {
      if (!event.cancelable) return;
      event.preventDefault();
      event.stopPropagation();
      const rect = box.getBoundingClientRect();
      zoomBy(Math.exp(-event.deltaY * 0.0016), event.clientX - rect.left, event.clientY - rect.top);
    };
    box.addEventListener("wheel", onWheel, { passive: false });
    return () => box.removeEventListener("wheel", onWheel);
  }, [zoomBy]);

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, y: event.clientY, originX: view.x, originY: view.y };
    setDragging(true);
  }

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    const start = drag.current;
    if (!start) return;
    setView((current) => ({
      ...current,
      x: start.originX + (event.clientX - start.x),
      y: start.originY + (event.clientY - start.y),
    }));
  }

  function endDrag(event: PointerEvent<HTMLDivElement>) {
    if (!drag.current) return;
    drag.current = null;
    setDragging(false);
    if (event.currentTarget.hasPointerCapture(event.pointerId))
      event.currentTarget.releasePointerCapture(event.pointerId);
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const step = event.shiftKey ? 48 : 16;
    if (event.key === "0") {
      event.preventDefault();
      fit();
      return;
    }
    const moves: Record<string, [number, number]> = {
      ArrowLeft: [step, 0],
      ArrowRight: [-step, 0],
      ArrowUp: [0, step],
      ArrowDown: [0, -step],
    };
    const move = moves[event.key];
    if (!move) return;
    event.preventDefault();
    setView((current) => ({ ...current, x: current.x + move[0], y: current.y + move[1] }));
  }

  const percent = Math.round(view.scale * 100);

  return (
    <figure
      className={[styles.canvas, className].filter(Boolean).join(" ")}
      data-expanded={expanded || undefined}
      aria-label={label}
    >
      <div
        ref={viewport}
        className={styles.viewport}
        style={height ? ({ "--canvas-height": `${height}px` } as React.CSSProperties) : undefined}
        data-dragging={dragging || undefined}
        role="img"
        aria-label={label}
        tabIndex={0}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onDoubleClick={fit}
        onKeyDown={onKeyDown}
      >
        <div
          ref={stage}
          className={styles.stage}
          style={{ transform: `translate3d(${view.x}px, ${view.y}px, 0) scale(${view.scale})` }}
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      </div>

      <div className={styles.toolbar}>
        <Tooltip content="缩小">
          <button
            type="button"
            className={styles.tool}
            aria-label="缩小"
            onClick={() => zoomBy(1 / 1.25, 40, 40)}
          >
            <Minus size={14} strokeWidth={1.9} aria-hidden="true" />
          </button>
        </Tooltip>
        <Tooltip content="放大">
          <button
            type="button"
            className={styles.tool}
            aria-label="放大"
            onClick={() => zoomBy(1.25, 40, 40)}
          >
            <Plus size={14} strokeWidth={1.9} aria-hidden="true" />
          </button>
        </Tooltip>
        <Tooltip content="适配画面">
          <button type="button" className={styles.tool} aria-label="适配画面" onClick={fit}>
            <Scan size={14} strokeWidth={1.9} aria-hidden="true" />
          </button>
        </Tooltip>
        {allowFullscreen ? (
          <Tooltip content="全屏">
            <button
              type="button"
              className={styles.tool}
              aria-label="全屏"
              onClick={() => setOpen(true)}
            >
              <Maximize2 size={14} strokeWidth={1.8} aria-hidden="true" />
            </button>
          </Tooltip>
        ) : null}
        <span className={styles.zoom}>{percent}%</span>
        <span className={styles.hint}>滚轮缩放 · 拖动平移</span>
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent title={label} className="diagramDialog" aria-describedby={undefined}>
          <DiagramCanvas svg={svg} label={label} expanded allowFullscreen={false} />
        </DialogContent>
      </Dialog>
    </figure>
  );
}
