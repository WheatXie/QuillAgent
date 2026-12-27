import { useState, useRef } from "react";
import type { Ink } from "./ink";
import type { InkState, Pen } from "./InkSurface";
import { relatives, replaceMarks } from "./coordinates";
import { copyArt, illustration, maxNotes, scaleArt } from "./illustration";
import type { Working } from "./document";
import type { Mark, Notes } from "./protocol";
export function useNotebook(working: Working<Notes>) {
  const { state, doc } = working;
  const [tool, choose] = useState<Pen>("select");
  const [ink, color] = useState<Ink>("azure");
  const [width, setWidth] = useState(2);
  const [style, setStyle] = useState<"hand" | "precise">("hand");
  const confirmText = useRef<(() => boolean) | null>(null);
  const [selected, pick] = useState<string | null>(null);
  const [pending, setPending] = useState<Mark | null>(null);
  const marks = state.doc?.content.items ?? [];
  const saved = marks.find((item) => item.id === selected);
  const chosen = saved ?? pending;
  const art = illustration(marks, saved);
  function inspect(mark: Mark | null) {
    pick(mark?.id ?? null);
    setPending(mark && !marks.some((item) => item.id === mark.id) ? mark : null);
    if (mark) {
      choose("select");
      color(mark.ink);
      setWidth(mark.width);
      if (mark.points.length > 1) setStyle(mark.stroke_style ?? "precise");
    }
  }
  function draw(mark: Mark, group?: string) {
    doc.update((notes) => {
      const match = notes.items.some((item) => item.id === mark.id);
      return {
        ...notes,
        items: match
          ? notes.items.map((item) => (item.id === mark.id ? mark : item))
          : [...notes.items, mark],
      };
    }, group);
  }
  function apply(tone: Ink, weight: number) {
    color(tone);
    setWidth(weight);
    if (!saved && pending) setPending({ ...pending, ink: tone, width: weight });
    else if (chosen) draw({ ...chosen, ink: tone, width: weight });
  }
  function stroke(next: "hand" | "precise") {
    setStyle(next);
    if (!chosen || chosen.points.length < 2) return;
    const changed = { ...chosen, stroke_style: next };
    if (saved) draw(changed);
    else setPending(changed);
  }
  function drawTogether(all: Mark[]) {
    const active = all.find((mark) => mark.id === selected);
    if (active) setWidth(active.width);
    doc.update((notes) => {
      const items = replaceMarks(notes.items, all);
      return items.every((item, index) => item === notes.items[index])
        ? notes
        : { ...notes, items };
    });
  }
  function scaleIllustration(ratio: number) {
    if (!art) return;
    const scaled = scaleArt(art, ratio);
    if (scaled !== art) drawTogether(scaled);
  }
  function duplicateIllustration() {
    if (!art || marks.length + art.length > maxNotes) return;
    const copy = copyArt(art);
    doc.update((notes) => ({ ...notes, items: [...notes.items, ...copy] }));
    setPending(null);
    pick(copy[0].id);
    color(copy[0].ink);
    setWidth(copy[0].width);
  }
  function separate(mark: Mark) {
    drawTogether(relatives(marks, mark).map((m) => ({ ...m, group_id: null })));
  }
  function remove(id: string) {
    const chosen = marks.find((m) => m.id === id);
    if (chosen) {
      const removed = new Set(relatives(marks, chosen).map((m) => m.id));
      doc.update((notes) => ({
        ...notes,
        items: notes.items.filter((item) => !removed.has(item.id)),
      }));
    }
    inspect(null);
  }
  function setTool(pen: Pen) {
    inspect(null);
    choose(pen);
  }
  const disabled = !state.doc || state.doc.busy || state.phase === "loading";
  const surface: InkState = {
    style,
    marks,
    tool,
    ink,
    width,
    selected,
    disabled,
    draw,
    drawTogether,
    inspect,
    remove,
  };
  return {
    working,
    surface,
    chosen,
    art,
    scaleIllustration,
    duplicateIllustration,
    confirmText,
    separate,
    setTool,
    apply,
    stroke,
    reset: () => setTool("select"),
  };
}
export type Notebook = ReturnType<typeof useNotebook>;
