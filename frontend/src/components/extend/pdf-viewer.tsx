"use client";

import * as React from "react";
import { createPluginRegistration, refreshPages } from "@embedpdf/core";
import { EmbedPDF, useRegistry } from "@embedpdf/core/react";
import type { PdfDocumentObject, PdfEngine, Rect, Rotation } from "@embedpdf/models";
import {
  DocumentManagerPluginPackage,
  useActiveDocument,
  useDocumentManagerCapability,
} from "@embedpdf/plugin-document-manager/react";
import {
  GlobalPointerProvider,
  InteractionManagerPluginPackage,
  PagePointerProvider,
} from "@embedpdf/plugin-interaction-manager/react";
import { RenderLayer, RenderPluginPackage } from "@embedpdf/plugin-render/react";
import { Rotate, RotatePluginPackage } from "@embedpdf/plugin-rotate/react";
import {
  ScrollPluginPackage,
  ScrollStrategy,
  useScroll,
  useScrollPlugin,
  type PageLayout,
  type ScrollerLayout,
  type VirtualItem,
} from "@embedpdf/plugin-scroll/react";
import { SearchLayer, SearchPluginPackage, useSearch } from "@embedpdf/plugin-search/react";
import {
  CopyToClipboard,
  SelectionPluginPackage,
  useSelectionCapability,
  useSelectionPlugin,
} from "@embedpdf/plugin-selection/react";
import {
  ThumbImg,
  ThumbnailPluginPackage,
  useThumbnailCapability,
  useThumbnailPlugin,
  type ThumbMeta,
} from "@embedpdf/plugin-thumbnail/react";
import { TilingLayer, TilingPluginPackage } from "@embedpdf/plugin-tiling/react";
import {
  useIsViewportGated,
  useViewportCapability,
  useViewportElement,
  useViewportRef,
  ViewportElementContext,
  ViewportPluginPackage,
} from "@embedpdf/plugin-viewport/react";
import { useZoom, ZoomMode, ZoomPluginPackage } from "@embedpdf/plugin-zoom/react";
import { flushSync } from "react-dom";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  Check,
  ChevronDown,
  ChevronUp,
  Download,
  Ellipsis,
  LoaderCircle,
  Search,
  Upload,
  X,
} from "lucide-react";

import { getPdfSourceUrl, loadSharedPdfEngine } from "@/lib/pdf-thumbnail-utils";
import { cn } from "@/lib/utils";
import { DropdownMenu, type DropdownItem } from "@/components/arc/dropdown-menu/dropdown-menu";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import { ScrollArea } from "@/components/ui/scroll-area";
import {
  DocumentViewerSidebarSkeleton,
  DocumentViewerThumbnailSidebar,
  useElementWidth,
  useInlineThumbnailSidebar,
} from "@/components/extend/document-viewer-sidebar";
import {
  RotateGlyph,
  SearchStatusGlyph,
  ThumbnailsToggleGlyph,
  ZoomStepGlyph,
} from "@/shell/ReaderGlyphs";
import { READER_MOTION, usePressFeedback } from "@/shell/readerMotion";
import { PDFToolbarSlots } from "./pdf-viewer-slots";
import styles from "./pdf-viewer.module.css";

