import {
  useCallback,
  useImperativeHandle,
  useEffect,
  useState,
  useMemo,
  useRef,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  type ReactNode,
} from "react";
import { Scan, X } from "lucide-react";
import type { FileNode, NormalizedBox } from "@/api";
import type { PDFViewerHandle, PDFViewerPageOverlayProps } from "@/components/extend/pdf-viewer";
import { PDFToolbarSlots } from "@/components/extend/pdf-viewer-slots";
import {
  normalizeNativeRotation,
  roundBox,
  validateVisualBox,
  type AttachedMark,
  type AttachedSelection,
  type StudioPreviewTarget,
} from "@/shell/readingContext";
import { bounds, pagePoint } from "./coordinates";
import { useDocument } from "./document";
import { Action, Modes } from "./Tools";
import type { Mode, Notes, Draft, Origin, Mark, Point } from "./protocol";
import { PassageHint } from "./PassageHint";
import { useQuotes } from "./useQuotes";
import { paperColor, type Ink } from "./ink";
import { InkSurface } from "./InkSurface";
import { NotebookBar, NoteDetail } from "./Notebook";
import { useNotebook } from "./useNotebook";
import { ExportButton } from "./ExportButton";
import { DraftDesk, type DraftLocation } from "./DraftDesk";
import { enterDraft, showSource, type Entry, type ReturnPlace } from "./position";
import type { StudioPreview } from "@/api";
import { committedNoteSteps } from "@/shell/readingContext";
import { useMarkFollow } from "./MarkFollow";
import s from "./Workbench.module.css";

export interface StudioController {
  reloadLayer: (
    kind: "notes" | "draft",
    reveal?: {
      page?: number | null;
      box?: NormalizedBox | null;
      preview?: StudioPreview;
      acceptedSteps?: number[];
    },
  ) => Promise<void>;
  locateBox: (target: Omit<StudioPreviewTarget, "fileId">) => void;
  flushNotes: () => Promise<{ sourceHash: string; version: number } | null>;
}

interface Props {
  file: FileNode;
  viewer: RefObject<PDFViewerHandle | null>;
  reveal: RefObject<(() => void) | null>;
  studioRef?: RefObject<StudioController | null>;
  onPageChange?: (page: number) => void;
  onNotesMetaChange?: (
    meta: { fileId: string; sourceHash: string; version: number } | null,
  ) => void;
  attachedSelection?: AttachedSelection | null;
  onSelectRegion?: (selection: AttachedSelection | null) => void;
  attachedMarks?: readonly AttachedMark[];
  onToggleAttachedMark?: (mark: AttachedMark) => void;
  onPruneAttachedMarks?: (existingIds: ReadonlySet<string>) => void;
  onDraftInChat?: (draft: {
    text: string;
    mark?: AttachedMark;
    selection?: AttachedSelection;
  }) => void;
  draftActions: ReactNode;
  children: (
    overlay: (p: PDFViewerPageOverlayProps) => ReactNode,
    onActivePageChange: (page: number) => void,
    editing: boolean,
  ) => ReactNode;
}

const MARK_KIND_NAMES: Record<Mark["kind"], string> = {
  note: "批注",
  highlight: "高亮",
  box: "方框",
  ellipse: "圈选",
  arrow: "箭头",
  pen: "手绘",
  line: "连线",
  label: "文字",
};

function toAttachedMark(mark: Mark): AttachedMark {
  const { x, y, r, b } = bounds(mark.points);
  const label = mark.text.trim() || mark.quote?.trim() || MARK_KIND_NAMES[mark.kind] || "标记";
  const box: NormalizedBox | undefined = r > x && b > y ? roundBox([x, y, r, b]) : undefined;
  return {
    id: mark.id,
    page: mark.page,
    kind: mark.kind,
    ink: mark.ink,
    label: label.length > 26 ? `${label.slice(0, 25)}…` : label,
    quote: mark.quote || undefined,
    box,
  };
}

