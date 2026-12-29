import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import type { NormalizedBox, StudioPreview, StudioPreviewStep } from "@/api";
import pointerStyles from "@/components/arc/agent-cursor/agent-pointer.module.css";
import type { PDFViewerHandle } from "@/components/extend/pdf-viewer";

import { FollowCursor } from "./FollowCursor";

const STEP_MS = 1000;

const isBox = (b: StudioPreviewStep["box"]): b is NormalizedBox =>
  Array.isArray(b) && b.length === 4;
const reducedMotion = () =>
  typeof window !== "undefined" &&
  typeof window.matchMedia === "function" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function scrollIfNeeded(pdf: PDFViewerHandle | null, page: number, box: NormalizedBox): void {
  const vp = pdf?.getViewportElement();
  const el = vp?.querySelector<HTMLElement>(`[data-pdf-viewer-page="${page}"]`);
  if (vp && el) {
    const v = vp.getBoundingClientRect();
    const p = el.getBoundingClientRect();
    const top = p.top + box[1] * p.height;
    const bottom = p.top + box[3] * p.height;
    const pad = Math.min(28, v.height * 0.08);
    const visible =
      bottom - top <= v.height - pad * 2
        ? top >= v.top + pad && bottom <= v.bottom - pad
        : top >= v.top && top <= v.top + v.height * 0.4;
    if (v.height > 0 && p.height > 0 && visible) return;
  }
  pdf?.scrollToPageArea(
    page,
    { top: Math.max(0, Math.min(100, box[1] * 100)) },
    { behavior: "auto" },
  );
}

export function useMarkFollow(viewer: RefObject<PDFViewerHandle | null>, fileId: string) {
  const [run, setRun] = useState<{
    fileId: string;
    steps: StudioPreviewStep[];
    index: number;
  } | null>(null);
  const tokenRef = useRef(0);
  const current = run?.fileId === fileId ? run : null;
  const isCurrent = useCallback((token: number) => tokenRef.current === token, []);
  const cancel = useCallback(() => {
    tokenRef.current += 1;
    setRun((p) => (p ? null : p));
  }, []);

  const begin = useCallback(
    (preview?: StudioPreview, accepted?: number[]) => {
      tokenRef.current += 1;
      if (preview?.kind === "notes" && preview.file_id === fileId && !reducedMotion()) {
        const allowed = accepted ? new Set(accepted) : null;
        const steps = preview.steps.filter(
          (s, i) =>
            (!allowed || allowed.has(i)) &&
            (s.operation === "annotate" || s.operation === "draw") &&
            s.ids.length > 0,
        );
        setRun(steps.length > 0 ? { fileId, steps, index: -1 } : null);
      } else {
        setRun((p) => (p ? null : p));
      }
      return tokenRef.current;
    },
    [fileId],
  );

  const start = useCallback(
    (steps: StudioPreviewStep[]) => {
      if (steps.length === 0) {
        setRun((p) => (p ? null : p));
        return;
      }
      const token = ++tokenRef.current;
      if (reducedMotion()) {
        setRun((p) => (p ? null : p));
        const { page, box } = steps[0];
        if (typeof page === "number" && isBox(box)) {
          window.requestAnimationFrame(() => {
            if (tokenRef.current === token) scrollIfNeeded(viewer.current, page, box);
          });
        }
        return;
      }
      setRun({ fileId, steps, index: 0 });
    },
    [fileId, viewer],
  );

  useEffect(
    () => () => {
      tokenRef.current += 1;
    },
    [fileId],
  );

  useEffect(() => {
    if (!current || current.index < 0) return;
    const step = current.steps[current.index];
    if (!step) return;
    const token = tokenRef.current;
    const raf = window.requestAnimationFrame(() => {
      if (tokenRef.current === token && typeof step.page === "number" && isBox(step.box))
        scrollIfNeeded(viewer.current, step.page, step.box);
    });
    const timer = window.setTimeout(() => {
      if (tokenRef.current !== token) return;
      setRun((p) =>
        p && p.fileId === fileId && p.index + 1 < p.steps.length
          ? { ...p, index: p.index + 1 }
          : null,
      );
    }, STEP_MS);
    return () => {
      window.cancelAnimationFrame(raf);
      window.clearTimeout(timer);
    };
  }, [current, fileId, viewer]);

  const active = useMemo(() => {
    if (!current || current.index < 0) return null;
    const step = current.steps[current.index];
    if (!step || typeof step.page !== "number" || !isBox(step.box)) return null;
    const { page, box } = step;
    const [, y0, x1, y1] = box;
    const nearRight = x1 > 0.72;
    const nearBottom = y1 > 0.86;
    return {
      page,
      box,
      node: (
        <div
          key={`${page}-${current.index}`}
          className={pointerStyles.anchor}
          data-follow-step={current.index + 1}
          data-flip={nearRight ? "true" : undefined}
          data-above={nearBottom ? "true" : undefined}
          aria-hidden="true"
          style={{ left: `${x1 * 100}%`, top: `${(nearBottom ? Math.max(y0, 0.06) : y1) * 100}%` }}
        >
          <FollowCursor flip={nearRight} ink={step.ink} />
        </div>
      ),
    };
  }, [current]);

  const filterMarks = useCallback(
    <T extends { id: string; author?: string }>(marks: T[]): T[] => {
      if (!current) return marks;
      const hidden = new Set<string>();
      for (let i = current.index + 1; i < current.steps.length; i++)
        for (const id of current.steps[i].ids) hidden.add(id);
      return hidden.size === 0
        ? marks
        : marks.filter((m) => m.author !== "agent" || !hidden.has(m.id));
    },
    [current],
  );

  return { active, filterMarks, begin, isCurrent, cancel, start };
}
