import {
  useImperativeHandle,
  useEffect,
  useState,
  useMemo,
  useRef,
  type RefObject,
  type ReactNode,
} from "react";
import type { FileNode } from "@/api";
import type { PDFViewerHandle, PDFViewerPageOverlayProps } from "@/components/extend/pdf-viewer";
import { PDFToolbarSlots } from "@/components/extend/pdf-viewer-slots";
import { useAssistant } from "./useAssistant";
import { AgentStage } from "./AgentStage";
import { AssistantPrompt } from "./AssistantPrompt";
import { showChanges } from "./assistant";
import { useDocument } from "./document";
import { Modes } from "./Tools";
import type { Mode, Notes, Draft, Origin } from "./protocol";
import { PassageHint } from "./PassageHint";
import { useQuotes } from "./useQuotes";
import { InkSurface } from "./InkSurface";
import { NotebookBar, NoteDetail } from "./Notebook";
import { useNotebook } from "./useNotebook";
import { ExportButton } from "./ExportButton";
import { DraftDesk, type DraftLocation } from "./DraftDesk";
import { enterDraft, showSource, type Entry, type ReturnPlace } from "./position";
import s from "./Workbench.module.css";

interface Props {
  file: FileNode;
  viewer: RefObject<PDFViewerHandle | null>;
  reveal: RefObject<(() => void) | null>;
  children: (
    overlay: (p: PDFViewerPageOverlayProps) => ReactNode,
    onActivePageChange: (page: number) => void,
  ) => ReactNode;
}

