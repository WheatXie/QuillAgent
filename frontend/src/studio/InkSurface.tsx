import {
  Fragment,
  memo,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as Pointer,
  type KeyboardEvent,
} from "react";
import { motion, useReducedMotion } from "motion/react";
import type { PDFViewerPageOverlayProps } from "@/components/extend/pdf-viewer";
import { uniqueId, type Mark, type MarkKind, type Point } from "./protocol";
import { PassageHint } from "./PassageHint";
import { paperColor, type Ink } from "./ink";
import { shiftedDiagram, replaceMarks, bounds, pagePoint, translated, viable } from "./coordinates";
import { trace, pathData, bendAt, type PenStyle, type Sheet } from "./nib";
import { outline, pressureAt, recordSample, smoothStroke } from "./freehand";
import { artBounds, corners, illustration, resizeArt, type Corner } from "./illustration";
import s from "./InkSurface.module.css";

export type Pen = MarkKind | "select" | "erase";
export interface InkState {
  tool: Pen;
  ink: Ink;
  width: number;
  style: PenStyle;
  marks: Mark[];
  pending?: Set<string>;
  selected: string | null;
  disabled: boolean;
  /** 已选入对话参考的标记 ID 列表（顺序决定编号徽标） */
  chatMarkIds?: readonly string[];
  /** Shift/Cmd/Ctrl 点击标记时快捷加入或移出对话参考 */
  onToggleChatMark?: (mark: Mark) => void;
  drawTogether: (marks: Mark[]) => void;
  draw: (mark: Mark) => void;
  inspect: (mark: Mark | null) => void;
  remove: (id: string) => void;
}

type Drag = {
  pointer: number;
  lastTime: number;
  start: Point;
  original: Mark;
  moving?: Mark[];
  art?: Mark[] | null;
  corner?: Corner;
  current: Mark;
  action: "bend" | "draw" | "move" | "resize" | "scale" | "pick";
  moved: boolean;
};

function prepared({ current, action }: Drag, paper: Sheet): Mark {
  if (action !== "draw" || current.kind !== "pen") return current;
  return { ...current, ...smoothStroke(current, paper, current.stroke_style) };
}

