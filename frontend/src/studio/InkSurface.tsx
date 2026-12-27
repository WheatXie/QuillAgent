import { useRef, useState, type PointerEvent as Pointer } from "react";
import { motion, useReducedMotion } from "motion/react";
import type { PDFViewerPageOverlayProps } from "@/components/extend/pdf-viewer";
import { uniqueId, type Mark, type MarkKind, type Point } from "./protocol";
import { paperColor, type Ink } from "./ink";
import { bounds, pagePoint, translated, viable, extendStroke } from "./coordinates";
import s from "./InkSurface.module.css";

export type Pen = MarkKind | "select" | "erase";
export interface InkState {
  tool: Pen;
  ink: Ink;
  width: number;
  marks: Mark[];
  selected: string | null;
  disabled: boolean;
  draw: (mark: Mark) => void;
  inspect: (mark: Mark | null) => void;
  remove: (id: string) => void;
}

type Drag = {
  pointer: number;
  start: Point;
  original: Mark;
  current: Mark;
  action: "draw" | "move" | "resize" | "pick";
  moved: boolean;
};

function Artwork({
  mark,
  selected,
  scale,
  active,
}: {
  mark: Mark;
  selected: boolean;
  scale: number;
  active: boolean;
}) {
  const reduce = useReducedMotion();
  const { x, y, r, b } = bounds(mark.points);
  const [a, z] = mark.points;
  const color = paperColor(mark.ink);
  const w = Math.max(1, mark.width * scale);
  const isText = mark.kind === "note" || mark.kind === "label";
  const line = mark.kind === "line" || mark.kind === "arrow";
  const arrow = "head-" + mark.id.replaceAll(":", "_") + "-" + mark.page;
  const box = { x: x * 1000, y: y * 1000, width: (r - x) * 1000, height: (b - y) * 1000 };
  const points = mark.points.map(([px, py]) => px * 1000 + "," + py * 1000).join(" ");
  const fill = mark.kind === "highlight";
  const size = Math.min(34, Math.max(20, 21 * scale));
  return (
    <div className={s.artwork} style={{ color }}>
      {isText ? (
        <div className={s.notePosition} style={{ left: a[0] * 100 + "%", top: a[1] * 100 + "%" }}>
          <motion.div
            role={active ? "button" : undefined}
            aria-label={
              active ? (mark.kind === "note" ? "批注" : "文字") + " " + mark.text : undefined
            }
            data-mark={mark.id}
            data-selected={selected}
            className={mark.kind === "note" ? s.pin : s.label}
            title={mark.text}
            initial={false}
            animate={reduce ? {} : { scale: selected ? 1.13 : 1 }}
            transition={{ type: "spring", damping: 19, stiffness: 380 }}
            style={
              mark.kind === "note"
                ? { width: size, height: size }
                : { fontSize: Math.max(10, 12 * scale) }
            }
          >
            {mark.kind === "note" ? (
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path
                  fill="currentColor"
                  d="M2.2 8C2.2 4.3 4.6 2.4 8.4 2.4H15.6C19.8 2.4 22 4.5 22 8.4V13C22 16.7 19.7 18.9 16 18.9H10.1L5.6 22C4.9 22.5 4.3 22.2 4.3 21.3V17.6Q2.2 16.2 2.2 13.3Z"
                />
                <path
                  d="M7.2 8.8H16.7M7.2 12.8H13.1"
                  stroke="white"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                />
              </svg>
            ) : (
              mark.text
            )}
          </motion.div>
        </div>
      ) : (
        <svg
          className={s.vector}
          viewBox="0 0 1000 1000"
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          {mark.kind === "arrow" && (
            <defs>
              <marker
                id={arrow}
                markerWidth="8"
                markerHeight="8"
                refX="6"
                refY="4"
                orient="auto"
                markerUnits="strokeWidth"
              >
                <path
                  d="M1 1 L6 4 L1 7"
                  stroke="currentColor"
                  fill="none"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth="1.45"
                />
              </marker>
            </defs>
          )}
          <g
            data-mark={mark.id}
            className={s.path}
            stroke="currentColor"
            strokeWidth={w}
            strokeLinecap="round"
            strokeLinejoin="round"
            fill="none"
          >
            {line && (
              <line
                x1={a[0] * 1000}
                y1={a[1] * 1000}
                x2={z[0] * 1000}
                y2={z[1] * 1000}
                markerEnd={mark.kind === "arrow" ? "url(#" + arrow + ")" : undefined}
              />
            )}
            {mark.kind === "pen" && <polyline points={points} />}
            {mark.kind === "ellipse" && (
              <ellipse
                cx={(x + r) * 500}
                cy={(y + b) * 500}
                rx={(r - x) * 500}
                ry={(b - y) * 500}
              />
            )}
            {(fill || mark.kind === "box") && (
              <rect
                {...box}
                rx={fill ? 2 : 4}
                fill={fill ? "currentColor" : "none"}
                fillOpacity={fill ? 0.19 : 0}
                stroke={fill ? "none" : "currentColor"}
              />
            )}
          </g>
          {selected && (
            <rect
              {...box}
              className={s.frame}
              stroke="currentColor"
              strokeDasharray="3 4"
              fill="none"
            />
          )}
        </svg>
      )}
      {!isText && mark.text && (
        <span
          className={s.badge}
          data-mark={mark.id}
          style={{ left: r * 100 + "%", top: y * 100 + "%" }}
          title={mark.text}
        >
          …
        </span>
      )}
      {selected && active && !isText && mark.kind !== "pen" && (
        <i
          data-mark={mark.id}
          data-resize="true"
          className={s.resize}
          style={{ left: z[0] * 100 + "%", top: z[1] * 100 + "%" }}
        />
      )}
    </div>
  );
}