export type PDFViewerPageOverlayProps = {
  pageNumber: number;
  pageWidth: number;
  pageHeight: number;
  scale: number;
  rotation: number;
  /** PDF 原文件页内原生旋转角（0/90/180/270），不随阅读器临时旋转按钮变化 */
  nativeRotation?: number;
};
export type PDFViewerHandle = {
  scrollToPage: (pageNumber: number, options?: ScrollIntoViewOptions) => void;
  scrollToPageArea: (
    pageNumber: number,
    area: {
      top: number;
      left?: number;
      width?: number;
      height?: number;
    },
    options?: ScrollToOptions,
  ) => void;
  getViewportElement: () => HTMLDivElement | null;
};
export type PDFViewerScrollAreaViewportResolver = (
  container: HTMLDivElement,
) => HTMLDivElement | null;
export type PDFViewerZoomLevel = number | "fit-page" | "fit-width" | "automatic";
export type PDFViewerProps = {
  className?: string;
  defaultZoom?: PDFViewerZoomLevel;
  /** Optional name for PDF downloads. */
  fileName?: string;
  resolveScrollAreaViewport?: PDFViewerScrollAreaViewportResolver;
  showDownload?: boolean;
  showToolbar?: boolean;
  showRotateControls?: boolean;
  showUpload?: boolean;
  /**
   * A path, URL, PDF data URL, or raw base64 string.
   * Raw base64 is recognized by the encoded %PDF- header.
   */
  src?: string;
  toolbarActions?: React.ReactNode;
  pageClassName?: (pageNumber: number) => string | undefined;
  renderPageOverlay?: (props: PDFViewerPageOverlayProps) => React.ReactNode;
  onActivePageChange?: (pageNumber: number) => void;
  onDocumentLoadSuccess?: (numPages: number) => void;
  onPdfUpload?: (file: File) => void;
  onPagePointerDown?: (event: React.PointerEvent<HTMLDivElement>, pageNumber: number) => void;
  onPagePointerMove?: (event: React.PointerEvent<HTMLDivElement>, pageNumber: number) => void;
  onPagePointerUp?: (event: React.PointerEvent<HTMLDivElement>, pageNumber: number) => void;
  onPagePointerCancel?: (event: React.PointerEvent<HTMLDivElement>, pageNumber: number) => void;
};
const DEFAULT_ZOOM = 1;
const ZOOM_OPTIONS = [0.1, 0.25, 0.5, 0.75, 1, 1.25, 1.5, 2];
const PAGE_GAP = 24;
const THUMBNAIL_PAGE_WIDTH = 92;
const THUMBNAIL_IMAGE_PADDING = 8;
const THUMBNAIL_WIDTH = THUMBNAIL_PAGE_WIDTH + THUMBNAIL_IMAGE_PADDING * 2;
const THUMBNAIL_LABEL_HEIGHT = 24;
const THUMBNAIL_GAP = 12;
const THUMBNAIL_PANE_PADDING_Y = 16;
const THUMBNAIL_SIDEBAR_WIDTH_CLASS = "w-40";
const THUMBNAIL_SIDEBAR_CLOSED_CLASS = "-ml-40";
const PAGE_BASE_RENDER_MAX_SCALE = 1;
const PAGE_BASE_RENDER_DPR = 1;
const PDF_SEARCH_DEBOUNCE_MS = 300;
const TEXT_SELECTION_BACKGROUND = "rgba(59, 130, 246, 0.16)";
const COMPACT_ROTATE_BREAKPOINT = 580;
const COMPACT_ZOOM_BREAKPOINT = 370;
const DEFAULT_SCROLL_AREA_VIEWPORT_SELECTOR = '[data-slot="scroll-area-viewport"]';
const ZOOM_MODE_LABELS: Record<ZoomMode, string> = {
  [ZoomMode.FitWidth]: "适合页宽",
  [ZoomMode.FitPage]: "适合整页",
  [ZoomMode.Automatic]: "自动缩放",
};
const ZOOM_MODES: readonly ZoomMode[] = [ZoomMode.FitWidth, ZoomMode.FitPage, ZoomMode.Automatic];
function toZoomLevel(level: PDFViewerZoomLevel): ZoomMode | number {
  if (level === "fit-page") return ZoomMode.FitPage;
  if (level === "fit-width") return ZoomMode.FitWidth;
  if (level === "automatic") return ZoomMode.Automatic;
  return level;
}
function isZoomMode(value: unknown): value is ZoomMode {
  return value === ZoomMode.FitPage || value === ZoomMode.FitWidth || value === ZoomMode.Automatic;
}
function resolveDefaultScrollAreaViewport(container: HTMLDivElement) {
  return container.querySelector<HTMLDivElement>(DEFAULT_SCROLL_AREA_VIEWPORT_SELECTOR);
}
const PDFViewerScrollAreaResolverContext = React.createContext<PDFViewerScrollAreaViewportResolver>(
  resolveDefaultScrollAreaViewport,
);
type PageRotationDeltas = Map<number, Rotation>;
type ThumbnailSelectionMode = "replace" | "toggle" | "range";
function getPageIndexRange(from: number, to: number): Set<number> {
  const start = Math.min(from, to);
  const end = Math.max(from, to);
  const range = new Set<number>();
  for (let pageIndex = start; pageIndex <= end; pageIndex += 1) {
    range.add(pageIndex);
  }
  return range;
}
function arePageIndexSetsEqual(left: Set<number>, right: Set<number>) {
  if (left.size !== right.size) return false;
  for (const value of left) {
    if (!right.has(value)) return false;
  }
  return true;
}
function normalizeRotation(rotation: number): Rotation {
  return ((rotation % 4) + 4) % 4;
}
function useSharedPdfEngine() {
  const [engine, setEngine] = React.useState<PdfEngine | null>(null);
  const [error, setError] = React.useState<Error | null>(null);
  React.useEffect(() => {
    let cancelled = false;
    loadSharedPdfEngine().then(
      (loadedEngine) => {
        if (!cancelled) setEngine(loadedEngine);
      },
      (loadError: Error) => {
        if (!cancelled) setError(loadError);
      },
    );
    return () => {
      cancelled = true;
    };
  }, []);
  return { engine, error };
}
function rotationToDegrees(rotation: Rotation) {
  return (rotation as number) * 90;
}
function normalizeDegrees(rotation: number) {
  return ((rotation % 360) + 360) % 360;
}
function ensurePdfExtension(fileName: string) {
  return fileName.toLowerCase().endsWith(".pdf") ? fileName : `${fileName}.pdf`;
}
function getPdfDownloadFileName(fileName: string | undefined, src: string) {
  if (fileName?.trim()) return ensurePdfExtension(fileName.trim());
  if (/^data:/i.test(src)) return "document.pdf";
  const pathname = src.split(/[?#]/)[0] ?? "";
  const rawName = pathname.split("/").pop() || "document.pdf";
  try {
    return ensurePdfExtension(decodeURIComponent(rawName));
  } catch {
    return ensurePdfExtension(rawName);
  }
}
function getRotatedPdfDownloadFileName(fileName: string) {
  return fileName.replace(/\.pdf$/i, "-rotated.pdf");
}
function downloadBlob(blob: Blob, fileName: string) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = fileName;
  anchor.rel = "noopener";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}
async function downloadPdfWithPageRotations({
  fileName,
  pageRotationDeltas,
  src,
}: {
  fileName: string;
  pageRotationDeltas: PageRotationDeltas;
  src: string;
}) {
  const response = await fetch(src);
  if (!response.ok) {
    throw new Error(`Failed to download PDF (${response.status})`);
  }
  if (pageRotationDeltas.size === 0) {
    downloadBlob(await response.blob(), fileName);
    return;
  }
  const [{ PDFDocument, degrees }, pdfBytes] = await Promise.all([
    import("pdf-lib"),
    response.arrayBuffer(),
  ]);
  const pdfDocument = await PDFDocument.load(pdfBytes);
  pdfDocument.getPages().forEach((page, pageIndex) => {
    const rotationDelta = pageRotationDeltas.get(pageIndex);
    if (!rotationDelta) return;
    page.setRotation(
      degrees(normalizeDegrees(page.getRotation().angle + rotationToDegrees(rotationDelta))),
    );
  });
  const nextPdfBytes = await pdfDocument.save();
  const nextPdfBuffer = new ArrayBuffer(nextPdfBytes.byteLength);
  new Uint8Array(nextPdfBuffer).set(nextPdfBytes);
  downloadBlob(
    new Blob([nextPdfBuffer], { type: "application/pdf" }),
    getRotatedPdfDownloadFileName(fileName),
  );
}
function getThumbnailMetaForPage({
  page,
  pageIndex,
  rotation,
  width,
  imagePadding,
  labelHeight,
  top,
}: {
  page: PdfDocumentObject["pages"][number];
  pageIndex: number;
  rotation: Rotation;
  width: number;
  imagePadding: number;
  labelHeight: number;
  top: number;
}): ThumbMeta {
  const innerWidth = Math.max(1, width - imagePadding * 2);
  const pageWidth = rotation % 2 === 1 ? page.size.height : page.size.width;
  const pageHeight = rotation % 2 === 1 ? page.size.width : page.size.height;
  const imageHeight = Math.round(innerWidth * (pageHeight / pageWidth));
  const wrapperHeight = imagePadding + imageHeight + imagePadding + labelHeight;
  return {
    pageIndex,
    width: innerWidth,
    height: imageHeight,
    wrapperHeight,
    top,
    labelHeight,
    padding: imagePadding,
  };
}
function buildThumbnailLayout({
  basePageRotations,
  pageRotationDeltas,
  pdfDocument,
  width,
  gap,
  imagePadding,
  labelHeight,
  paddingY,
}: {
  basePageRotations: Rotation[];
  pageRotationDeltas: PageRotationDeltas;
  pdfDocument: PdfDocumentObject | null;
  width: number;
  gap: number;
  imagePadding: number;
  labelHeight: number;
  paddingY: number;
}) {
  if (!pdfDocument) return null;
  let top = paddingY;
  const items = pdfDocument.pages.map((page, pageIndex) => {
    const basePageRotation = basePageRotations[pageIndex] ?? normalizeRotation(page.rotation);
    const pageRotation = normalizeRotation(
      basePageRotation + (pageRotationDeltas.get(pageIndex) ?? 0),
    );
    const meta = getThumbnailMetaForPage({
      page,
      pageIndex,
      rotation: pageRotation,
      width,
      imagePadding,
      labelHeight,
      top,
    });
    top += meta.wrapperHeight + gap;
    return meta;
  });
  return {
    items,
    totalHeight: items.length ? top - gap + paddingY : paddingY * 2,
  };
}
function getVisibleThumbnailItems({
  buffer,
  clientHeight,
  items,
  scrollTop,
}: {
  buffer: number;
  clientHeight: number;
  items: ThumbMeta[];
  scrollTop: number;
}) {
  if (items.length === 0) return [];
  if (clientHeight <= 0) return items.slice(0, Math.min(items.length, buffer * 2));
  const viewportBottom = scrollTop + clientHeight;
  let start = items.findIndex((item) => item.top + item.wrapperHeight >= scrollTop);
  if (start === -1) start = items.length - 1;
  let end = start;
  while (end < items.length && items[end].top <= viewportBottom) {
    end += 1;
  }
  return items.slice(Math.max(0, start - buffer), Math.min(items.length, end + buffer));
}
function PDFViewerLoadingSkeleton({
  sidebarOpen,
  sidebarInline,
}: {
  sidebarOpen: boolean;
  sidebarInline: boolean;
}) {
  return (
    <div className={styles.loadingOverlay}>
      {sidebarOpen ? (
        <DocumentViewerSidebarSkeleton
          className={THUMBNAIL_SIDEBAR_WIDTH_CLASS}
          inline={sidebarInline}
        />
      ) : null}
      <div className={styles.loadingCenter}>
        <InlineSpinner />
        <span>正在加载文档…</span>
      </div>
    </div>
  );
}

/** 带按压微缩与移出取消的阅读器工具按钮 */
function ToolbarIconButton({
  active = false,
  buttonRef,
  children,
  disabled = false,
  label,
  tooltip,
  onClick,
}: {
  active?: boolean;
  buttonRef?: React.Ref<HTMLButtonElement>;
  children: React.ReactNode;
  disabled?: boolean;
  label: string;
  tooltip?: string;
  onClick?: () => void;
}) {
  const reduced = useReducedMotion();
  const [pressed, pressHandlers] = usePressFeedback(disabled);

  const button = (
    <motion.button
      ref={buttonRef}
      type="button"
      className={styles.iconBtn}
      aria-label={label}
      aria-pressed={active || undefined}
      data-active={active ? "true" : undefined}
      disabled={disabled}
      animate={{ scale: reduced ? 1 : pressed ? 0.92 : 1 }}
      transition={READER_MOTION.press}
      onClick={onClick}
      {...pressHandlers}
    >
      {children}
    </motion.button>
  );

  if (disabled) return button;
  return (
    <Tooltip content={tooltip ?? label} side="bottom">
      {button}
    </Tooltip>
  );
}

// Rendered while the engine or document is not ready: same frame and controls
// as the full viewer, with document-dependent controls disabled.
function PDFViewerFallbackShell({
  className,
  defaultZoom,
  errorMessage = "无法加载 PDF 预览，请稍后重试。",
  fileName,
  showDownload,
  showRotateControls,
  showToolbar,
  showUpload,
  sidebarOpen,
  state,
  toolbarActions,
  onUploadFile,
}: {
  className?: string;
  defaultZoom: PDFViewerZoomLevel;
  errorMessage?: string;
  fileName?: string;
  showDownload: boolean;
  showRotateControls: boolean;
  showToolbar: boolean;
  showUpload: boolean;
  sidebarOpen: boolean;
  state: "loading" | "error" | "empty";
  toolbarActions?: React.ReactNode;
  onUploadFile?: (file: File) => void;
}) {
  return (
    <div data-slot="pdf-viewer" className={cn(styles.root, className)}>
      {showToolbar ? (
        <PDFViewerToolbar
          activePage={1}
          compactRotate={false}
          compactZoom={false}
          controlsDisabled
          currentZoomLevel={typeof defaultZoom === "number" ? defaultZoom : DEFAULT_ZOOM}
          fileName={fileName}
          zoomLevel={toZoomLevel(defaultZoom)}
          numPages={0}
          searchActive={false}
          searchHasQuery={false}
          sidebarOpen={sidebarOpen}
          showDownload={showDownload}
          showRotateControls={showRotateControls}
          showUpload={showUpload}
          toolbarActions={toolbarActions}
          onPageChange={() => undefined}
          onRotate={() => undefined}
          onToggleSearch={() => undefined}
          onToggleSidebar={() => undefined}
          onUploadFile={onUploadFile}
          onZoomChange={() => undefined}
        />
      ) : null}
      <section className={styles.stage} aria-label="文档预览区">
        {state === "loading" ? (
          <PDFViewerLoadingSkeleton sidebarInline sidebarOpen={sidebarOpen} />
        ) : null}
        {state === "error" ? <div className={styles.fallbackMessage}>{errorMessage}</div> : null}
        {state === "empty" ? (
          <div className={styles.fallbackMessage}>请选择或上传一份 PDF 文档</div>
        ) : null}
      </section>
    </div>
  );
}

function PDFViewerFileActionsMenu({
  compactRotate = false,
  controlsDisabled = false,
  downloadDisabled,
  isPreparingDownload = false,
  onDownload,
  onRotate,
  onUploadFile,
  showDownload = false,
  showRotateControls = false,
  showUpload = false,
}: {
  compactRotate?: boolean;
  controlsDisabled?: boolean;
  downloadDisabled?: boolean;
  isPreparingDownload?: boolean;
  onDownload?: () => void;
  onRotate?: (direction: 1 | -1) => void;
  onUploadFile?: (file: File) => void;
  showDownload?: boolean;
  showRotateControls?: boolean;
  showUpload?: boolean;
}) {
  const uploadInputId = React.useId();
  const triggerUpload = React.useCallback(() => {
    const input = document.getElementById(uploadInputId);
    if (input instanceof HTMLInputElement) input.click();
  }, [uploadInputId]);
  const items: DropdownItem[] = [];

  if (compactRotate && showRotateControls && onRotate) {
    items.push(
      {
        label: "逆时针旋转",
        icon: <RotateGlyph direction={-1} />,
        disabled: controlsDisabled,
        onSelect: () => onRotate(-1),
      },
      {
        label: "顺时针旋转",
        icon: <RotateGlyph direction={1} />,
        disabled: controlsDisabled,
        onSelect: () => onRotate(1),
      },
    );
  }

  if (showDownload) {
    items.push({
      label: isPreparingDownload ? "正在准备下载…" : "下载 PDF",
      icon: isPreparingDownload ? <InlineSpinner /> : <Download size={14} strokeWidth={1.8} />,
      disabled: downloadDisabled,
      separatorBefore: items.length > 0,
      onSelect: onDownload,
    });
  }

  if (showUpload && onUploadFile) {
    items.push({
      label: "上传 PDF",
      icon: <Upload size={14} strokeWidth={1.8} />,
      onSelect: triggerUpload,
    });
  }

  if (items.length === 0) return null;

  return (
    <>
      {showUpload && onUploadFile ? (
        <input
          id={uploadInputId}
          type="file"
          accept="application/pdf,.pdf"
          className="sr-only"
          tabIndex={-1}
          onChange={(event) => {
            const nextFile = event.target.files?.[0];
            if (nextFile) {
              onUploadFile(nextFile);
              event.currentTarget.value = "";
            }
          }}
        />
      ) : null}
      <DropdownMenu
        appearance="icon"
        align="end"
        label="更多阅读操作"
        icon={<Ellipsis size={15} strokeWidth={1.9} />}
        items={items}
      />
    </>
  );
}

function PDFViewerPageNumberControl({
  activePage,
  controlsDisabled,
  numPages,
  onPageChange,
}: {
  activePage: number;
  controlsDisabled: boolean;
  numPages: number;
  onPageChange: (pageNumber: number) => void;
}) {
  const reduced = useReducedMotion();
  const [pressed, pressHandlers] = usePressFeedback(controlsDisabled || !numPages);
  const inputRef = React.useRef<HTMLInputElement>(null);
  // Enter 已提交或 Esc 已取消后，阻止随后触发的 blur 再次提交或误跳页
  const skipBlurCommitRef = React.useRef(false);
  const displayPage = numPages ? activePage : 1;
  const [isEditing, setIsEditing] = React.useState(false);
  const [draftPage, setDraftPage] = React.useState(() => String(displayPage));

  React.useEffect(() => {
    if (!isEditing) return;
    inputRef.current?.focus();
    inputRef.current?.select();
  }, [isEditing]);

  const applyPageDraft = React.useCallback(
    (value: string) => {
      const trimmedValue = value.trim();
      if (!trimmedValue) return;
      const parsedPage = Number(trimmedValue);
      if (!Number.isInteger(parsedPage)) return;
      onPageChange(Math.min(Math.max(parsedPage, 1), Math.max(numPages, 1)));
    },
    [numPages, onPageChange],
  );

  return (
    <div className={styles.pageControl}>
      {isEditing ? (
        <input
          ref={inputRef}
          className={styles.pageInput}
          aria-label="跳转页码"
          inputMode="numeric"
          pattern="[0-9]*"
          value={draftPage}
          onBlur={() => {
            if (skipBlurCommitRef.current) {
              skipBlurCommitRef.current = false;
              return;
            }
            applyPageDraft(draftPage);
            setIsEditing(false);
          }}
          onChange={(event: React.ChangeEvent<HTMLInputElement>) => {
            setDraftPage(event.target.value);
          }}
          onKeyDown={(event: React.KeyboardEvent<HTMLInputElement>) => {
            if (event.key === "Enter") {
              event.preventDefault();
              skipBlurCommitRef.current = true;
              applyPageDraft(draftPage);
              setIsEditing(false);
            } else if (event.key === "Escape") {
              event.preventDefault();
              skipBlurCommitRef.current = true;
              setDraftPage(String(displayPage));
              setIsEditing(false);
            }
          }}
        />
      ) : (
        <motion.button
          type="button"
          className={styles.pageButton}
          aria-label={`当前第 ${displayPage} 页，共 ${numPages || 0} 页，点击输入页码`}
          disabled={controlsDisabled || !numPages}
          animate={{ scale: reduced ? 1 : pressed ? 0.94 : 1 }}
          transition={READER_MOTION.press}
          onClick={() => {
            skipBlurCommitRef.current = false;
            setDraftPage(String(displayPage));
            setIsEditing(true);
          }}
          {...pressHandlers}
        >
          {displayPage}
        </motion.button>
      )}
      <span className={styles.pageSlash} aria-hidden="true">
        /
      </span>
      <span className={styles.pageTotal}>{numPages || "–"}</span>
    </div>
  );
}

/**
 * 缩放连排控件（Connected Zoom Cluster）：
 * 常规宽度展示 `− | 100% ▾ | +` 外圆内紧连排组；
 * 极窄阅读区（< 370px）自动将 `−` / `+` 折入比例弹出菜单顶部，保留比例入口与完整缩放能力。
 */
function PDFViewerZoomControl({
  compact = false,
  controlsDisabled,
  currentZoomLevel,
  zoomLevel,
  onZoomChange,
}: {
  compact?: boolean;
  controlsDisabled: boolean;
  currentZoomLevel: number;
  zoomLevel: ZoomMode | number;
  onZoomChange: (zoomLevel: ZoomMode | number) => void;
}) {
  const reduced = useReducedMotion();
  const [menuOpen, setMenuOpen] = React.useState(false);
  const anchorRef = React.useRef<HTMLDivElement>(null);
  const triggerRef = React.useRef<HTMLButtonElement>(null);
  const menuRef = React.useRef<HTMLDivElement>(null);

  const canZoomOut = !controlsDisabled && currentZoomLevel > ZOOM_OPTIONS[0];
  const canZoomIn = !controlsDisabled && currentZoomLevel < ZOOM_OPTIONS[ZOOM_OPTIONS.length - 1];
  const [outPressed, outHandlers] = usePressFeedback(!canZoomOut);
  const [valPressed, valHandlers] = usePressFeedback(controlsDisabled);
  const [inPressed, inHandlers] = usePressFeedback(!canZoomIn);

  const stepZoomOut = React.useCallback(() => {
    const nextZoom = [...ZOOM_OPTIONS].reverse().find((option) => option < currentZoomLevel);
    onZoomChange(nextZoom ?? ZOOM_OPTIONS[0]);
  }, [currentZoomLevel, onZoomChange]);

  const stepZoomIn = React.useCallback(() => {
    const nextZoom = ZOOM_OPTIONS.find((option) => option > currentZoomLevel);
    onZoomChange(nextZoom ?? ZOOM_OPTIONS[ZOOM_OPTIONS.length - 1]);
  }, [currentZoomLevel, onZoomChange]);

  const roundedZoom = Number(currentZoomLevel.toFixed(2));
  const zoomOptions = React.useMemo(
    () =>
      ZOOM_OPTIONS.includes(roundedZoom)
        ? ZOOM_OPTIONS
        : [...ZOOM_OPTIONS, roundedZoom].sort((left, right) => left - right),
    [roundedZoom],
  );

  React.useEffect(() => {
    if (!menuOpen) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (!anchorRef.current?.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setMenuOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuOpen]);

  const handleMenuKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const buttons = Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? [],
    );
    if (!buttons.length) return;
    const currentIdx = buttons.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      buttons[(currentIdx + 1) % buttons.length]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      buttons[(currentIdx - 1 + buttons.length) % buttons.length]?.focus();
    } else if (event.key === "Home") {
      event.preventDefault();
      buttons[0]?.focus();
    } else if (event.key === "End") {
      event.preventDefault();
      buttons[buttons.length - 1]?.focus();
    }
  };

  const choose = (next: ZoomMode | number) => {
    onZoomChange(next);
    setMenuOpen(false);
    triggerRef.current?.focus();
  };

  return (
    <div ref={anchorRef} className={styles.zoomAnchor}>
      <div className={styles.zoomCluster} role="group" aria-label="缩放控制">
        {!compact ? (
          canZoomOut ? (
            <Tooltip content="缩小" side="bottom">
              <motion.button
                type="button"
                className={cn(styles.zoomStepBtn, styles.zoomStepLeft)}
                aria-label="缩小"
                animate={{ scale: reduced ? 1 : outPressed ? 0.9 : 1 }}
                transition={READER_MOTION.press}
                onClick={stepZoomOut}
                {...outHandlers}
              >
                <ZoomStepGlyph kind="out" />
              </motion.button>
            </Tooltip>
          ) : (
            <button
              type="button"
              className={cn(styles.zoomStepBtn, styles.zoomStepLeft)}
              aria-label="缩小"
              disabled
            >
              <ZoomStepGlyph kind="out" />
            </button>
          )
        ) : null}

        <motion.button
          ref={triggerRef}
          type="button"
          className={cn(styles.zoomValueBtn, compact && styles.zoomValueSolo)}
          aria-label="缩放比例"
          aria-haspopup="listbox"
          aria-expanded={menuOpen}
          disabled={controlsDisabled}
          animate={{ scale: reduced ? 1 : valPressed ? 0.96 : 1 }}
          transition={READER_MOTION.press}
          onClick={() => setMenuOpen((open) => !open)}
          onKeyDown={(event) => {
            valHandlers.onKeyDown(event);
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              setMenuOpen(true);
              window.requestAnimationFrame(() => {
                const selected = menuRef.current?.querySelector<HTMLButtonElement>(
                  '[role="option"][aria-selected="true"]',
                );
                const first =
                  menuRef.current?.querySelector<HTMLButtonElement>("button:not(:disabled)");
                (selected ?? first)?.focus();
              });
            }
          }}
          onKeyUp={valHandlers.onKeyUp}
          onPointerDown={valHandlers.onPointerDown}
          onPointerUp={valHandlers.onPointerUp}
          onPointerLeave={valHandlers.onPointerLeave}
          onPointerCancel={valHandlers.onPointerCancel}
          onBlur={valHandlers.onBlur}
        >
          <span>{Math.round(currentZoomLevel * 100)}%</span>
          <ChevronDown className={styles.zoomChevron} size={12} strokeWidth={2} aria-hidden />
        </motion.button>

        {!compact ? (
          canZoomIn ? (
            <Tooltip content="放大" side="bottom">
              <motion.button
                type="button"
                className={cn(styles.zoomStepBtn, styles.zoomStepRight)}
                aria-label="放大"
                animate={{ scale: reduced ? 1 : inPressed ? 0.9 : 1 }}
                transition={READER_MOTION.press}
                onClick={stepZoomIn}
                {...inHandlers}
              >
                <ZoomStepGlyph kind="in" />
              </motion.button>
            </Tooltip>
          ) : (
            <button
              type="button"
              className={cn(styles.zoomStepBtn, styles.zoomStepRight)}
              aria-label="放大"
              disabled
            >
              <ZoomStepGlyph kind="in" />
            </button>
          )
        ) : null}
      </div>

      <AnimatePresence>
        {menuOpen && !controlsDisabled ? (
          <motion.div
            ref={menuRef}
            className={styles.zoomMenu}
            role="listbox"
            aria-label="选择缩放比例"
            initial={reduced ? { opacity: 1 } : { opacity: 0, y: -4, scale: 0.97 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={
              reduced
                ? { opacity: 0, transition: { duration: 0 } }
                : { opacity: 0, y: -3, scale: 0.98, transition: READER_MOTION.exit }
            }
            transition={reduced ? { duration: 0 } : READER_MOTION.popover}
            onKeyDown={handleMenuKeyDown}
          >
            {compact ? (
              <>
                <div className={styles.zoomMenuStepRow} role="group" aria-label="快捷缩放">
                  <button
                    type="button"
                    className={styles.zoomMenuStepBtn}
                    aria-label="缩小"
                    disabled={!canZoomOut}
                    onClick={stepZoomOut}
                  >
                    <ZoomStepGlyph kind="out" />
                    <span>缩小</span>
                  </button>
                  <button
                    type="button"
                    className={styles.zoomMenuStepBtn}
                    aria-label="放大"
                    disabled={!canZoomIn}
                    onClick={stepZoomIn}
                  >
                    <ZoomStepGlyph kind="in" />
                    <span>放大</span>
                  </button>
                </div>
                <div className={styles.zoomMenuSep} role="separator" />
              </>
            ) : null}
            {ZOOM_MODES.map((mode) => {
              const selected = isZoomMode(zoomLevel) && zoomLevel === mode;
              return (
                <button
                  key={mode}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className={styles.zoomOption}
                  onClick={() => choose(mode)}
                >
                  <span>{ZOOM_MODE_LABELS[mode]}</span>
                  {selected ? (
                    <Check className={styles.zoomOptionCheck} size={13} strokeWidth={2.2} />
                  ) : null}
                </button>
              );
            })}
            <div className={styles.zoomMenuSep} role="separator" />
            {zoomOptions.map((option) => {
              const selected = !isZoomMode(zoomLevel) && roundedZoom === option;
              return (
                <button
                  key={option}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className={styles.zoomOption}
                  onClick={() => choose(option)}
                >
                  <span>{Math.round(option * 100)}%</span>
                  {selected ? (
                    <Check className={styles.zoomOptionCheck} size={13} strokeWidth={2.2} />
                  ) : null}
                </button>
              );
            })}
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}

type PdfSearchPhase = "idle" | "debouncing" | "searching" | "settled";

/** 保持原有 EmbedPDF 检索协议，明确区分防抖等待、已提交等待与当前词已完成 */
function usePdfSearchController(documentId: string) {
  const { state, provides } = useSearch(documentId);
  const { provides: scroll } = useScroll(documentId);
  const [searchDraft, setSearchDraft] = React.useState("");
  const [settledQuery, setSettledQuery] = React.useState("");
  const [phase, setPhase] = React.useState<PdfSearchPhase>("idle");
  const providesRef = React.useRef(provides);
  const scrollRef = React.useRef(scroll);
  const searchRequestIdRef = React.useRef(0);
  const debounceTimerRef = React.useRef<number | null>(null);
  const submittedQueryRef = React.useRef<string | null>(null);

  const clearDebounceTimer = React.useCallback(() => {
    if (debounceTimerRef.current !== null) {
      window.clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
  }, []);

  React.useEffect(() => {
    providesRef.current = provides;
    scrollRef.current = scroll;
  }, [provides, scroll]);

  React.useEffect(() => {
    return () => {
      clearDebounceTimer();
      searchRequestIdRef.current += 1;
    };
  }, [clearDebounceTimer]);

  const scrollToResult = React.useCallback(
    (index: number) => {
      const result = state.results[index];
      if (!result || !scroll) return;
      const firstRect = result.rects[0];
      scroll.scrollToPage({
        pageNumber: result.pageIndex + 1,
        ...(firstRect
          ? {
              pageCoordinates: {
                x: firstRect.origin.x,
                y: firstRect.origin.y,
              },
              alignY: 30,
            }
          : {}),
        behavior: "auto",
      });
    },
    [scroll, state.results],
  );

  const runSearch = React.useCallback(
    (rawQuery: string) => {
      clearDebounceTimer();
      const query = rawQuery.trim();
      const requestId = searchRequestIdRef.current + 1;
      searchRequestIdRef.current = requestId;
      const searchProvider = providesRef.current;
      const scrollProvider = scrollRef.current;
      if (!query) {
        submittedQueryRef.current = null;
        setSettledQuery("");
        setPhase("idle");
        searchProvider?.stopSearch();
        return;
      }
      if (!searchProvider) {
        submittedQueryRef.current = null;
        setPhase("idle");
        return;
      }
      submittedQueryRef.current = query;
      setPhase("searching");
      searchProvider.startSearch();
      searchProvider.searchAllPages(query).wait(
        (result) => {
          if (searchRequestIdRef.current !== requestId) return;
          submittedQueryRef.current = null;
          setSettledQuery(query);
          setPhase("settled");
          const firstResult = result.results[0];
          if (firstResult && scrollProvider) {
            searchProvider.goToResult(0);
            const firstRect = firstResult.rects[0];
            scrollProvider.scrollToPage({
              pageNumber: firstResult.pageIndex + 1,
              ...(firstRect
                ? {
                    pageCoordinates: {
                      x: firstRect.origin.x,
                      y: firstRect.origin.y,
                    },
                    alignY: 30,
                  }
                : {}),
              behavior: "auto",
            });
          }
        },
        () => {
          if (searchRequestIdRef.current !== requestId) return;
          submittedQueryRef.current = null;
          setSettledQuery(query);
          setPhase("settled");
        },
      );
    },
    [clearDebounceTimer],
  );

  const handleSearchDraftChange = React.useCallback(
    (event: React.ChangeEvent<HTMLInputElement>) => {
      const nextDraft = event.target.value;
      const trimmed = nextDraft.trim();
      clearDebounceTimer();
      setSearchDraft(nextDraft);

      if (!trimmed) {
        searchRequestIdRef.current += 1;
        submittedQueryRef.current = null;
        setSettledQuery("");
        setPhase("idle");
        providesRef.current?.stopSearch();
        return;
      }

      // 删改回已完成的当前词且无在途请求时，直接保持已完成态，避免重复搜索
      if (trimmed === settledQuery && submittedQueryRef.current === null) {
        setPhase("settled");
        return;
      }

      // 新词使旧的在途响应失效，避免旧结果晚到抢占滚动位置
      searchRequestIdRef.current += 1;
      submittedQueryRef.current = null;
      setPhase("debouncing");
      debounceTimerRef.current = window.setTimeout(() => {
        debounceTimerRef.current = null;
        runSearch(trimmed);
      }, PDF_SEARCH_DEBOUNCE_MS);
    },
    [clearDebounceTimer, runSearch, settledQuery],
  );

  const clearSearch = React.useCallback(() => {
    clearDebounceTimer();
    searchRequestIdRef.current += 1;
    submittedQueryRef.current = null;
    setSearchDraft("");
    setSettledQuery("");
    setPhase("idle");
    providesRef.current?.stopSearch();
  }, [clearDebounceTimer]);

  const navigate = React.useCallback(
    (direction: 1 | -1) => {
      if (phase !== "settled" || !provides || state.total === 0) return;
      const index = direction === 1 ? provides.nextResult() : provides.previousResult();
      scrollToResult(index);
    },
    [phase, provides, scrollToResult, state.total],
  );

  const handleEnter = React.useCallback(
    (shiftKey: boolean) => {
      const trimmed = searchDraft.trim();
      if (!trimmed) return;
      if (phase === "settled" && settledQuery === trimmed) {
        if (state.total > 0) {
          navigate(shiftKey ? -1 : 1);
        }
        return;
      }
      if (phase === "searching" && submittedQueryRef.current === trimmed) {
        // 当前词已提交在途：不重复发搜索，也不误导航旧结果
        return;
      }
      runSearch(trimmed);
    },
    [navigate, phase, runSearch, searchDraft, settledQuery, state.total],
  );

  const hasActiveQuery = Boolean(settledQuery) || phase === "searching";
  const isBusy = phase === "debouncing" || phase === "searching";
  const isSettled = phase === "settled";

  return {
    activeResultIndex: state.activeResultIndex,
    clearSearch,
    handleEnter,
    handleSearchDraftChange,
    hasActiveQuery,
    isBusy,
    isSettled,
    navigate,
    searchDraft,
    total: state.total,
  };
}

/** 紧凑单行悬浮查找条：贴靠阅读工作台右上角，Esc 关闭并归还焦点 */
function PDFViewerSearchBar({
  activeResultIndex,
  hasActiveQuery,
  isBusy,
  isSettled,
  open,
  searchDraft,
  total,
  onChange,
  onClear,
  onClose,
  onEnter,
  onNavigate,
}: {
  activeResultIndex: number;
  hasActiveQuery: boolean;
  isBusy: boolean;
  isSettled: boolean;
  open: boolean;
  searchDraft: string;
  total: number;
  onChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
  onClear: () => void;
  onClose: () => void;
  onEnter: (shiftKey: boolean) => void;
  onNavigate: (direction: 1 | -1) => void;
}) {
  const reduced = useReducedMotion();
  const inputRef = React.useRef<HTMLInputElement>(null);
  const navDisabled = !isSettled || total === 0;
  const [prevPressed, prevHandlers] = usePressFeedback(navDisabled);
  const [nextPressed, nextHandlers] = usePressFeedback(navDisabled);

  React.useEffect(() => {
    if (!open) return;
    const frame = window.requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.select();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [open]);

  return (
    <AnimatePresence>
      {open ? (
        <motion.div
          className={styles.searchBar}
          role="search"
          aria-label="查找文内文字"
          initial={reduced ? { opacity: 1 } : { opacity: 0, y: -6, scale: 0.98 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          exit={
            reduced
              ? { opacity: 0, transition: { duration: 0 } }
              : { opacity: 0, y: -5, scale: 0.98, transition: READER_MOTION.exit }
          }
          transition={reduced ? { duration: 0 } : READER_MOTION.popover}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              onClose();
            }
          }}
        >
          <Search className={styles.searchIcon} size={14} strokeWidth={1.8} aria-hidden />
          <input
            ref={inputRef}
            className={styles.searchInput}
            type="text"
            placeholder="查找文内文字…"
            aria-label="查找文内文字"
            value={searchDraft}
            onChange={onChange}
            onKeyDown={(event) => {
              if (event.key !== "Enter") return;
              event.preventDefault();
              onEnter(event.shiftKey);
            }}
          />
          {searchDraft ? (
            <button
              type="button"
              className={styles.searchClear}
              aria-label="清空查找"
              onClick={() => {
                onClear();
                inputRef.current?.focus();
              }}
            >
              <X size={13} strokeWidth={2} />
            </button>
          ) : null}

          {isBusy ? (
            <span className={styles.searchMeta}>查找中…</span>
          ) : isSettled && hasActiveQuery ? (
            total > 0 ? (
              <span className={styles.searchMeta}>
                <span className={styles.searchMetaActive}>{activeResultIndex + 1}</span>
                {` / ${total}`}
              </span>
            ) : (
              <span className={cn(styles.searchMeta, styles.searchMetaEmpty)}>无结果</span>
            )
          ) : null}

          <div className={styles.searchNavGroup} role="group" aria-label="切换查找结果">
            <motion.button
              type="button"
              className={cn(styles.searchNavBtn, styles.searchNavPrev)}
              aria-label="上一处匹配"
              disabled={navDisabled}
              animate={{ scale: reduced ? 1 : prevPressed ? 0.9 : 1 }}
              transition={READER_MOTION.press}
              onClick={() => onNavigate(-1)}
              {...prevHandlers}
            >
              <ChevronUp size={14} strokeWidth={2} />
            </motion.button>
            <motion.button
              type="button"
              className={cn(styles.searchNavBtn, styles.searchNavNext)}
              aria-label="下一处匹配"
              disabled={navDisabled}
              animate={{ scale: reduced ? 1 : nextPressed ? 0.9 : 1 }}
              transition={READER_MOTION.press}
              onClick={() => onNavigate(1)}
              {...nextHandlers}
            >
              <ChevronDown size={14} strokeWidth={2} />
            </motion.button>
          </div>

          <button
            type="button"
            className={styles.searchCloseBtn}
            aria-label="关闭查找"
            onClick={onClose}
          >
            <X size={14} strokeWidth={1.9} />
          </button>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}

function PDFViewerToolbar({
  activePage,
  compactRotate,
  compactZoom,
  controlsDisabled,
  currentZoomLevel,
  downloadDisabled = controlsDisabled,
  fileName,
  isPreparingDownload = false,
  numPages,
  searchActive,
  searchHasQuery,
  searchTriggerRef,
  sidebarOpen,
  showDownload,
  showRotateControls,
  showUpload,
  toolbarActions,
  onDownload,
  onPageChange,
  onRotate,
  onToggleSearch,
  onToggleSidebar,
  onUploadFile,
  onZoomChange,
  zoomLevel,
}: {
  activePage: number;
  compactRotate: boolean;
  compactZoom: boolean;
  controlsDisabled: boolean;
  currentZoomLevel: number;
  downloadDisabled?: boolean;
  fileName?: string;
  isPreparingDownload?: boolean;
  numPages: number;
  searchActive: boolean;
  searchHasQuery: boolean;
  searchTriggerRef?: React.Ref<HTMLButtonElement>;
  sidebarOpen: boolean;
  showDownload: boolean;
  showRotateControls: boolean;
  showUpload: boolean;
  toolbarActions?: React.ReactNode;
  onDownload?: () => void;
  onPageChange: (pageNumber: number) => void;
  onRotate: (direction: 1 | -1) => void;
  onToggleSearch: () => void;
  onToggleSidebar: () => void;
  onUploadFile?: (file: File) => void;
  onZoomChange: (zoomLevel: ZoomMode | number) => void;
  zoomLevel: ZoomMode | number;
}) {
  const slots = React.useContext(PDFToolbarSlots);
  const showInlineRotate = showRotateControls && !compactRotate;
  const hasOverflowMenu = showDownload || showUpload || (compactRotate && showRotateControls);

  return (
    <>
      <header className={styles.toolbar} role="toolbar" aria-label="阅读工具栏">
        <div className={styles.toolbarLeft}>
          <ToolbarIconButton
            active={sidebarOpen}
            disabled={controlsDisabled}
            label="页面缩略图"
            tooltip={sidebarOpen ? "收起缩略图" : "页面缩略图"}
            onClick={onToggleSidebar}
          >
            <ThumbnailsToggleGlyph open={sidebarOpen} />
          </ToolbarIconButton>

          <PDFViewerPageNumberControl
            activePage={activePage}
            controlsDisabled={controlsDisabled}
            numPages={numPages}
            onPageChange={onPageChange}
          />
        </div>

        {slots.center ??
          (fileName ? (
            <span className={styles.toolbarTitle} title={fileName}>
              {fileName}
            </span>
          ) : null)}

        <div className={styles.toolbarRight}>
          {showInlineRotate ? (
            <>
              <ToolbarIconButton
                disabled={controlsDisabled}
                label="逆时针旋转"
                onClick={() => onRotate(-1)}
              >
                <RotateGlyph direction={-1} />
              </ToolbarIconButton>
              <ToolbarIconButton
                disabled={controlsDisabled}
                label="顺时针旋转"
                onClick={() => onRotate(1)}
              >
                <RotateGlyph direction={1} />
              </ToolbarIconButton>
              <span className={styles.divider} aria-hidden="true" />
            </>
          ) : null}

          <PDFViewerZoomControl
            compact={compactZoom}
            controlsDisabled={controlsDisabled}
            currentZoomLevel={currentZoomLevel}
            zoomLevel={zoomLevel}
            onZoomChange={onZoomChange}
          />

          <span className={styles.divider} aria-hidden="true" />

          <ToolbarIconButton
            buttonRef={searchTriggerRef}
            active={searchActive || searchHasQuery}
            disabled={controlsDisabled}
            label="查找文字"
            tooltip={searchActive ? "关闭查找" : "查找文字"}
            onClick={onToggleSearch}
          >
            <SearchStatusGlyph active={searchActive} hasQuery={searchHasQuery} />
          </ToolbarIconButton>

          {hasOverflowMenu ? (
            <PDFViewerFileActionsMenu
              compactRotate={compactRotate}
              controlsDisabled={controlsDisabled}
              downloadDisabled={downloadDisabled}
              isPreparingDownload={isPreparingDownload}
              onDownload={onDownload}
              onRotate={onRotate}
              onUploadFile={onUploadFile}
              showDownload={showDownload}
              showRotateControls={showRotateControls}
              showUpload={showUpload}
            />
          ) : null}

          {toolbarActions ? (
            <>
              <span className={styles.divider} aria-hidden="true" />
              {toolbarActions}
            </>
          ) : null}
        </div>
      </header>
      {slots.below}
    </>
  );
}
function setPdfViewerRef<T>(ref: React.Ref<T> | undefined, value: T | null) {
  if (!ref) return;
  if (typeof ref === "function") {
    ref(value);
  } else {
    ref.current = value;
  }
}
function PDFViewerScrollArea({
  children,
  className,
  viewportClassName,
  viewportProps,
  viewportRef,
}: {
  children: React.ReactNode;
  className?: string;
  viewportClassName?: string;
  viewportProps?: React.HTMLAttributes<HTMLDivElement>;
  viewportRef?: React.Ref<HTMLDivElement>;
}) {
  const resolveScrollAreaViewport = React.useContext(PDFViewerScrollAreaResolverContext);
  const containerRef = React.useRef<HTMLDivElement | null>(null);
  const { className: viewportPropsClassName, ...resolvedViewportProps } = viewportProps ?? {};
  const setViewportRef = React.useCallback(
    (viewport: HTMLDivElement | null) => {
      setPdfViewerRef(viewportRef, viewport);
    },
    [viewportRef],
  );
  React.useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const viewport = resolveScrollAreaViewport(container);
    if (!viewport) {
      console.error(
        `PDFViewer could not resolve the scroll viewport. Add ${DEFAULT_SCROLL_AREA_VIEWPORT_SELECTOR} to your ScrollArea viewport or pass resolveScrollAreaViewport.`,
      );
      return;
    }
    setViewportRef(viewport);
    return () => setViewportRef(null);
  }, [resolveScrollAreaViewport, setViewportRef]);
  return (
    <div
      ref={containerRef}
      data-slot="pdf-viewer-scroll-area"
      className={cn("size-full min-h-0", className)}
    >
      <ScrollArea className="size-full min-h-0">
        <div
          {...resolvedViewportProps}
          data-slot="pdf-viewer-scroll-content"
          className={cn("min-h-full", viewportPropsClassName, viewportClassName)}
        >
          {children}
        </div>
      </ScrollArea>
    </div>
  );
}
function PDFViewerThumbnails({
  basePageRotations,
  documentId,
  activePage,
  pageCount,
  pageRotationDeltas,
  pdfDocument,
  selectedPageIndexes,
  onSelectPage,
}: {
  basePageRotations: Rotation[];
  documentId: string;
  activePage: number;
  pageCount: number;
  pageRotationDeltas: PageRotationDeltas;
  pdfDocument: PdfDocumentObject | null;
  selectedPageIndexes: Set<number>;
  onSelectPage: (pageNumber: number, mode: ThumbnailSelectionMode) => void;
}) {
  const thumbnailListboxId = React.useId();
  const activeDescendantId =
    activePage > 0 ? `${thumbnailListboxId}-page-${activePage}` : undefined;
  const handleKeyDown = React.useCallback(
    (event: React.KeyboardEvent<HTMLDivElement>) => {
      if (pageCount < 1) return;
      const currentPage = activePage > 0 ? activePage : 1;
      let nextPage: number | null = null;
      if (event.key === "ArrowDown") {
        nextPage = Math.min(pageCount, currentPage + 1);
      } else if (event.key === "ArrowUp") {
        nextPage = Math.max(1, currentPage - 1);
      } else if (event.key === "Home") {
        nextPage = 1;
      } else if (event.key === "End") {
        nextPage = pageCount;
      } else if (event.key === " ") {
        event.preventDefault();
        onSelectPage(currentPage, "toggle");
        return;
      }
      if (nextPage === null) return;
      event.preventDefault();
      onSelectPage(nextPage, event.shiftKey ? "range" : "replace");
    },
    [activePage, onSelectPage, pageCount],
  );
  return (
    <PDFViewerThumbnailScrollArea
      activeDescendantId={activeDescendantId}
      basePageRotations={basePageRotations}
      documentId={documentId}
      onKeyDown={handleKeyDown}
      pageRotationDeltas={pageRotationDeltas}
      pdfDocument={pdfDocument}
    >
      {(meta: ThumbMeta) => {
        const pageNumber = meta.pageIndex + 1;
        const isActive = pageNumber === activePage;
        const isSelected = selectedPageIndexes.has(meta.pageIndex);
        const imagePadding = meta.padding ?? 0;
        const pageRotationDelta = pageRotationDeltas.get(meta.pageIndex) ?? 0;
        const thumbnailImageStyle: React.CSSProperties =
          pageRotationDelta % 2 === 1
            ? {
                height: meta.width,
                transform: `rotate(${rotationToDegrees(pageRotationDelta)}deg)`,
                width: meta.height,
              }
            : {
                height: meta.height,
                transform:
                  pageRotationDelta === 0
                    ? undefined
                    : `rotate(${rotationToDegrees(pageRotationDelta)}deg)`,
                width: meta.width,
              };
        return (
          <div
            key={meta.pageIndex}
            data-pdf-viewer-thumbnail={pageNumber}
            className={cn("absolute right-0 left-0 flex justify-center", isActive && "z-10")}
            style={{ top: meta.top, height: meta.wrapperHeight }}
          >
            <div
              id={`${thumbnailListboxId}-page-${pageNumber}`}
              role="option"
              data-pdf-viewer-thumbnail-option={pageNumber}
              aria-current={isActive ? "page" : undefined}
              aria-label={`第 ${pageNumber} 页`}
              aria-posinset={pageNumber}
              aria-selected={isSelected}
              aria-setsize={pageCount}
              data-active={isActive ? "true" : undefined}
              data-selected={isSelected ? "true" : undefined}
              className={styles.thumbOption}
              onClick={(event) => {
                const mode = event.shiftKey
                  ? "range"
                  : event.metaKey || event.ctrlKey
                    ? "toggle"
                    : "replace";
                onSelectPage(pageNumber, mode);
              }}
            >
              <span
                className={styles.thumbPaperWrap}
                style={{
                  width: meta.width + imagePadding * 2,
                  height: meta.height + imagePadding * 2,
                  padding: imagePadding,
                }}
              >
                <ThumbImg
                  documentId={documentId}
                  meta={meta}
                  className={styles.thumbPaper}
                  style={thumbnailImageStyle}
                />
              </span>
              <span className={styles.thumbLabel} style={{ height: meta.labelHeight }}>
                <span className={styles.thumbPageNum}>{pageNumber}</span>
              </span>
            </div>
          </div>
        );
      }}
    </PDFViewerThumbnailScrollArea>
  );
}
function PDFViewerThumbnailScrollArea({
  activeDescendantId,
  basePageRotations,
  children,
  documentId,
  onKeyDown,
  pageRotationDeltas,
  pdfDocument,
}: {
  activeDescendantId?: string;
  basePageRotations: Rotation[];
  children: (meta: ThumbMeta) => React.ReactNode;
  documentId: string;
  onKeyDown: React.KeyboardEventHandler<HTMLDivElement>;
  pageRotationDeltas: PageRotationDeltas;
  pdfDocument: PdfDocumentObject | null;
}) {
  const { plugin: thumbnailPlugin } = useThumbnailPlugin();
  const viewportRef = React.useRef<HTMLDivElement | null>(null);
  const [viewportMetrics, setViewportMetrics] = React.useState({
    clientHeight: 0,
    scrollTop: 0,
  });
  const thumbnailScope = React.useMemo(
    () => thumbnailPlugin?.provides().forDocument(documentId) ?? null,
    [documentId, thumbnailPlugin],
  );
  const windowState = React.useSyncExternalStore(
    React.useCallback(
      (onStoreChange) => {
        if (!thumbnailScope) return () => undefined;
        return thumbnailScope.onWindow(() => onStoreChange());
      },
      [thumbnailScope],
    ),
    React.useCallback(() => thumbnailScope?.getWindow() ?? null, [thumbnailScope]),
    () => null,
  );
  const hasWindowState = Boolean(windowState);
  const paddingY = thumbnailPlugin?.cfg.paddingY ?? 0;
  const thumbnailLayout = React.useMemo(
    () =>
      buildThumbnailLayout({
        basePageRotations,
        pageRotationDeltas,
        pdfDocument,
        width: thumbnailPlugin?.cfg.width ?? THUMBNAIL_WIDTH,
        gap: thumbnailPlugin?.cfg.gap ?? THUMBNAIL_GAP,
        imagePadding: thumbnailPlugin?.cfg.imagePadding ?? 0,
        labelHeight: thumbnailPlugin?.cfg.labelHeight ?? THUMBNAIL_LABEL_HEIGHT,
        paddingY,
      }),
    [basePageRotations, pageRotationDeltas, pdfDocument, paddingY, thumbnailPlugin],
  );
  const effectiveWindowState = React.useMemo(() => {
    if (!thumbnailLayout) return windowState;
    const items = getVisibleThumbnailItems({
      buffer: thumbnailPlugin?.cfg.buffer ?? 3,
      clientHeight: viewportMetrics.clientHeight,
      items: thumbnailLayout.items,
      scrollTop: viewportMetrics.scrollTop,
    });
    return {
      start: items[0]?.pageIndex ?? -1,
      end: items.at(-1)?.pageIndex ?? -1,
      items,
      totalHeight: thumbnailLayout.totalHeight,
    };
  }, [thumbnailLayout, thumbnailPlugin, viewportMetrics, windowState]);
  React.useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport || !thumbnailScope) return;
    const updateWindow = () => {
      setViewportMetrics({
        clientHeight: viewport.clientHeight,
        scrollTop: viewport.scrollTop,
      });
      thumbnailScope.updateWindow(viewport.scrollTop, viewport.clientHeight);
    };
    viewport.addEventListener("scroll", updateWindow);
    const frame = window.requestAnimationFrame(updateWindow);
    return () => {
      window.cancelAnimationFrame(frame);
      viewport.removeEventListener("scroll", updateWindow);
    };
  }, [thumbnailScope]);
  React.useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport || !thumbnailScope) return;
    const resizeObserver = new ResizeObserver(() => {
      setViewportMetrics({
        clientHeight: viewport.clientHeight,
        scrollTop: viewport.scrollTop,
      });
      thumbnailScope.updateWindow(viewport.scrollTop, viewport.clientHeight);
    });
    resizeObserver.observe(viewport);
    return () => resizeObserver.disconnect();
  }, [thumbnailScope]);
  React.useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport || !thumbnailScope) return;
    thumbnailScope.updateWindow(viewport.scrollTop, viewport.clientHeight);
  }, [thumbnailLayout, thumbnailScope, windowState]);
  React.useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport || !thumbnailScope || !hasWindowState) return;
    return thumbnailScope.onScrollTo(({ top, behavior }) => {
      viewport.scrollTo({ top, behavior });
    });
  }, [hasWindowState, thumbnailScope]);
  return (
    <PDFViewerScrollArea
      className="h-full w-full"
      viewportClassName="group/pdf-thumbnail-sidebar px-4 focus-visible:ring-0 focus-visible:ring-offset-0"
      viewportProps={{
        "aria-activedescendant": activeDescendantId,
        "aria-label": "PDF 页面缩略图",
        "aria-multiselectable": true,
        onKeyDown,
        onMouseDown: (event) => {
          event.currentTarget.focus({ preventScroll: true });
        },
        role: "listbox",
        style: {
          paddingBottom: paddingY,
          paddingTop: paddingY,
        },
        tabIndex: 0,
      }}
      viewportRef={viewportRef}
    >
      <div className="relative" style={{ height: effectiveWindowState?.totalHeight ?? 0 }}>
        {effectiveWindowState?.items.map((meta) => children(meta))}
      </div>
    </PDFViewerScrollArea>
  );
}
function PDFViewerScrollAreaViewport({
  children,
  className,
  documentId,
}: {
  children: React.ReactNode;
  className?: string;
  documentId: string;
}) {
  const viewportRef = useViewportRef(documentId);
  const { provides: viewport } = useViewportCapability();
  const isGated = useIsViewportGated(documentId);
  const viewportGap = viewport?.getViewportGap() ?? 0;
  return (
    <ViewportElementContext.Provider value={viewportRef}>
      <PDFViewerScrollArea
        className={className}
        viewportClassName="relative select-none selection:bg-transparent selection:text-inherit"
        viewportProps={{
          style: {
            padding: viewportGap,
          },
        }}
        viewportRef={viewportRef}
      >
        {isGated ? null : children}
      </PDFViewerScrollArea>
    </ViewportElementContext.Provider>
  );
}
// Captures the scrollable viewport element so the imperative handle can expose
// it.
function PDFViewerViewportBridge({
  viewportElementRef,
}: {
  viewportElementRef: React.MutableRefObject<HTMLDivElement | null>;
}) {
  const elementRef = useViewportElement();
  React.useEffect(() => {
    viewportElementRef.current = elementRef?.current ?? null;
  });
  return null;
}
function PDFViewerTextSelectionLayer({
  documentId,
  pageIndex,
  scale,
}: {
  documentId: string;
  pageIndex: number;
  scale: number;
}) {
  const { plugin: selectionPlugin } = useSelectionPlugin();
  const [rects, setRects] = React.useState<Rect[]>([]);
  React.useEffect(() => {
    if (!selectionPlugin) return;
    return selectionPlugin.registerSelectionOnPage({
      documentId,
      pageIndex,
      onRectsChange: ({ rects: nextRects }) => {
        setRects(nextRects);
      },
    });
  }, [documentId, pageIndex, selectionPlugin]);
  if (!rects.length) return null;
  return (
    <>
      {rects.map((rect, index) => (
        <div
          key={`${index}-${rect.origin.x}-${rect.origin.y}`}
          className="pointer-events-none absolute"
          style={{
            background: TEXT_SELECTION_BACKGROUND,
            height: rect.size.height * scale,
            left: rect.origin.x * scale,
            top: rect.origin.y * scale,
            width: rect.size.width * scale,
          }}
        />
      ))}
    </>
  );
}
function PDFViewerSelectionReleaseGuard({ documentId }: { documentId: string }) {
  const { plugin: selectionPlugin } = useSelectionPlugin();
  const { provides: selection } = useSelectionCapability();
  const lastSelectionModeIdRef = React.useRef<string | null>(null);
  const { annotating, selectingRegion } = React.useContext(PDFToolbarSlots);
  const disableNativeSelection = Boolean(annotating || selectingRegion);
  React.useEffect(() => {
    if (!selection || !disableNativeSelection) return;
    selection.clear(documentId);
    selection.enableForMode(
      "pointerMode",
      { enableSelection: false, enableMarquee: false },
      documentId,
    );
    return () =>
      selection.enableForMode(
        "pointerMode",
        { enableSelection: true, enableMarquee: false, showSelectionRects: true },
        documentId,
      );
  }, [selection, documentId, disableNativeSelection]);
  React.useEffect(() => {
    if (!selection) return;
    return selection.forDocument(documentId).onBeginSelection(({ modeId }) => {
      lastSelectionModeIdRef.current = modeId;
    });
  }, [documentId, selection]);
  React.useEffect(() => {
    if (!selection) return;
    let cleanupFrame = 0;
    const finalizeIfStillSelecting = () => {
      window.cancelAnimationFrame(cleanupFrame);
      cleanupFrame = window.requestAnimationFrame(() => {
        const selectionState = selection.getState(documentId);
        if (!selectionState.selecting) return;
        if (selectionState.selection && selectionPlugin) {
          const pluginWithEndSelection = selectionPlugin as unknown as {
            endSelection?: (documentId: string, modeId: string) => void;
          };
          pluginWithEndSelection.endSelection?.(
            documentId,
            lastSelectionModeIdRef.current ?? "pointerMode",
          );
          return;
        }
        if (!selectionState.selection) {
          selection.clear(documentId);
        }
      });
    };
    window.addEventListener("pointerup", finalizeIfStillSelecting);
    window.addEventListener("pointercancel", finalizeIfStillSelecting);
    window.addEventListener("blur", finalizeIfStillSelecting);
    return () => {
      window.cancelAnimationFrame(cleanupFrame);
      window.removeEventListener("pointerup", finalizeIfStillSelecting);
      window.removeEventListener("pointercancel", finalizeIfStillSelecting);
      window.removeEventListener("blur", finalizeIfStillSelecting);
    };
  }, [documentId, selection, selectionPlugin]);
  return null;
}
function isEditableCopyTarget(target: EventTarget | null) {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  return Boolean(target.closest("input, textarea, [contenteditable='true']"));
}
function PDFViewerSelectionCopyShortcut({ documentId }: { documentId: string }) {
  const { provides: selection } = useSelectionCapability();
  React.useEffect(() => {
    if (!selection) return;
    const copySelectedPdfText = (event: Event) => {
      if (isEditableCopyTarget(event.target)) return;
      if (!selection.getState(documentId).selection) return;
      event.preventDefault();
      selection.copyToClipboard(documentId);
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== "c") return;
      if (!event.metaKey && !event.ctrlKey) return;
      copySelectedPdfText(event);
    };
    document.addEventListener("copy", copySelectedPdfText);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("copy", copySelectedPdfText);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [documentId, selection]);
  return null;
}
function isQuarterTurn(rotation: Rotation) {
  return rotation % 2 === 1;
}
function getRotatedDimensions({
  height,
  rotation,
  width,
}: {
  height: number;
  rotation: Rotation;
  width: number;
}) {
  return isQuarterTurn(rotation) ? { height: width, width: height } : { height, width };
}
function getRotatedPageDimensions(page: PageLayout, rotation: Rotation) {
  return getRotatedDimensions({
    height: page.height,
    rotation,
    width: page.width,
  });
}
function applyPageRotationDeltasToScrollerLayout({
  basePageRotations,
  layout,
  pageRotationDeltas,
}: {
  basePageRotations: Rotation[];
  layout: ScrollerLayout;
  pageRotationDeltas: PageRotationDeltas;
}): ScrollerLayout {
  if (pageRotationDeltas.size === 0) return layout;
  let maxWidth = 0;
  let maxHeight = 0;
  let offset = 0;
  const pageGap = layout.pageGap;
  let startSpacingAdjustment = 0;
  const items: VirtualItem[] = layout.items.map((item, itemIndex) => {
    let pageOffset = 0;
    let itemWidth = 0;
    let itemHeight = 0;
    const pageLayouts = item.pageLayouts.map((page) => {
      const basePageRotation = basePageRotations[page.pageIndex] ?? normalizeRotation(0);
      const pageRotation = normalizeRotation(
        basePageRotation + (pageRotationDeltas.get(page.pageIndex) ?? 0),
      );
      const rotatedSize = getRotatedPageDimensions(page, pageRotation);
      const oldScrollAxisSize =
        layout.strategy === ScrollStrategy.Horizontal ? page.rotatedWidth : page.rotatedHeight;
      const newScrollAxisSize =
        layout.strategy === ScrollStrategy.Horizontal ? rotatedSize.width : rotatedSize.height;
      if (
        layout.startSpacing === 0 &&
        itemIndex === 0 &&
        pageOffset === 0 &&
        newScrollAxisSize < oldScrollAxisSize
      ) {
        startSpacingAdjustment = Math.max(
          startSpacingAdjustment,
          (oldScrollAxisSize - newScrollAxisSize) / 2,
        );
      }
      const nextPageLayout = {
        ...page,
        rotatedHeight: rotatedSize.height,
        rotatedWidth: rotatedSize.width,
        x: layout.strategy === ScrollStrategy.Horizontal ? 0 : pageOffset,
        y: layout.strategy === ScrollStrategy.Horizontal ? pageOffset : 0,
      };
      pageOffset +=
        (layout.strategy === ScrollStrategy.Horizontal ? rotatedSize.height : rotatedSize.width) +
        pageGap;
      itemWidth =
        layout.strategy === ScrollStrategy.Horizontal
          ? Math.max(itemWidth, rotatedSize.width)
          : itemWidth + rotatedSize.width;
      itemHeight =
        layout.strategy === ScrollStrategy.Horizontal
          ? itemHeight + rotatedSize.height
          : Math.max(itemHeight, rotatedSize.height);
      return nextPageLayout;
    });
    if (pageLayouts.length > 1) {
      if (layout.strategy === ScrollStrategy.Horizontal) {
        itemHeight -= pageGap;
      } else {
        itemWidth -= pageGap;
      }
    }
    const nextItem = {
      ...item,
      height: itemHeight,
      offset,
      pageLayouts,
      width: itemWidth,
      x: layout.strategy === ScrollStrategy.Horizontal ? offset : item.x,
      y: layout.strategy === ScrollStrategy.Horizontal ? item.y : offset,
    };
    if (layout.strategy === ScrollStrategy.Horizontal) {
      offset += itemWidth + pageGap;
      maxHeight = Math.max(maxHeight, itemHeight);
    } else {
      offset += itemHeight + pageGap;
      maxWidth = Math.max(maxWidth, itemWidth);
    }
    return nextItem;
  });
  if (items.length > 0) {
    offset -= pageGap;
  }
  return {
    ...layout,
    endSpacing: layout.endSpacing,
    items,
    startSpacing: layout.startSpacing + startSpacingAdjustment,
    totalHeight:
      layout.strategy === ScrollStrategy.Horizontal
        ? maxHeight
        : layout.startSpacing + startSpacingAdjustment + offset + layout.endSpacing,
    totalWidth:
      layout.strategy === ScrollStrategy.Horizontal
        ? layout.startSpacing + startSpacingAdjustment + offset + layout.endSpacing
        : maxWidth,
  };
}
function PDFViewerScroller({
  documentId,
  pageRotationDeltas,
  basePageRotations,
  renderPage,
}: {
  documentId: string;
  pageRotationDeltas: PageRotationDeltas;
  basePageRotations: Rotation[];
  renderPage: (props: PageLayout) => React.ReactNode;
}) {
  const { plugin: scrollPlugin } = useScrollPlugin();
  const [layoutData, setLayoutData] = React.useState<{
    docId: string | null;
    layout: ScrollerLayout | null;
  }>({ docId: null, layout: null });
  React.useEffect(() => {
    if (!scrollPlugin || !documentId) return;
    let frame = 0;
    const setCurrentLayout = () => {
      try {
        setLayoutData({
          docId: documentId,
          layout: scrollPlugin.getScrollerLayout(documentId),
        });
      } catch {
        setLayoutData({ docId: documentId, layout: null });
      }
    };
    const unsubscribe = scrollPlugin.onScrollerData(documentId, (layout) => {
      setLayoutData({ docId: documentId, layout });
    });
    frame = window.requestAnimationFrame(setCurrentLayout);
    return () => {
      window.cancelAnimationFrame(frame);
      unsubscribe();
      setLayoutData({ docId: null, layout: null });
      scrollPlugin.clearLayoutReady(documentId);
    };
  }, [documentId, scrollPlugin]);
  const scrollerLayout = React.useMemo(() => {
    if (layoutData.docId !== documentId || !layoutData.layout) return null;
    return applyPageRotationDeltasToScrollerLayout({
      basePageRotations,
      layout: layoutData.layout,
      pageRotationDeltas,
    });
  }, [basePageRotations, documentId, layoutData, pageRotationDeltas]);
  React.useLayoutEffect(() => {
    if (!scrollPlugin || !documentId || !scrollerLayout) return;
    scrollPlugin.setLayoutReady(documentId);
  }, [documentId, scrollPlugin, scrollerLayout]);
  if (!scrollerLayout) return null;
  return (
    <div
      style={{
        width: `${scrollerLayout.totalWidth}px`,
        height: `${scrollerLayout.totalHeight}px`,
        position: "relative",
        boxSizing: "border-box",
        margin: "0 auto",
        ...(scrollerLayout.strategy === ScrollStrategy.Horizontal && {
          display: "flex",
          flexDirection: "row",
        }),
      }}
    >
      <div
        style={
          scrollerLayout.strategy === ScrollStrategy.Horizontal
            ? {
                width: scrollerLayout.startSpacing,
                height: "100%",
                flexShrink: 0,
              }
            : {
                height: scrollerLayout.startSpacing,
                width: "100%",
              }
        }
      />
      <div
        style={{
          gap: scrollerLayout.pageGap,
          display: "flex",
          alignItems: "center",
          position: "relative",
          boxSizing: "border-box",
          ...(scrollerLayout.strategy === ScrollStrategy.Horizontal
            ? {
                flexDirection: "row",
                minHeight: "100%",
              }
            : {
                flexDirection: "column",
                minWidth: "fit-content",
              }),
        }}
      >
        {scrollerLayout.items.map((item) => (
          <div
            key={item.pageNumbers[0]}
            style={{
              display: "flex",
              justifyContent: "center",
              gap: scrollerLayout.pageGap,
            }}
          >
            {item.pageLayouts.map((layout) => (
              <div
                key={layout.pageNumber}
                style={{
                  width: `${layout.rotatedWidth}px`,
                  height: `${layout.rotatedHeight}px`,
                  position: "relative",
                  zIndex: layout.elevated ? 1 : undefined,
                }}
              >
                {renderPage(layout)}
              </div>
            ))}
          </div>
        ))}
      </div>
      <div
        style={
          scrollerLayout.strategy === ScrollStrategy.Horizontal
            ? {
                width: scrollerLayout.endSpacing,
                height: "100%",
                flexShrink: 0,
              }
            : {
                height: scrollerLayout.endSpacing,
                width: "100%",
              }
        }
      />
    </div>
  );
}
type PDFViewerInnerProps = {
  viewerRef: React.ForwardedRef<PDFViewerHandle>;
  pdfFile: string;
  documentId: string;
  document: PdfDocumentObject | null;
  defaultZoom: PDFViewerZoomLevel;
  className?: string;
  fileName?: string;
  showDownload: boolean;
  showToolbar: boolean;
  showRotateControls: boolean;
  showUpload: boolean;
  toolbarActions?: React.ReactNode;
  pageClassName?: (pageNumber: number) => string | undefined;
  renderPageOverlay?: (props: PDFViewerPageOverlayProps) => React.ReactNode;
  onActivePageChange?: (pageNumber: number) => void;
  onPdfUpload?: (file: File) => void;
  onPagePointerDown?: PDFViewerProps["onPagePointerDown"];
  onPagePointerMove?: PDFViewerProps["onPagePointerMove"];
  onPagePointerUp?: PDFViewerProps["onPagePointerUp"];
  onPagePointerCancel?: PDFViewerProps["onPagePointerCancel"];
  onUploadFile: (file: File) => void;
};
function PDFViewerInner({
  viewerRef,
  pdfFile,
  documentId,
  document: pdfDocument,
  defaultZoom,
  className,
  fileName,
  showDownload,
  showToolbar,
  showRotateControls,
  showUpload,
  toolbarActions,
  pageClassName,
  renderPageOverlay,
  onActivePageChange,
  onPdfUpload,
  onPagePointerDown,
  onPagePointerMove,
  onPagePointerUp,
  onPagePointerCancel,
  onUploadFile,
}: PDFViewerInnerProps) {
  const { registry } = useRegistry();
  const { state: scrollState, provides: scroll } = useScroll(documentId);
  const { state: zoomState, provides: zoom } = useZoom(documentId);
  const { provides: thumbnails } = useThumbnailCapability();
  const { plugin: thumbnailPlugin } = useThumbnailPlugin();
  const [sidebarOpen, setSidebarOpen] = React.useState(false);
  const [searchOpen, setSearchOpen] = React.useState(false);
  const searchTriggerRef = React.useRef<HTMLButtonElement>(null);
  const search = usePdfSearchController(documentId);
  const [isPreparingDownload, setIsPreparingDownload] = React.useState(false);
  const [pageRotationDeltas, setPageRotationDeltas] = React.useState<PageRotationDeltas>(
    () => new Map(),
  );
  const [selectedPageIndexes, setSelectedPageIndexes] = React.useState<Set<number>>(
    () => new Set(),
  );
  const basePageRotations = React.useMemo(
    () => pdfDocument?.pages.map((page) => normalizeRotation(page.rotation)) ?? [],
    [pdfDocument],
  );
  const [viewerShellRef, viewerShellWidth] = useElementWidth<HTMLElement>();
  const sidebarInline = useInlineThumbnailSidebar(viewerShellWidth);
  const compactRotate = viewerShellWidth > 0 && viewerShellWidth < COMPACT_ROTATE_BREAKPOINT;
  const compactZoom = viewerShellWidth > 0 && viewerShellWidth < COMPACT_ZOOM_BREAKPOINT;
  const viewportElementRef = React.useRef<HTMLDivElement | null>(null);
  const pageRotationDeltasRef = React.useRef(pageRotationDeltas);
  const selectedPageIndexesRef = React.useRef(selectedPageIndexes);
  const selectionAnchorPageIndexRef = React.useRef<number | null>(null);
  const suppressActivePageSelectionSyncRef = React.useRef<number | null>(null);
  const initializedSelectionDocumentRef = React.useRef<string | null>(null);
  const activePage = scrollState.currentPage;
  const numPages = pdfDocument?.pageCount ?? 0;
  const isLoading = !pdfDocument;
  const controlsDisabled = !numPages;
  const downloadDisabled = controlsDisabled || isPreparingDownload;
  const thumbnailSidebarVisible = sidebarOpen && !isLoading;
  const currentZoomLevel = zoomState.currentZoomLevel;
  const alignedThumbnailSidebarDocumentRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    pageRotationDeltasRef.current = pageRotationDeltas;
  }, [pageRotationDeltas]);
  React.useEffect(() => {
    selectedPageIndexesRef.current = selectedPageIndexes;
  }, [selectedPageIndexes]);
  React.useEffect(() => {
    if (activePage > 0) onActivePageChange?.(activePage);
  }, [activePage, onActivePageChange]);
  React.useEffect(() => {
    if (activePage < 1 || numPages < 1) return;
    const activePageIndex = activePage - 1;
    const suppressedPageIndex = suppressActivePageSelectionSyncRef.current;
    suppressActivePageSelectionSyncRef.current = null;
    if (suppressedPageIndex === activePageIndex) return;
    const nextSelection = new Set([activePageIndex]);
    selectionAnchorPageIndexRef.current = activePageIndex;
    selectedPageIndexesRef.current = nextSelection;
    setSelectedPageIndexes((previousSelection) =>
      arePageIndexSetsEqual(previousSelection, nextSelection) ? previousSelection : nextSelection,
    );
  }, [activePage, numPages]);
  React.useEffect(() => {
    if (numPages < 1 || initializedSelectionDocumentRef.current === documentId) {
      return;
    }
    const initialPageIndex = Math.max(0, (activePage > 0 ? activePage : 1) - 1);
    const initialSelection = new Set([initialPageIndex]);
    initializedSelectionDocumentRef.current = documentId;
    selectionAnchorPageIndexRef.current = initialPageIndex;
    selectedPageIndexesRef.current = initialSelection;
    setSelectedPageIndexes(initialSelection);
  }, [activePage, documentId, numPages]);
  React.useEffect(() => {
    if (!thumbnailSidebarVisible) {
      alignedThumbnailSidebarDocumentRef.current = null;
      return;
    }
    if (
      activePage < 1 ||
      !thumbnails ||
      alignedThumbnailSidebarDocumentRef.current === documentId
    ) {
      return;
    }
    alignedThumbnailSidebarDocumentRef.current = documentId;
    const frame = window.requestAnimationFrame(() => {
      thumbnails.forDocument(documentId).scrollToThumb(activePage - 1);
    });
    return () => window.cancelAnimationFrame(frame);
  }, [activePage, documentId, thumbnailSidebarVisible, thumbnails]);
  // The zoom plugin only releases its viewport gate for mode-based zoom
  // levels (automatic/fit); with a numeric default the gate would never
  // lift, so apply the initial zoom explicitly once the document loads.
  const initialZoomDocumentRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (!pdfDocument || !zoom) return;
    if (initialZoomDocumentRef.current === documentId) return;
    initialZoomDocumentRef.current = documentId;
    zoom.requestZoom(toZoomLevel(defaultZoom));
  }, [defaultZoom, documentId, pdfDocument, zoom]);
  const scrollToPage = React.useCallback(
    (pageNumber: number, options?: ScrollIntoViewOptions) => {
      scroll?.scrollToPage({
        pageNumber,
        behavior: options?.behavior === "smooth" ? "smooth" : "auto",
      });
    },
    [scroll],
  );
  const selectThumbnailPage = React.useCallback(
    (pageNumber: number, mode: ThumbnailSelectionMode) => {
      const pageIndex = pageNumber - 1;
      if (pageIndex < 0 || pageIndex >= numPages) return;
      suppressActivePageSelectionSyncRef.current = pageIndex;
      setSelectedPageIndexes((previousSelection) => {
        let nextSelection: Set<number>;
        if (mode === "range") {
          const anchorPageIndex =
            selectionAnchorPageIndexRef.current ?? (activePage > 0 ? activePage - 1 : pageIndex);
          nextSelection = getPageIndexRange(anchorPageIndex, pageIndex);
        } else if (mode === "toggle") {
          nextSelection = new Set(previousSelection);
          if (nextSelection.has(pageIndex)) {
            nextSelection.delete(pageIndex);
          } else {
            nextSelection.add(pageIndex);
          }
          selectionAnchorPageIndexRef.current = pageIndex;
        } else {
          nextSelection = new Set([pageIndex]);
          selectionAnchorPageIndexRef.current = pageIndex;
        }
        selectedPageIndexesRef.current = nextSelection;
        return nextSelection;
      });
      scrollToPage(pageNumber);
    },
    [activePage, numPages, scrollToPage],
  );
  React.useImperativeHandle(
    viewerRef,
    () => ({
      scrollToPage,
      scrollToPageArea: (pageNumber, area, options) => {
        const pageSize = pdfDocument?.pages[pageNumber - 1]?.size;
        scroll?.scrollToPage({
          pageNumber,
          ...(pageSize
            ? {
                pageCoordinates: {
                  x: ((area.left ?? 0) / 100) * pageSize.width,
                  y: (area.top / 100) * pageSize.height,
                },
                alignY: 25,
              }
            : {}),
          behavior: options?.behavior === "smooth" ? "smooth" : "auto",
        });
      },
      getViewportElement: () => viewportElementRef.current,
    }),
    [pdfDocument, scroll, scrollToPage],
  );
  const handleDownload = React.useCallback(async () => {
    if (!pdfFile || isPreparingDownload) return;
    setIsPreparingDownload(true);
    try {
      await downloadPdfWithPageRotations({
        fileName: getPdfDownloadFileName(fileName, pdfFile),
        pageRotationDeltas,
        src: pdfFile,
      });
    } catch (error) {
      console.error(error);
    } finally {
      setIsPreparingDownload(false);
    }
  }, [fileName, isPreparingDownload, pageRotationDeltas, pdfFile]);
  const rotateSelectedPages = React.useCallback(
    (direction: -1 | 1) => {
      if (!pdfDocument || !registry || activePage < 1) return;
      const documentState = registry.getStore().getState().core.documents[documentId];
      const currentDocument = documentState?.document ?? pdfDocument;
      const selectedTargetPageIndexes = Array.from(selectedPageIndexesRef.current).filter(
        (pageIndex) => currentDocument.pages[pageIndex],
      );
      const fallbackPageIndex = activePage - 1;
      const targetPageIndexes = (
        selectedTargetPageIndexes.length ? selectedTargetPageIndexes : [fallbackPageIndex]
      )
        .filter((pageIndex) => currentDocument.pages[pageIndex])
        .sort((a, b) => a - b);
      if (targetPageIndexes.length === 0) return;
      const previousDeltas = pageRotationDeltasRef.current;
      const nextDeltas = new Map(previousDeltas);
      const referencePageIndex =
        activePage > 0 && currentDocument.pages[activePage - 1]
          ? activePage - 1
          : targetPageIndexes[0];
      let scrollDelta = 0;
      for (const pageIndex of targetPageIndexes) {
        const currentPage = currentDocument.pages[pageIndex];
        if (!currentPage) continue;
        const previousDelta = previousDeltas.get(pageIndex) ?? 0;
        const nextDelta = normalizeRotation(previousDelta + direction);
        const basePageRotation =
          basePageRotations[pageIndex] ?? normalizeRotation(currentPage.rotation);
        const previousPageRotation = normalizeRotation(basePageRotation + previousDelta);
        const nextPageRotation = normalizeRotation(basePageRotation + nextDelta);
        const previousRotatedSize = getRotatedDimensions({
          height: currentPage.size.height * currentZoomLevel,
          rotation: previousPageRotation,
          width: currentPage.size.width * currentZoomLevel,
        });
        const nextRotatedSize = getRotatedDimensions({
          height: currentPage.size.height * currentZoomLevel,
          rotation: nextPageRotation,
          width: currentPage.size.width * currentZoomLevel,
        });
        const heightDelta = nextRotatedSize.height - previousRotatedSize.height;
        if (pageIndex < referencePageIndex) {
          scrollDelta += heightDelta;
        } else if (pageIndex === referencePageIndex) {
          scrollDelta += heightDelta / 2;
        }
        if (nextDelta) {
          nextDeltas.set(pageIndex, nextDelta);
        } else {
          nextDeltas.delete(pageIndex);
        }
      }
      const store = registry.getStore();
      const viewport = viewportElementRef.current;
      pageRotationDeltasRef.current = nextDeltas;
      flushSync(() => {
        setPageRotationDeltas(nextDeltas);
        store.dispatchToCore(refreshPages(documentId, targetPageIndexes));
      });
      if (viewport && scrollDelta !== 0) {
        viewport.scrollTop += scrollDelta;
      }
      (
        thumbnailPlugin as {
          calculateWindowState?: (documentId: string) => void;
        } | null
      )?.calculateWindowState?.(documentId);
    },
    [
      activePage,
      basePageRotations,
      currentZoomLevel,
      documentId,
      pdfDocument,
      registry,
      thumbnailPlugin,
    ],
  );
  const handleUpload = React.useCallback(
    (file: File) => {
      onUploadFile(file);
      onPdfUpload?.(file);
    },
    [onPdfUpload, onUploadFile],
  );
  const renderPage = React.useCallback(
    (page: PageLayout) => {
      const pageNumber = page.pageNumber;
      const basePageRotation =
        basePageRotations[page.pageIndex] ??
        pdfDocument?.pages[page.pageIndex]?.rotation ??
        normalizeRotation(0);
      const pageRotation = normalizeRotation(
        basePageRotation + (pageRotationDeltas.get(page.pageIndex) ?? 0),
      );
      return (
        <Rotate documentId={documentId} pageIndex={page.pageIndex} rotation={pageRotation}>
          <PagePointerProvider
            documentId={documentId}
            pageIndex={page.pageIndex}
            rotation={pageRotation}
            key={`${page.pageIndex}-${pageRotation}`}
            data-pdf-viewer-page={pageNumber}
            data-pdf-viewer-rotation={rotationToDegrees(pageRotation)}
            className={cn(
              styles.pageFrame,
              "selection:bg-transparent selection:text-inherit",
              pageClassName?.(pageNumber),
            )}
            style={{ backgroundColor: "transparent" }}
            onPointerDown={(event: React.PointerEvent<HTMLDivElement>) =>
              onPagePointerDown?.(event, pageNumber)
            }
            onPointerMove={(event: React.PointerEvent<HTMLDivElement>) =>
              onPagePointerMove?.(event, pageNumber)
            }
            onPointerUp={(event: React.PointerEvent<HTMLDivElement>) =>
              onPagePointerUp?.(event, pageNumber)
            }
            onPointerCancel={(event: React.PointerEvent<HTMLDivElement>) =>
              onPagePointerCancel?.(event, pageNumber)
            }
          >
            <div aria-hidden="true" className="pointer-events-none absolute inset-0 bg-white" />
            <RenderLayer
              documentId={documentId}
              pageIndex={page.pageIndex}
              scale={Math.min(currentZoomLevel, PAGE_BASE_RENDER_MAX_SCALE)}
              dpr={PAGE_BASE_RENDER_DPR}
              className="pointer-events-none absolute inset-0 h-full w-full object-fill opacity-100 blur-[0.35px] transition-none"
            />
            <TilingLayer
              documentId={documentId}
              pageIndex={page.pageIndex}
              key={`tiles-${page.pageIndex}-${pageRotation}`}
              className="pointer-events-none opacity-100 transition-none [&_img]:opacity-100 [&_img]:transition-none"
            />
            <SearchLayer
              documentId={documentId}
              pageIndex={page.pageIndex}
              className="pointer-events-none"
              highlightColor="rgba(253, 224, 71, 0.45)"
              activeHighlightColor="rgba(249, 115, 22, 0.55)"
            />
            <PDFViewerTextSelectionLayer
              documentId={documentId}
              pageIndex={page.pageIndex}
              scale={currentZoomLevel}
            />
            {renderPageOverlay?.({
              pageNumber,
              pageWidth:
                pdfDocument?.pages[page.pageIndex]?.size.width ?? page.width / currentZoomLevel,
              pageHeight:
                pdfDocument?.pages[page.pageIndex]?.size.height ?? page.height / currentZoomLevel,
              scale: currentZoomLevel,
              rotation: rotationToDegrees(pageRotation),
              nativeRotation: rotationToDegrees(basePageRotation),
            })}
          </PagePointerProvider>
        </Rotate>
      );
    },
    [
      basePageRotations,
      currentZoomLevel,
      onPagePointerCancel,
      onPagePointerDown,
      onPagePointerMove,
      onPagePointerUp,
      pageClassName,
      pageRotationDeltas,
      renderPageOverlay,
      documentId,
      pdfDocument,
    ],
  );
  // 当前缩放比例进一份 ref，滚轮换算要用，但不该让监听器跟着重建
  const zoomLevelRef = React.useRef(1);
  React.useEffect(() => {
    zoomLevelRef.current = zoomState.currentZoomLevel;
  }, [zoomState.currentZoomLevel]);

  // 触控板捏合和 ctrl+滚轮都在阅读器内部放大，浏览器不再把整页放大
  React.useEffect(() => {
    const shell = viewerShellRef.current;
    if (!shell || !zoom) return;
    let pending = 0;
    let frame = 0;
    let point = { vx: 0, vy: 0 };

    const flush = () => {
      frame = 0;
      const step = pending;
      pending = 0;
      if (!step) return;
      // 步长按当前比例折算：放得越大，同样的手势推进得越细
      zoom.requestZoomBy(step * zoomLevelRef.current, point);
    };

    const handleWheel = (event: WheelEvent) => {
      // 捏合在浏览器里就是带 ctrlKey 的 wheel，普通滚轮留给滚动
      if (!event.ctrlKey || !event.cancelable) return;
      const viewport = viewportElementRef.current;
      if (!viewport) return;
      event.preventDefault();
      const rect = viewport.getBoundingClientRect();
      point = { vx: event.clientX - rect.left, vy: event.clientY - rect.top };
      // 每帧合并一次，触控板的细碎事件不会把缩放打得一跳一跳。
      // 系数按「一格滚轮 120 约等于 10%」取，捏合的小增量则连续跟手
      pending -= Math.max(-0.12, Math.min(0.12, event.deltaY * 0.0008));
      if (frame === 0) frame = requestAnimationFrame(flush);
    };

    // Safari 的捏合另走手势事件，不拦下来整页还是会被放大
    const stopGesture = (event: Event) => event.preventDefault();

    shell.addEventListener("wheel", handleWheel, { passive: false });
    shell.addEventListener("gesturestart", stopGesture);
    shell.addEventListener("gesturechange", stopGesture);
    return () => {
      shell.removeEventListener("wheel", handleWheel);
      shell.removeEventListener("gesturestart", stopGesture);
      shell.removeEventListener("gesturechange", stopGesture);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [zoom, documentId, viewerShellRef]);

  const closeSearch = React.useCallback(() => {
    setSearchOpen(false);
    searchTriggerRef.current?.focus();
  }, []);

  return (
    <div data-slot="pdf-viewer" className={cn(styles.root, className)}>
      {showToolbar ? (
        <PDFViewerToolbar
          activePage={activePage}
          compactRotate={compactRotate}
          compactZoom={compactZoom}
          controlsDisabled={controlsDisabled}
          currentZoomLevel={currentZoomLevel}
          downloadDisabled={downloadDisabled}
          fileName={fileName}
          isPreparingDownload={isPreparingDownload}
          numPages={numPages}
          searchActive={searchOpen}
          searchHasQuery={search.hasActiveQuery}
          searchTriggerRef={searchTriggerRef}
          sidebarOpen={sidebarOpen}
          showDownload={showDownload}
          showRotateControls={showRotateControls}
          showUpload={showUpload}
          toolbarActions={toolbarActions}
          onDownload={() => void handleDownload()}
          onPageChange={(page) => void scrollToPage(page)}
          onRotate={rotateSelectedPages}
          onToggleSearch={() => setSearchOpen((open) => !open)}
          onToggleSidebar={() => setSidebarOpen((open) => !open)}
          onUploadFile={(file) => void handleUpload(file)}
          onZoomChange={(zoomLevel) => zoom?.requestZoom(zoomLevel)}
          zoomLevel={zoomState.zoomLevel}
        />
      ) : null}
      <section ref={viewerShellRef} className={styles.stage} aria-label="文档预览区">
        <PDFViewerSearchBar
          activeResultIndex={search.activeResultIndex}
          hasActiveQuery={search.hasActiveQuery}
          isBusy={search.isBusy}
          isSettled={search.isSettled}
          open={searchOpen && !controlsDisabled}
          searchDraft={search.searchDraft}
          total={search.total}
          onChange={search.handleSearchDraftChange}
          onClear={search.clearSearch}
          onClose={closeSearch}
          onEnter={search.handleEnter}
          onNavigate={search.navigate}
        />
        {isLoading ? (
          <PDFViewerLoadingSkeleton sidebarInline={sidebarInline} sidebarOpen={sidebarOpen} />
        ) : null}
        <div className={styles.stageInner}>
          <DocumentViewerThumbnailSidebar
            closedInlineClassName={THUMBNAIL_SIDEBAR_CLOSED_CLASS}
            inline={sidebarInline}
            open={thumbnailSidebarVisible}
            widthClassName={THUMBNAIL_SIDEBAR_WIDTH_CLASS}
          >
            {thumbnailSidebarVisible ? (
              <PDFViewerThumbnails
                basePageRotations={basePageRotations}
                documentId={documentId}
                activePage={activePage}
                pageCount={numPages}
                pageRotationDeltas={pageRotationDeltas}
                pdfDocument={pdfDocument}
                selectedPageIndexes={selectedPageIndexes}
                onSelectPage={selectThumbnailPage}
              />
            ) : null}
          </DocumentViewerThumbnailSidebar>
          <PDFViewerScrollAreaViewport
            documentId={documentId}
            className="relative h-full max-h-full min-h-0 min-w-0 flex-1"
          >
            <PDFViewerViewportBridge viewportElementRef={viewportElementRef} />
            <PDFViewerSelectionCopyShortcut documentId={documentId} />
            <PDFViewerSelectionReleaseGuard documentId={documentId} />
            <GlobalPointerProvider documentId={documentId}>
              <PDFViewerScroller
                basePageRotations={basePageRotations}
                documentId={documentId}
                pageRotationDeltas={pageRotationDeltas}
                renderPage={renderPage}
              />
            </GlobalPointerProvider>
            <CopyToClipboard />
          </PDFViewerScrollAreaViewport>
        </div>
      </section>
    </div>
  );
}
function PDFViewerDocumentLoader({
  pdfFile,
  onDocumentLoadSuccess,
  ...innerProps
}: {
  pdfFile: string;
  onDocumentLoadSuccess?: (numPages: number) => void;
} & Omit<PDFViewerInnerProps, "pdfFile" | "documentId" | "document">) {
  const { provides: documentManager } = useDocumentManagerCapability();
  const { activeDocumentId, activeDocument } = useActiveDocument();
  const [loadError, setLoadError] = React.useState(false);
  const openedFileRef = React.useRef<string | null>(null);
  const onDocumentLoadSuccessRef = React.useRef(onDocumentLoadSuccess);
  React.useEffect(() => {
    onDocumentLoadSuccessRef.current = onDocumentLoadSuccess;
  });
  React.useEffect(() => {
    if (!documentManager || !pdfFile) return;
    if (openedFileRef.current === pdfFile) return;
    openedFileRef.current = pdfFile;
    setLoadError(false);
    const previousDocumentIds = documentManager
      .getOpenDocuments()
      .map((openDocument) => openDocument.id);
    const handleOpenError = () => {
      if (openedFileRef.current === pdfFile) setLoadError(true);
    };
    documentManager
      .openDocumentUrl({
        url: pdfFile,
        name: /^data:/i.test(pdfFile) ? "document.pdf" : undefined,
        mode: /^(blob|data):/i.test(pdfFile) ? "full-fetch" : "auto",
      })
      .wait((response) => {
        response.task.wait((openedDocument) => {
          onDocumentLoadSuccessRef.current?.(openedDocument.pageCount);
          previousDocumentIds.forEach((documentIdToClose) => {
            documentManager.closeDocument(documentIdToClose).wait(
              () => undefined,
              () => undefined,
            );
          });
        }, handleOpenError);
      }, handleOpenError);
  }, [documentManager, pdfFile]);
  const document = activeDocument?.status === "loaded" ? activeDocument.document : null;
  const documentFailed = loadError || activeDocument?.status === "error";
  if (!activeDocumentId || documentFailed || !pdfFile) {
    return (
      <PDFViewerFallbackShell
        className={innerProps.className}
        defaultZoom={innerProps.defaultZoom}
        fileName={innerProps.fileName}
        showDownload={innerProps.showDownload}
        showRotateControls={innerProps.showRotateControls}
        showToolbar={innerProps.showToolbar}
        showUpload={innerProps.showUpload}
        sidebarOpen={false}
        state={!pdfFile ? "empty" : documentFailed ? "error" : "loading"}
        toolbarActions={innerProps.toolbarActions}
        onUploadFile={(file) => {
          innerProps.onUploadFile(file);
          innerProps.onPdfUpload?.(file);
        }}
      />
    );
  }
  return (
    <PDFViewerInner
      key={activeDocumentId}
      {...innerProps}
      pdfFile={pdfFile}
      documentId={activeDocumentId}
      document={document}
    />
  );
}
export const PDFViewer = React.forwardRef<PDFViewerHandle, PDFViewerProps>(function PDFViewer(
  {
    className,
    defaultZoom = DEFAULT_ZOOM,
    fileName,
    resolveScrollAreaViewport,
    showDownload = true,
    showRotateControls = true,
    showToolbar = true,
    showUpload = true,
    src,
    toolbarActions,
    pageClassName,
    renderPageOverlay,
    onActivePageChange,
    onDocumentLoadSuccess,
    onPdfUpload,
    onPagePointerDown,
    onPagePointerMove,
    onPagePointerUp,
    onPagePointerCancel,
  },
  ref,
) {
  const { engine, error: engineError } = useSharedPdfEngine();
  const [uploadedPdfFile, setUploadedPdfFile] = React.useState<{
    src: string | undefined;
    url: string | null;
  }>(() => ({ src, url: null }));
  const uploadedPdfUrl = uploadedPdfFile.src === src ? uploadedPdfFile.url : null;
  const pdfFile = React.useMemo(
    () => uploadedPdfUrl ?? getPdfSourceUrl(src ?? ""),
    [uploadedPdfUrl, src],
  );
  React.useEffect(
    () => () => {
      if (uploadedPdfUrl) URL.revokeObjectURL(uploadedPdfUrl);
    },
    [uploadedPdfUrl],
  );
  const handleUploadFile = React.useCallback(
    (nextFile: File) => {
      const nextUrl = URL.createObjectURL(nextFile);
      setUploadedPdfFile({ src, url: nextUrl });
    },
    [src],
  );
  // Plugin registrations are created once per viewer instance.
  const [plugins] = React.useState(() => [
    createPluginRegistration(DocumentManagerPluginPackage),
    createPluginRegistration(ViewportPluginPackage, {
      viewportGap: PAGE_GAP,
    }),
    createPluginRegistration(ScrollPluginPackage, {
      defaultPageGap: PAGE_GAP,
      defaultBufferSize: 2,
    }),
    createPluginRegistration(RenderPluginPackage),
    createPluginRegistration(TilingPluginPackage, {
      tileSize: 768,
      overlapPx: 2.5,
      extraRings: 0,
    }),
    createPluginRegistration(InteractionManagerPluginPackage),
    createPluginRegistration(SelectionPluginPackage, {
      marquee: { enabled: false },
    }),
    createPluginRegistration(SearchPluginPackage, {
      showAllResults: true,
    }),
    createPluginRegistration(ThumbnailPluginPackage, {
      width: THUMBNAIL_WIDTH,
      gap: THUMBNAIL_GAP,
      imagePadding: THUMBNAIL_IMAGE_PADDING,
      labelHeight: THUMBNAIL_LABEL_HEIGHT,
      paddingY: THUMBNAIL_PANE_PADDING_Y,
      buffer: 3,
      autoScroll: true,
      scrollBehavior: "auto",
    }),
    createPluginRegistration(ZoomPluginPackage, {
      defaultZoomLevel: toZoomLevel(defaultZoom),
      minZoom: ZOOM_OPTIONS[0],
      maxZoom: ZOOM_OPTIONS[ZOOM_OPTIONS.length - 1],
    }),
    createPluginRegistration(RotatePluginPackage),
  ]);
  if (engineError) {
    return (
      <PDFViewerFallbackShell
        className={className}
        defaultZoom={defaultZoom}
        errorMessage="无法加载 PDF 阅读引擎，请刷新重试。"
        fileName={fileName}
        showDownload={showDownload}
        showRotateControls={showRotateControls}
        showToolbar={showToolbar}
        showUpload={showUpload}
        sidebarOpen={false}
        state="error"
        toolbarActions={toolbarActions}
        onUploadFile={(file) => {
          handleUploadFile(file);
          onPdfUpload?.(file);
        }}
      />
    );
  }
  if (!engine) {
    return (
      <PDFViewerFallbackShell
        className={className}
        defaultZoom={defaultZoom}
        fileName={fileName}
        showDownload={showDownload}
        showRotateControls={showRotateControls}
        showToolbar={showToolbar}
        showUpload={showUpload}
        sidebarOpen={false}
        state="loading"
        toolbarActions={toolbarActions}
        onUploadFile={(file) => {
          handleUploadFile(file);
          onPdfUpload?.(file);
        }}
      />
    );
  }
  return (
    <PDFViewerScrollAreaResolverContext.Provider
      value={resolveScrollAreaViewport ?? resolveDefaultScrollAreaViewport}
    >
      <EmbedPDF engine={engine} plugins={plugins}>
        <PDFViewerDocumentLoader
          viewerRef={ref}
          pdfFile={pdfFile}
          defaultZoom={defaultZoom}
          className={className}
          fileName={fileName}
          showDownload={showDownload}
          showToolbar={showToolbar}
          showRotateControls={showRotateControls}
          showUpload={showUpload}
          toolbarActions={toolbarActions}
          pageClassName={pageClassName}
          renderPageOverlay={renderPageOverlay}
          onActivePageChange={onActivePageChange}
          onDocumentLoadSuccess={onDocumentLoadSuccess}
          onPdfUpload={onPdfUpload}
          onPagePointerDown={onPagePointerDown}
          onPagePointerMove={onPagePointerMove}
          onPagePointerUp={onPagePointerUp}
          onPagePointerCancel={onPagePointerCancel}
          onUploadFile={handleUploadFile}
        />
      </EmbedPDF>
    </PDFViewerScrollAreaResolverContext.Provider>
  );
});
function InlineSpinner({ className }: { className?: string }) {
  return (
    <LoaderCircle
      size={15}
      strokeWidth={1.9}
      role="status"
      aria-label="加载中"
      className={cn(styles.spinner, className)}
    />
  );
}