/** 单框框选覆盖层：在任意 PDF 页拖出一个未旋转归一化选框，供统一对话与可选单轮读图使用 */
function RegionSelectOverlay({
  page,
  onCommit,
}: {
  page: PDFViewerPageOverlayProps;
  onCommit: (selection: AttachedSelection) => void;
}) {
  const dragRef = useRef<{ pointerId: number; start: Point; current: Point } | null>(null);
  const [draftBox, setDraftBox] = useState<NormalizedBox | null>(null);

  function toPagePoint(e: ReactPointerEvent<HTMLDivElement>): Point {
    return pagePoint(e.clientX, e.clientY, e.currentTarget.getBoundingClientRect(), page.rotation);
  }

  function handlePointerDown(e: ReactPointerEvent<HTMLDivElement>) {
    if (!e.isPrimary || e.button !== 0) return;
    e.stopPropagation();
    e.preventDefault();
    const start = toPagePoint(e);
    dragRef.current = { pointerId: e.pointerId, start, current: start };
    e.currentTarget.setPointerCapture(e.pointerId);
    setDraftBox([start[0], start[1], start[0], start[1]]);
  }

  function handlePointerMove(e: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragRef.current;
    if (!drag || e.pointerId !== drag.pointerId) return;
    e.stopPropagation();
    e.preventDefault();
    drag.current = toPagePoint(e);
    setDraftBox(
      roundBox([
        Math.min(drag.start[0], drag.current[0]),
        Math.min(drag.start[1], drag.current[1]),
        Math.max(drag.start[0], drag.current[0]),
        Math.max(drag.start[1], drag.current[1]),
      ]),
    );
  }

  function cancelDrag() {
    dragRef.current = null;
    setDraftBox(null);
  }

  function handlePointerUp(e: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragRef.current;
    if (!drag || e.pointerId !== drag.pointerId) return;
    e.stopPropagation();
    e.preventDefault();
    const end = toPagePoint(e);
    const rect = e.currentTarget.getBoundingClientRect();
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    cancelDrag();
    const box = roundBox([
      Math.min(drag.start[0], end[0]),
      Math.min(drag.start[1], end[1]),
      Math.max(drag.start[0], end[0]),
      Math.max(drag.start[1], end[1]),
    ]);
    const pxW = (box[2] - box[0]) * rect.width;
    const pxH = (box[3] - box[1]) * rect.height;
    if (pxW < 8 || pxH < 8) return;
    onCommit({
      page: page.pageNumber,
      box,
      nativeRotation: normalizeNativeRotation(page.nativeRotation ?? page.rotation),
      pageWidth: page.pageWidth,
      pageHeight: page.pageHeight,
    });
  }

  const areaOverLimit = draftBox
    ? !validateVisualBox({
        page: page.pageNumber,
        box: draftBox,
        nativeRotation: normalizeNativeRotation(page.nativeRotation ?? page.rotation),
        pageWidth: page.pageWidth,
        pageHeight: page.pageHeight,
      }).ok
    : false;

  return (
    <div
      className={s.regionLayer}
      data-page-region={page.pageNumber}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onPointerCancel={cancelDrag}
      onLostPointerCapture={cancelDrag}
    >
      {draftBox ? (
        <span
          className={s.regionDraft}
          data-warning={areaOverLimit || undefined}
          style={{
            left: `${draftBox[0] * 100}%`,
            top: `${draftBox[1] * 100}%`,
            width: `${(draftBox[2] - draftBox[0]) * 100}%`,
            height: `${(draftBox[3] - draftBox[1]) * 100}%`,
          }}
        />
      ) : null}
    </div>
  );
}

function scrollViewerToNormalized(
  viewerRef: RefObject<PDFViewerHandle | null>,
  targetPage: number,
  topNormalized: number,
) {
  const pdf = viewerRef.current;
  if (!pdf) return;
  const behavior: ScrollBehavior = window.matchMedia("(prefers-reduced-motion:reduce)").matches
    ? "auto"
    : "smooth";
  pdf.scrollToPageArea(
    targetPage,
    { top: Math.max(0, Math.min(100, topNormalized * 100)) },
    { behavior },
  );
}

