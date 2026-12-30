/** 阅读区面板：有文件时铺阅读器，没文件时是安静的空阅读台 */
import { lazy, Suspense, useCallback, useEffect, useRef, useState, type RefObject } from "react";
import * as Popover from "@radix-ui/react-popover";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { Workbench, type StudioController } from "@/studio/Workbench";
import { paperColor } from "@/studio/ink";
import type { BlocksPayload, FileNode } from "@/api";
import type { AttachedMark, AttachedSelection } from "./readingContext";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import type {
  PDFViewerHandle,
  PDFViewerPageOverlayProps,
  PDFViewerProps,
} from "@/components/extend/pdf-viewer";
import { pageBoxPercent } from "./geometry";
import { isMarkdown } from "./markdownSource";
import { MarkdownReader } from "./MarkdownReader";
import { MetaRestoreGlyph } from "./ReaderGlyphs";
import { READER_MOTION, usePressFeedback, useSyncCardToHostWidth } from "./readerMotion";
import type { RefHighlight } from "./refs";
import styles from "./ReaderPanel.module.css";

const PDFViewer = lazy<React.ComponentType<PDFViewerProps & React.RefAttributes<PDFViewerHandle>>>(
  () =>
    import("@/components/extend/pdf-viewer")
      .then(({ PDFViewer }) => ({ default: PDFViewer }))
      .catch(() => ({
        default: ({ toolbarActions }: PDFViewerProps) => (
          <div role="alert" className={styles.emptyStage}>
            {toolbarActions}
            阅读器加载失败，请刷新后重试。
          </div>
        ),
      })),
);

export interface ReaderPanelProps {
  start: React.ReactNode;
  reading: FileNode | null;
  blocks: BlocksPayload | null;
  loadFailed: boolean;
  src: string;
  /** 目录面板点条目时用它跳转 */
  viewerRef: RefObject<PDFViewerHandle | null>;
  revealPdf: RefObject<(() => void) | null>;
  /** 滚动容器交给上层，目录跟随滚动要量页的位置 */
  onViewportReady: (element: HTMLDivElement | null) => void;
  /** 引用定位到的原文范围，换文件时上层会清空 */
  highlight: RefHighlight | null;
  meta: (close: () => void) => React.ReactNode;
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
}

/**
 * 单页上的引用证据落点：
 * - 常驻轻壳让 AnimatePresence 能完整播放退场与连续点击的无缝交接
 * - 严格沿用 pageBoxPercent 坐标，不改动任何定位与旋转算法
 */