const Artwork = memo(function Artwork({
  width,
  height,
  mark,
  selected,
  scale,
  active,
}: {
  mark: Mark;
  width: number;
  height: number;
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
  const box = { x: x * width, y: y * height, width: (r - x) * width, height: (b - y) * height };
  const hand = mark.stroke_style === "hand";
  const fill = mark.kind === "highlight";
  const lines = useMemo(() => {
    if (!line && mark.kind !== "pen" && !(hand && (mark.kind === "box" || mark.kind === "ellipse")))
      return [];
    return trace(mark, { width, height }).map((points) => ({
      d: pathData(points),
      midpoint: points[Math.floor(points.length / 2)],
      nib: hand ? outline(points, mark.width, mark.pressures) : "",
    }));
  }, [mark, line, hand, width, height]);
  const bend = line ? lines[0].midpoint : null;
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
          viewBox={"0 0 " + width + " " + height}
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          <g
            data-mark={mark.id}
            className={s.path}
            stroke="currentColor"
            strokeWidth={w}
            strokeLinecap="round"
            strokeLinejoin="round"
            fill="none"
          >
            {lines.map(({ d, nib }, i) => (
              <Fragment key={i}>
                <path
                  d={d}
                  data-nib={nib ? mark.width : undefined}
                  stroke={nib ? "transparent" : "currentColor"}
                />
                {nib && <path d={nib} fill="currentColor" stroke="none" />}
              </Fragment>
            ))}
            {!hand && mark.kind === "ellipse" && (
              <ellipse
                cx={((x + r) * width) / 2}
                cy={((y + b) * height) / 2}
                rx={box.width / 2}
                ry={box.height / 2}
              />
            )}
            {(fill || (!hand && mark.kind === "box")) && (
              <rect
                {...box}
                rx={fill ? Math.min(3.4, box.height * 0.24) : 1}
                fill={fill ? "currentColor" : "none"}
                fillOpacity={fill ? 0.17 : 0}
                stroke={fill ? "none" : "currentColor"}
              />
            )}
          </g>
          {active && !fill && (
            <g
              className={s.targets}
              fill="none"
              stroke="transparent"
              data-mark={mark.id}
              strokeWidth={Math.max(12, w + 8)}
            >
              {lines.map(({ d }, i) => (
                <path key={i} d={d} />
              ))}
              {!hand && mark.kind === "ellipse" && (
                <ellipse
                  cx={((x + r) * width) / 2}
                  cy={((y + b) * height) / 2}
                  rx={box.width / 2}
                  ry={box.height / 2}
                />
              )}
              {!hand && mark.kind === "box" && <rect {...box} rx={1} />}
            </g>
          )}
          {selected && !line && (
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
      {selected && active && bend && (
        <i
          title="拖动调整弧度"
          data-mark={mark.id}
          data-bend="true"
          className={s.resize}
          style={{ left: (bend[0] / width) * 100 + "%", top: (bend[1] / height) * 100 + "%" }}
        />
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
});

export function InkSurface({ state, page }: { state: InkState; page: PDFViewerPageOverlayProps }) {
  const { pageNumber, rotation, scale } = page;
  const paper = { width: page.pageWidth, height: page.pageHeight };
  const drag = useRef<Drag | null>(null);
  const [preview, setPreview] = useState<Mark | null>(null);
  const [moving, setMoving] = useState<Mark[] | null>(null);
  const members = state.marks.filter((m) => m.page === pageNumber && m.id !== preview?.id);
  const marks = moving ? replaceMarks(members, moving) : members;
  const tool = state.tool;
  const selected =
    !state.disabled && tool === "select" ? marks.find((m) => m.id === state.selected) : null;
  const art = illustration(marks, selected);
  const frame = art && artBounds(art);
  // 靠边时把缩放手柄收进纸面，避免裁掉可操作区域。
  const inset = (v: number) => "max(7px, calc(" + v * 100 + "% - 4px))";
  const box = frame && {
    left: inset(frame.x),
    top: inset(frame.y),
    right: inset(1 - frame.r),
    bottom: inset(1 - frame.b),
  };
  const selection = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    selection.current?.focus({ preventScroll: true });
  }, [selected?.group_id]);
  function nudge(e: KeyboardEvent<HTMLDivElement>) {
    if (!art || !selected || e.altKey || e.metaKey || e.ctrlKey) return;
    const dx = Number(e.key === "ArrowRight") - Number(e.key === "ArrowLeft");
    const dy = Number(e.key === "ArrowDown") - Number(e.key === "ArrowUp");
    if (!dx && !dy) return;
    e.preventDefault();
    e.stopPropagation();
    const rect = e.currentTarget.parentElement!.getBoundingClientRect();
    const delta = e.shiftKey ? 10 : 1;
    const dest = pagePoint(
      rect.left + rect.width / 2 + dx * delta,
      rect.top + rect.height / 2 + dy * delta,
      rect,
      rotation,
    );
    const next = shiftedDiagram(art, selected, [0.5, 0.5], dest);
    if (next) state.drawTogether(next);
  }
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
    if (
      tool === "select" &&
      before &&
      state.onToggleChatMark &&
      (e.shiftKey || e.metaKey || e.ctrlKey)
    ) {
      state.onToggleChatMark(before);
      return;
    }
    if (before?.regions?.length && tool === "select") return;
    const origin = point(e);
    const corner = corners.find((name) => name === hit?.dataset.corner);
    let action: Drag["action"] = "draw";
    let original: Mark;
    if (tool === "select") {
      if (!before) return;
      original = before;
      action =
        corner && art
          ? "scale"
          : hit?.dataset.bend
            ? "bend"
            : hit?.dataset.resize
              ? "resize"
              : "move";
    } else {
      const text = tool === "note" || tool === "label";
      original = {
        kind: tool,
        id: uniqueId(),
        points: text || tool === "pen" ? [origin] : [origin, origin],
        ...(tool === "pen" && state.style === "hand" && { pressures: [pressureAt(e.nativeEvent)] }),
        text: "",
        page: pageNumber,
        width: state.width,
        ink: state.ink,
        author: "user",
        stroke_style: state.style,
      };
      if (text) action = "pick";
      state.inspect(null);
    }
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = {
      pointer: e.pointerId,
      lastTime: e.timeStamp,
      start: origin,
      current: original,
      original,
      corner,
      art: tool === "select" ? illustration(marks, original) : null,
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
    if (d.action === "scale" && d.art && d.corner) {
      d.moving = resizeArt(d.art, d.corner, d.start, p, paper);
      setMoving(d.moving);
      return;
    }
    if (d.action === "move") {
      const linked = shiftedDiagram(state.marks, d.original, d.start, p);
      if (linked) {
        d.moving = linked;
        setMoving(linked);
        return;
      }
      coords = translated(d.original.points, d.start, p);
    } else if (d.action === "pick") coords = [p];
    else if (d.action === "bend") {
      d.current = { ...d.original, bend: bendAt(d.original, p, paper) };
      setPreview(d.current);
      return;
    } else if (d.original.kind === "pen") {
      const rect = target.getBoundingClientRect();
      const trail = { ...d.current };
      for (const evt of e.nativeEvent.getCoalescedEvents?.() ?? []) {
        const pt = pagePoint(evt.clientX, evt.clientY, rect, rotation);
        d.lastTime = recordSample(trail, pt, evt, d.lastTime, paper);
      }
      d.lastTime = recordSample(trail, p, e.nativeEvent, d.lastTime, paper);
      d.current = trail;
      setPreview(prepared(d, paper));
      return;
    } else coords = [d.original.points[0], p];
    d.current = { ...d.original, points: coords };
    setPreview(d.current);
  }
  function cancel() {
    drag.current = null;
    setMoving(null);
    setPreview(null);
  }
  function finish(e: Pointer<HTMLDivElement>) {
    const d = drag.current;
    if (!d || e.pointerId !== d.pointer) return;
    move(e);
    const mark = prepared(d, paper);
    cancel();
    if (e.currentTarget.hasPointerCapture(e.pointerId))
      e.currentTarget.releasePointerCapture(e.pointerId);
    if (state.disabled) return;
    if (d.moving) {
      if (d.moving !== d.art) state.drawTogether(d.moving);
      if (d.art && d.original.id !== state.selected) state.inspect(d.original);
      return;
    }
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
      {selected && box && <div className={s.artArea} style={box} data-mark={selected.id} />}
      {marks.map((mark) => {
        const chatOrder = state.chatMarkIds ? state.chatMarkIds.indexOf(mark.id) : -1;
        const { x, y, r, b } = bounds(mark.points);
        return (
          <div
            key={mark.id}
            className={s.wrapper}
            data-pending={state.pending?.has(mark.id)}
            data-chat-picked={chatOrder >= 0 || undefined}
          >
            {mark.regions?.length ? (
              <PassageHint
                key={mark.id}
                mark={mark}
                active={tool === "select" && !state.disabled}
                erasable={tool === "erase" && !state.disabled}
                open={state.inspect}
              />
            ) : (
              <Artwork
                key={mark.id}
                mark={mark}
                selected={!art && state.selected === mark.id}
                active={!state.disabled}
                scale={scale}
                {...paper}
              />
            )}
            {chatOrder >= 0 ? (
              <span
                className={s.chatPickRing}
                aria-hidden="true"
                style={{
                  left: x * 100 + "%",
                  top: y * 100 + "%",
                  width: Math.max(0.015, r - x) * 100 + "%",
                  height: Math.max(0.015, b - y) * 100 + "%",
                }}
              >
                <span className={s.chatPickNum}>{chatOrder + 1}</span>
              </span>
            ) : null}
          </div>
        );
      })}
      {selected && box && (
        <div
          ref={selection}
          className={s.artFrame}
          style={box}
          data-rotated={rotation % 180 !== 0}
          role="group"
          aria-label="已选整幅插画，可用方向键移动"
          tabIndex={0}
          onKeyDown={nudge}
        >
          {corners.map((corner) => (
            <i
              key={corner}
              data-mark={selected.id}
              data-corner={corner}
              title="拖动等比缩放整幅插画"
            />
          ))}
        </div>
      )}
      {preview && (
        <Artwork mark={preview} selected={false} active={false} scale={scale} {...paper} />
      )}
    </div>
  );
}