export function InkSurface({ state, page }: { state: InkState; page: PDFViewerPageOverlayProps }) {
  const { pageNumber, rotation, scale } = page;
  const drag = useRef<Drag | null>(null);
  const [preview, setPreview] = useState<Mark | null>(null);
  const marks = state.marks.filter((m) => m.page === pageNumber && m.id !== preview?.id);
  const tool = state.tool;
  function point(e: Pointer<HTMLDivElement>) {
    return pagePoint(e.clientX, e.clientY, e.currentTarget.getBoundingClientRect(), rotation);
  }
  function start(e: Pointer<HTMLDivElement>) {
    if (!e.isPrimary || e.button !== 0 || state.disabled) return;
    const hit = (e.target as Element).closest<HTMLElement>("[data-mark]");
    const before = marks.find((m) => m.id === hit?.dataset.mark);
    if (tool === "select" && !before) {
      state.inspect(null);
      return;
    }
    e.stopPropagation();
    e.preventDefault();
    if (tool === "erase") {
      if (before) state.remove(before.id);
      return;
    }
    const origin = point(e);
    let action: Drag["action"] = "draw";
    let original: Mark;
    if (tool === "select") {
      if (!before) return;
      original = before;
      action = hit?.dataset.resize ? "resize" : "move";
    } else {
      const text = tool === "note" || tool === "label";
      original = {
        kind: tool,
        id: uniqueId(),
        points: text ? [origin] : [origin, origin],
        text: "",
        page: pageNumber,
        width: state.width,
        ink: state.ink,
        author: "user",
      };
      if (text) action = "pick";
      state.inspect(null);
    }
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = {
      pointer: e.pointerId,
      start: origin,
      current: original,
      original,
      action,
      moved: false,
    };
  }
  function move(e: Pointer<HTMLDivElement>) {
    const d = drag.current;
    if (!d || e.pointerId !== d.pointer) return;
    e.stopPropagation();
    e.preventDefault();
    const p = point(e);
    const target = e.currentTarget;
    if (
      !d.moved &&
      Math.hypot(
        (p[0] - d.start[0]) * target.offsetWidth,
        (p[1] - d.start[1]) * target.offsetHeight,
      ) < 2
    )
      return;
    d.moved = true;
    let coords: Point[];
    if (d.action === "move") coords = translated(d.original.points, d.start, p);
    else if (d.action === "pick") coords = [p];
    else if (d.original.kind === "pen") coords = extendStroke(d.current.points, p);
    else coords = [d.original.points[0], p];
    d.current = { ...d.original, points: coords };
    setPreview(d.current);
  }
  function cancel() {
    drag.current = null;
    setPreview(null);
  }
  function finish(e: Pointer<HTMLDivElement>) {
    const d = drag.current;
    if (!d || e.pointerId !== d.pointer) return;
    move(e);
    const mark = d.current;
    cancel();
    if (e.currentTarget.hasPointerCapture(e.pointerId))
      e.currentTarget.releasePointerCapture(e.pointerId);
    if (state.disabled) return;
    if (d.action === "pick" || (!d.moved && d.action !== "draw")) state.inspect(mark);
    else if (viable(mark, e.currentTarget.offsetWidth, e.currentTarget.offsetHeight))
      state.draw(mark);
  }
  return (
    <div
      data-page-ink={pageNumber}
      data-tool={tool}
      data-locked={state.disabled}
      className={s.surface}
      onPointerDown={start}
      onPointerMove={move}
      onPointerUp={finish}
      onPointerCancel={cancel}
      onLostPointerCapture={cancel}
    >
      {marks.map((mark) => (
        <Artwork
          key={mark.id}
          mark={mark}
          selected={state.selected === mark.id}
          active={!state.disabled}
          scale={scale}
        />
      ))}
      {preview && <Artwork mark={preview} selected={false} active={false} scale={scale} />}
    </div>
  );
}