function PageRefOverlay({
  pageNumber,
  highlight,
}: {
  pageNumber: number;
  highlight: RefHighlight | null;
}) {
  const reduced = useReducedMotion();
  const box =
    highlight && highlight.page === pageNumber && highlight.bbox && highlight.frame
      ? pageBoxPercent(highlight.bbox, highlight.frame, highlight.rotation)
      : null;

  return (
    <AnimatePresence>
      {highlight && box ? (
        <motion.div
          key={highlight.token}
          className={styles.refOverlay}
          data-ref-highlight={pageNumber}
          aria-hidden="true"
          style={{
            ...(highlight.ink ? { "--ref-mark-ink": paperColor(highlight.ink) } : {}),
            left: `${box.left}%`,
            top: `${box.top}%`,
            width: `${box.width}%`,
            height: `${box.height}%`,
          }}
          initial={{ opacity: 1 }}
          animate={{ opacity: 1 }}
          exit={
            reduced
              ? { opacity: 0, transition: { duration: 0 } }
              : { opacity: 0, transition: READER_MOTION.exit }
          }
        >
          <motion.span
            className={styles.refWash}
            initial={reduced ? { opacity: 1, scaleX: 1 } : { opacity: 0.25, scaleX: 0.08 }}
            animate={{ opacity: 1, scaleX: 1 }}
            transition={reduced ? { duration: 0 } : READER_MOTION.highlightIn}
          />
          <motion.span
            className={styles.refRule}
            initial={reduced ? { opacity: 1, scaleX: 1 } : { opacity: 0, scaleX: 0 }}
            animate={{ opacity: 1, scaleX: 1 }}
            transition={reduced ? { duration: 0 } : READER_MOTION.highlightIn}
          />
          <motion.span
            className={styles.refAnchor}
            initial={reduced ? { opacity: 1, scaleY: 1 } : { opacity: 0, scaleY: 0.2 }}
            animate={{ opacity: 1, scaleY: 1 }}
            exit={reduced ? { opacity: 0 } : { opacity: 0, scaleY: 0.4 }}
            transition={reduced ? { duration: 0 } : READER_MOTION.snappy}
          />
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}

function MetaTrigger({
  floating,
  label,
  open,
}: {
  floating: boolean;
  label: string;
  open: boolean;
}) {
  const reduced = useReducedMotion();
  const [hovered, setHovered] = useState(false);
  const [pressed, pressHandlers] = usePressFeedback(false);

  return (
    <Tooltip content={label} side={floating ? "left" : "bottom"}>
      <Popover.Trigger asChild>
        <motion.button
          type="button"
          className={
            floating ? `${styles.restoreBtn} ${styles.restoreBtnFloating}` : styles.restoreBtn
          }
          aria-label={label}
          animate={{ scale: reduced ? 1 : pressed ? 0.92 : 1 }}
          transition={READER_MOTION.press}
          onPointerEnter={() => setHovered(true)}
          onPointerLeave={() => {
            setHovered(false);
            pressHandlers.onPointerLeave();
          }}
          onPointerDown={pressHandlers.onPointerDown}
          onPointerUp={pressHandlers.onPointerUp}
          onPointerCancel={pressHandlers.onPointerCancel}
          onKeyDown={pressHandlers.onKeyDown}
          onKeyUp={pressHandlers.onKeyUp}
          onBlur={() => {
            setHovered(false);
            pressHandlers.onBlur();
          }}
        >
          <MetaRestoreGlyph hinted={open || hovered || pressed} />
          <span>{floating ? label : "目录"}</span>
        </motion.button>
      </Popover.Trigger>
    </Tooltip>
  );
}

/** 阅读区本体，文件名与工具由阅读器工具栏承担，目录与文献信息从工具栏右端打开 */
export function ReaderPanel({
  start,
  reading,
  blocks,
  loadFailed,
  src,
  viewerRef,
  revealPdf,
  onViewportReady,
  highlight,
  meta,
  studioRef,
  onPageChange,
  onNotesMetaChange,
  attachedSelection,
  onSelectRegion,
  attachedMarks,
  onToggleAttachedMark,
  onPruneAttachedMarks,
  onDraftInChat,
}: ReaderPanelProps) {
  const [metaOpen, setMetaOpen] = useState(false);
  const reduced = useReducedMotion();
  const label = reading ? "目录与文献信息" : "项目概览";
  const metaTrigger = (floating = false) => (
    <MetaTrigger floating={floating} label={label} open={metaOpen} />
  );
  const cardRef = useRef<HTMLElement>(null);
  useSyncCardToHostWidth(cardRef, 180);
  // 哪一份 src 的文档已经挂上；换文件后要等新的 onDocumentLoadSuccess
  const [readySrc, setReadySrc] = useState<string | null>(null);

  /**
   * 滚动容器要等阅读器把文档挂上之后才存在，onDocumentLoadSuccess 那一刻拿到的是 null，
   * 所以按帧找一次，找到就交出去；换了文档还要重新找，容器可能整个重建。
   */
  useEffect(() => {
    if (reading && isMarkdown(reading.name)) return;
    if (!reading || readySrc !== src) {
      onViewportReady(null);
      return;
    }
    let frame = 0;
    const poll = () => {
      const element = viewerRef.current?.getViewportElement() ?? null;
      if (element) {
        onViewportReady(element);
        return;
      }
      frame = window.requestAnimationFrame(poll);
    };
    poll();
    return () => {
      if (frame !== 0) window.cancelAnimationFrame(frame);
    };
  }, [reading, readySrc, src, viewerRef, onViewportReady]);

  // 只给命中页画行框：百分比定位，阅读器缩放时页尺寸变了但比例不变
  const renderOverlay = useCallback(
    ({ pageNumber }: PDFViewerPageOverlayProps) => (
      <PageRefOverlay pageNumber={pageNumber} highlight={highlight} />
    ),
    [highlight],
  );

  return (
    <main ref={cardRef} className={`card ${styles.card}`} aria-label="阅读区">
      <Popover.Root open={metaOpen} onOpenChange={setMetaOpen}>
        {reading && isMarkdown(reading.name) ? (
          <div className={styles.stage}>
            <MarkdownReader
              key={`${reading.id}:${reading.parse_revision}`}
              file={reading}
              doc={blocks}
              failed={loadFailed}
              onViewportReady={onViewportReady}
              highlight={highlight}
              actions={metaTrigger()}
            />
          </div>
        ) : reading ? (
          <div className={styles.stage}>
            <Workbench
              draftActions={metaTrigger()}
              key={reading.id}
              file={reading}
              viewer={viewerRef}
              reveal={revealPdf}
              studioRef={studioRef}
              onPageChange={onPageChange}
              onNotesMetaChange={onNotesMetaChange}
              attachedSelection={attachedSelection}
              onSelectRegion={onSelectRegion}
              attachedMarks={attachedMarks}
              onToggleAttachedMark={onToggleAttachedMark}
              onPruneAttachedMarks={onPruneAttachedMarks}
              onDraftInChat={onDraftInChat}
            >
              {(overlay, activePage, editing) => (
                <Suspense
                  fallback={
                    <div role="status" className={styles.emptyStage}>
                      {!editing && metaTrigger(true)}
                      正在打开文献…
                    </div>
                  }
                >
                  <PDFViewer
                    ref={viewerRef}
                    src={src}
                    fileName={reading.name}
                    showUpload={false}
                    /* 阅读区是主体：默认按卡宽铺满，窗口窄了也不出现横向裁切 */
                    defaultZoom="fit-width"
                    className="viewer"
                    toolbarActions={editing ? null : metaTrigger()}
                    onActivePageChange={activePage}
                    renderPageOverlay={(props) => (
                      <>
                        {renderOverlay(props)}
                        {overlay(props)}
                      </>
                    )}
                    onDocumentLoadSuccess={() => {
                      // 新文档真正挂上才放行；容器由上面的轮询等这个信号后再交出去
                      setReadySrc(src);
                    }}
                  />
                </Suspense>
              )}
            </Workbench>
          </div>
        ) : (
          <div className={styles.emptyStage}>
            {metaTrigger(true)}
            {start}
          </div>
        )}
        <Popover.Portal>
          <Popover.Content asChild align="end" sideOffset={10} collisionPadding={12}>
            <motion.div
              aria-label={label}
              className={styles.meta}
              initial={reduced ? false : { opacity: 0, y: -4 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.14, ease: "easeOut" }}
            >
              {meta(() => setMetaOpen(false))}
            </motion.div>
          </Popover.Content>
        </Popover.Portal>
      </Popover.Root>
    </main>
  );
}