/** 按文件挂载。所有 Agent 能力统一收拢到左侧自然对话入口，此处仅保留阅读、手动批注、手工编辑与选区采集。 */
export function Workbench({
  file,
  viewer,
  reveal,
  studioRef,
  onPageChange,
  onNotesMetaChange,
  attachedSelection,
  onSelectRegion,
  attachedMarks = [],
  onToggleAttachedMark,
  onPruneAttachedMarks,
  onDraftInChat,
  children,
  draftActions,
}: Props) {
  const [mode, setMode] = useState<Mode>("read");
  const [page, setPage] = useState(1);
  const [pickingRegion, setPickingRegion] = useState(false);
  const [quotesRefresh, setQuotesRefresh] = useState(0);
  const [entry, setEntry] = useState<Entry>({ reading: { page: 1 } });
  const [source, setSource] = useState<Origin | null>(null);
  const [locatedBox, setLocatedBox] = useState<{
    page: number;
    box: NormalizedBox;
    outline?: StudioPreviewTarget["outline"];
    pulse?: number;
  } | null>(null);
  const bookmark = useRef<ReturnPlace | null>(null);
  const location = useRef<DraftLocation | null>(null);
  const notes = useDocument<Notes>(file.id, "notes", mode === "notes");
  const draft = useDocument<Draft>(file.id, "draft", mode === "draft");
  const root = useRef<HTMLDivElement>(null);
  const book = useNotebook(notes);
  const quotes = useQuotes(file.id, mode, notes.state.doc?.content, quotesRefresh);
  const {
    active: followActive,
    filterMarks,
    start: startFollow,
    cancel: cancelFollow,
    begin: beginFollow,
    isCurrent: isFollowCurrent,
  } = useMarkFollow(viewer, file.id);

  const chatMarkIds = useMemo(() => attachedMarks.map((item) => item.id), [attachedMarks]);

  const handleActivePageChange = useCallback(
    (nextPage: number) => {
      setPage(nextPage);
      onPageChange?.(nextPage);
    },
    [onPageChange],
  );

  // 同步当前打开的 notes 图层来源版本与图层号，供统一对话按需携带
  const notesSnapshot = notes.state.doc;
  useEffect(() => {
    if (!notesSnapshot) return;
    onNotesMetaChange?.({
      fileId: notesSnapshot.file_id,
      sourceHash: notesSnapshot.source_hash,
      version: notesSnapshot.version,
    });
  }, [notesSnapshot, onNotesMetaChange]);

  // 手动删掉批注后同步清掉对话输入区里已失效的引用
  const notesItems = notesSnapshot?.content.items;
  useEffect(() => {
    if (!notesItems || !onPruneAttachedMarks) return;
    onPruneAttachedMarks(new Set(notesItems.map((item) => item.id)));
  }, [notesItems, onPruneAttachedMarks]);

  useEffect(() => {
    if (!source) return;
    const timer = window.setTimeout(() => setSource(null), 2400);
    return () => window.clearTimeout(timer);
  }, [source]);

  useEffect(() => {
    if (!locatedBox) return;
    const timer = window.setTimeout(() => setLocatedBox(null), 2400);
    return () => window.clearTimeout(timer);
  }, [locatedBox]);

  function go(target: number, top: number) {
    bookmark.current = null;
    scrollViewerToNormalized(viewer, target, top);
  }

  function changeMode(next: Mode, explicit?: Origin) {
    if (next === mode) return;
    setPickingRegion(false);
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

  useImperativeHandle(
    reveal,
    () => () => {
      cancelFollow();
      bookmark.current = null;
      setSource(null);
      setPickingRegion(false);
      setMode((v) => (v === "draft" ? "read" : v));
    },
    [cancelFollow],
  );

  useImperativeHandle(
    studioRef,
    () => ({
      reloadLayer: async (kind, targetReveal) => {
        const token = beginFollow(
          kind === "notes" ? targetReveal?.preview : undefined,
          targetReveal?.acceptedSteps,
        );
        setPickingRegion(false);
        if (kind === "notes") {
          book.reset();
          try {
            await notes.doc.open(true);
          } catch (error) {
            if (isFollowCurrent(token)) cancelFollow();
            throw error;
          }
          setQuotesRefresh((count) => count + 1);
          const fresh = notes.doc.get().doc;
          if (fresh) {
            onNotesMetaChange?.({
              fileId: fresh.file_id,
              sourceHash: fresh.source_hash,
              version: fresh.version,
            });
          }
          if (!isFollowCurrent(token)) return;
          setMode("notes");
          const preview = targetReveal?.preview;
          const steps =
            fresh &&
            preview &&
            fresh.file_id === preview.file_id &&
            fresh.version === preview.version + 1
              ? committedNoteSteps(preview, targetReveal?.acceptedSteps, fresh.content.items)
              : [];
          if (steps.length > 0) {
            bookmark.current = null;
            setLocatedBox(null);
            startFollow(steps);
            return;
          }
          startFollow([]);
          if (targetReveal?.page) {
            const targetPage = targetReveal.page;
            const top = targetReveal.box ? targetReveal.box[1] : 0;
            requestAnimationFrame(() => {
              if (!isFollowCurrent(token)) return;
              bookmark.current = null;
              scrollViewerToNormalized(viewer, targetPage, top);
            });
            if (targetReveal.box) {
              setLocatedBox({ page: targetPage, box: targetReveal.box });
            }
          }
        } else {
          await draft.doc.open(true);
          if (!isFollowCurrent(token)) return;
          setMode("draft");
        }
      },
      locateBox: (target) => {
        cancelFollow();
        setPickingRegion(false);
        if (target.kind === "draft" && !target.box) {
          setMode("draft");
          return;
        }
        setMode((currentMode) => (currentMode === "draft" ? "notes" : currentMode));
        const top = target.box ? target.box[1] : 0;
        requestAnimationFrame(() => {
          bookmark.current = null;
          scrollViewerToNormalized(viewer, target.page, top);
        });
        const { page, box, outline } = target;
        // 连续定位时重启同一页的淡出，避免后一次沿用上一次的透明度。
        setLocatedBox((last) =>
          box ? { page, box, outline, pulse: (last?.pulse ?? 0) + 1 } : null,
        );
      },
      flushNotes: async () => {
        const synced = await notes.doc.flush(true);
        if (synced) {
          return { sourceHash: synced.source_hash, version: synced.version };
        }
        const phase = notes.doc.get().phase;
        if (phase === "closed" || (phase === "error" && !notes.doc.changed())) {
          await notes.doc.open();
          const state = notes.doc.get();
          return state.phase === "ready" && state.doc
            ? { sourceHash: state.doc.source_hash, version: state.doc.version }
            : null;
        }
        return null;
      },
    }),
    [
      beginFollow,
      book,
      cancelFollow,
      draft.doc,
      isFollowCurrent,
      notes.doc,
      onNotesMetaChange,
      startFollow,
      viewer,
    ],
  );

  const handleToggleMark = useCallback(
    (mark: Mark) => {
      onToggleAttachedMark?.(toAttachedMark(mark));
    },
    [onToggleAttachedMark],
  );

  const handleDraftMarkInChat = useCallback(
    (mark: Mark) => {
      if (!onDraftInChat) return;
      const attached = toAttachedMark(mark);
      onDraftInChat({
        text: `请帮我分析第 ${mark.page} 页这处批注：`,
        mark: attached,
      });
    },
    [onDraftInChat],
  );

  const handleCommitRegion = useCallback(
    (selection: AttachedSelection) => {
      setPickingRegion(false);
      onSelectRegion?.(selection);
      // 选区必传 source_hash：若 notes 图层尚未打开，自动静默拉一次元数据拿 source_hash
      if (!notes.doc.get().doc) {
        void notes.doc.open();
      }
    },
    [notes.doc, onSelectRegion],
  );

  const modes = (
    <div className={s.modeRow}>
      <Modes mode={mode} change={changeMode} />
      {mode !== "draft" && onSelectRegion ? (
        <Action
          label={pickingRegion ? "退出框选（Esc）" : "框选区域给对话"}
          current={pickingRegion}
          onClick={() => setPickingRegion((active) => !active)}
        >
          <Scan />
        </Action>
      ) : null}
    </div>
  );

  return (
    <div
      ref={root}
      className={s.root}
      data-mode={mode}
      data-page={page}
      onWheelCapture={cancelFollow}
      onPointerDownCapture={cancelFollow}
      onKeyDownCapture={cancelFollow}
      onKeyDown={(event) => {
        if (event.key === "Escape" && pickingRegion) {
          event.preventDefault();
          setPickingRegion(false);
          return;
        }
        if (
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
            selectingRegion: pickingRegion,
            below:
              mode === "notes" ? (
                <NotebookBar
                  book={book}
                  title={file.name}
                  go={(m) => go(m.page, m.points[0][1])}
                  chatMarkIds={chatMarkIds}
                  onToggleChatMark={onToggleAttachedMark ? handleToggleMark : undefined}
                  actions={<ExportButton working={notes} title={file.name} />}
                />
              ) : null,
          }}
        >
          {children(
            (p) => (
              <>
                {mode === "notes" ? (
                  <InkSurface
                    state={{
                      ...book.surface,
                      marks: filterMarks(book.surface.marks),
                      disabled: book.surface.disabled || pickingRegion,
                      chatMarkIds,
                      onToggleChatMark: onToggleAttachedMark ? handleToggleMark : undefined,
                    }}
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
                    {filterMarks(quotes)
                      .filter((mark) => mark.page === p.pageNumber)
                      .map((mark) => (
                        <PassageHint
                          key={mark.id}
                          mark={mark}
                          active={!pickingRegion}
                          open={(clicked) => {
                            book.surface.inspect(clicked);
                            changeMode("notes");
                          }}
                        />
                      ))}
                  </>
                ) : null}

                {attachedSelection?.box && attachedSelection.page === p.pageNumber ? (
                  <span
                    aria-hidden="true"
                    className={s.attachedSelection}
                    data-chat-selection="true"
                    data-chat-file-id={file.id}
                    style={{
                      left: `${attachedSelection.box[0] * 100}%`,
                      top: `${attachedSelection.box[1] * 100}%`,
                      width: `${(attachedSelection.box[2] - attachedSelection.box[0]) * 100}%`,
                      height: `${(attachedSelection.box[3] - attachedSelection.box[1]) * 100}%`,
                    }}
                  />
                ) : null}

                {mode === "notes" && followActive?.page === p.pageNumber ? followActive.node : null}

                {locatedBox && locatedBox.page === p.pageNumber ? (
                  <span
                    aria-hidden="true"
                    className={s.source}
                    key={locatedBox.pulse}
                    data-preview={locatedBox.outline?.shape}
                    style={{
                      color: locatedBox.outline?.ink
                        ? paperColor(locatedBox.outline.ink as Ink)
                        : undefined,
                      left: `${locatedBox.box[0] * 100}%`,
                      top: `${locatedBox.box[1] * 100}%`,
                      width: `${(locatedBox.box[2] - locatedBox.box[0]) * 100}%`,
                      height: `${(locatedBox.box[3] - locatedBox.box[1]) * 100}%`,
                    }}
                  />
                ) : null}

                {pickingRegion ? (
                  <RegionSelectOverlay page={p} onCommit={handleCommitRegion} />
                ) : null}
              </>
            ),
            handleActivePageChange,
            mode === "draft",
          )}
        </PDFToolbarSlots.Provider>
      </div>
      {pickingRegion ? (
        <button
          type="button"
          className={s.regionHint}
          aria-label="取消框选区域"
          onClick={() => setPickingRegion(false)}
        >
          <span>在页面上拖动框选单个区域，按 Esc 取消</span>
          <X size={13} aria-hidden="true" />
        </button>
      ) : null}
      {mode === "notes" && (
        <NoteDetail
          book={book}
          chatMarkIds={chatMarkIds}
          onToggleChatMark={onToggleAttachedMark ? handleToggleMark : undefined}
          onDraftMarkInChat={onDraftInChat ? handleDraftMarkInChat : undefined}
        />
      )}
      {mode === "draft" && (
        <DraftDesk
          working={draft}
          title={file.name}
          modes={modes}
          actions={draftActions}
          locate={(origin) => changeMode("read", origin)}
          entry={entry}
          location={location}
          onDraftInChat={
            onDraftInChat
              ? ({ page: targetPage, quote }) =>
                  onDraftInChat({
                    text: `请帮我修改第 ${targetPage} 页这段稿件：`,
                    selection: quote
                      ? {
                          page: targetPage,
                          quote,
                          nativeRotation: 0,
                          pageWidth: 612,
                          pageHeight: 792,
                        }
                      : undefined,
                  })
              : undefined
          }
        />
      )}
    </div>
  );
}