/** 按文件挂载。切换到可编辑稿时原阅读器留在原位，目录和引用仍可唤回。 */
export function Workbench({ file, viewer, reveal, children }: Props) {
  const [mode, setMode] = useState<Mode>("read");
  const [page, setPage] = useState(1);
  const [entry, setEntry] = useState<Entry>({ reading: { page: 1 } });
  const [source, setSource] = useState<Origin | null>(null);
  const bookmark = useRef<ReturnPlace | null>(null);
  const location = useRef<DraftLocation | null>(null);
  const notes = useDocument<Notes>(file.id, "notes", mode === "notes");
  const draft = useDocument<Draft>(file.id, "draft", mode === "draft");
  const root = useRef<HTMLDivElement>(null);
  const agent = useAssistant();
  const preview = useMemo(() => showChanges(agent.stage), [agent.stage]);
  const book = useNotebook(notes);
  const notesAgent = (kind: "notes" | "illustration") => (
    <AssistantPrompt
      kind={kind}
      disabled={book.surface.disabled}
      selected={book.chosen?.id ?? null}
      page={book.chosen?.page ?? page}
      launch={(request) => {
        if (book.confirmText.current && !book.confirmText.current()) return false;
        book.reset();
        void agent.start(notes, request, kind === "illustration");
        return true;
      }}
    />
  );
  function draftAgent(selected: string | null, origin: number | undefined) {
    return (
      <AssistantPrompt
        kind="draft"
        disabled={!draft.state.doc || draft.state.doc.busy || draft.state.phase === "loading"}
        selected={selected}
        page={origin ?? entry.reading.page}
        launch={(request) => {
          void agent.start(draft, request);
          return true;
        }}
      />
    );
  }
  const quotes = useQuotes(file.id, mode, notes.state.doc?.content);
  const modes = <Modes mode={mode} change={changeMode} />;
  useImperativeHandle(
    reveal,
    () => () => {
      // 外部目录和引用自己负责跳转，不能被编辑稿的旧落点覆盖。
      bookmark.current = null;
      setSource(null);
      setMode((v) => (v === "draft" ? "read" : v));
    },
    [],
  );
  useEffect(() => {
    if (!source) return;
    const timer = window.setTimeout(() => setSource(null), 2400);
    return () => window.clearTimeout(timer);
  }, [source]);
  function go(target: number, top: number) {
    bookmark.current = null;
    viewer.current?.scrollToPageArea(
      target,
      { top: top * 100 },
      {
        behavior: window.matchMedia("(prefers-reduced-motion:reduce)").matches ? "auto" : "smooth",
      },
    );
  }
  function changeMode(next: Mode, explicit?: Origin) {
    if (next === mode) return;
    const pdf = viewer.current;
    const viewport = pdf?.getViewportElement() ?? null;
    if (next === "draft") {
      setEntry(enterDraft(viewport, page, bookmark.current));
      bookmark.current = null;
    } else if (mode === "draft") {
      const current = location.current?.(!!explicit);
      const origin = explicit ?? (current?.follow ? current.place.origin : null);
      showSource(pdf, page, origin, !!explicit);
      if (current && viewport) {
        const mark = {
          place: current.place,
          page: origin?.page ?? page,
          top: viewport.scrollTop,
          left: viewport.scrollLeft,
        };
        bookmark.current = mark;
        // EmbedPDF 的滚动请求排在下一帧，只在它之后读一次落点，绝不补滚。
        if (origin)
          requestAnimationFrame(() => {
            if (bookmark.current !== mark || !viewport.isConnected) return;
            mark.top = viewport.scrollTop;
            mark.left = viewport.scrollLeft;
          });
      }
    }
    setSource(explicit?.box ? explicit : null);
    setMode(next);
  }
  return (
    <div
      ref={root}
      className={s.root}
      data-mode={mode}
      data-page={page}
      onKeyDown={(event) => {
        if (
          agent.stage ||
          mode === "read" ||
          event.defaultPrevented ||
          event.nativeEvent.isComposing ||
          !event.currentTarget.contains(event.target as Node)
        )
          return;
        const el = event.target as HTMLElement;
        if (el.closest('input,textarea,select,[contenteditable="true"]')) return;
        if (event.key === "Escape" && mode === "notes") book.reset();
        if (event.metaKey || event.ctrlKey) {
          const key = event.key.toLowerCase();
          const doc = mode === "draft" ? draft.doc : notes.doc;
          if (key === "z" || key === "y" || key === "s") {
            event.preventDefault();
            if (key === "s") void doc.flush();
            else {
              if (mode === "notes") book.reset();
              if (key === "y" || event.shiftKey) doc.redo();
              else doc.undo();
            }
          }
        }
      }}
    >
      <div className={s.viewer} inert={mode === "draft"}>
        <PDFToolbarSlots.Provider
          value={{
            center: modes,
            annotating: mode === "notes",
            below:
              mode === "notes" ? (
                <NotebookBar
                  book={book}
                  title={file.name}
                  go={(m) => go(m.page, m.points[0][1])}
                  actions={
                    <>
                      {notesAgent("illustration")}
                      {notesAgent("notes")}
                      <ExportButton working={notes} title={file.name} />
                    </>
                  }
                />
              ) : null,
          }}
        >
          {children(
            (p) =>
              mode === "notes" ? (
                <InkSurface
                  state={
                    preview.notes
                      ? {
                          ...book.surface,
                          marks: preview.notes.items,
                          disabled: true,
                          pending: preview.pending,
                        }
                      : book.surface
                  }
                  page={p}
                />
              ) : mode === "read" ? (
                <>
                  {source?.page === p.pageNumber && source.box && (
                    <span
                      aria-hidden
                      className={s.source}
                      style={{
                        left: source.box[0] * 100 + "%",
                        top: source.box[1] * 100 + "%",
                        width: (source.box[2] - source.box[0]) * 100 + "%",
                        height: (source.box[3] - source.box[1]) * 100 + "%",
                      }}
                    />
                  )}
                  {quotes
                    .filter((mark) => mark.page === p.pageNumber)
                    .map((mark) => (
                      <PassageHint
                        key={mark.id}
                        mark={mark}
                        active
                        open={(clicked) => {
                          book.surface.inspect(clicked);
                          changeMode("notes");
                        }}
                      />
                    ))}
                </>
              ) : null,
            setPage,
          )}
        </PDFToolbarSlots.Provider>
      </div>
      {mode === "notes" && <NoteDetail book={book} />}
      {mode === "draft" && (
        <DraftDesk
          assistant={draftAgent}
          preview={preview.draft}
          working={draft}
          title={file.name}
          modes={modes}
          locate={(origin) => changeMode("read", origin)}
          entry={entry}
          location={location}
        />
      )}
      {agent.stage && <AgentStage desk={agent} root={root} state={agent.stage} />}
    </div>
  );
}
