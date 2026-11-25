/** 阅读区面板：有文件时铺阅读器并叠高亮层，没文件时是空态 */
import { useEffect, useMemo, useRef, type RefObject } from "react";
import { FileText } from "lucide-react";
import type { BlockOut, BlocksPayload, FileNode } from "@/api";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import {
  PDFViewer,
  type PDFViewerHandle,
  type PDFViewerPageOverlayProps,
} from "@/components/extend/pdf-viewer";
import { BlockHighlight } from "./BlockHighlight";

export interface ReaderPanelProps {
  reading: FileNode | null;
  src: string;
  /** 目录面板点条目、文字块列表点条目时用它跳转 */
  viewerRef: RefObject<PDFViewerHandle | null>;
  payload: BlocksPayload | null;
  /** 当前高亮的块 */
  highlighted: readonly BlockOut[];
  onClearHighlight: () => void;
  /** 滚动容器交给上层，目录跟随滚动要量页的位置 */
  onViewportReady: (element: HTMLDivElement | null) => void;
}

/** 按下与抬起的位移超过这个像素就当成在选文字，不当成点空白 */
const CLICK_SLOP = 4;

/** 阅读区本体，文件名由阅读器自己的工具栏承担，不再单开一条标签 */
export function ReaderPanel({
  reading,
  src,
  viewerRef,
  payload,
  highlighted,
  onClearHighlight,
  onViewportReady,
}: ReaderPanelProps) {
  const downAt = useRef<{ x: number; y: number } | null>(null);

  // 高亮层按页渲染，函数要稳定，否则每帧都重建整页内容
  const overlay = useMemo(() => {
    if (!payload || highlighted.length === 0) return undefined;
    return (props: PDFViewerPageOverlayProps) => (
      <BlockHighlight payload={payload} blocks={highlighted} {...props} />
    );
  }, [payload, highlighted]);

  // Esc 取消。焦点常在阅读器内部的工具栏上，挂在 window 才收得到
  useEffect(() => {
    if (highlighted.length === 0) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClearHighlight();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [highlighted.length, onClearHighlight]);

  /**
   * 滚动容器要等阅读器把文档挂上之后才存在，onDocumentLoadSuccess 那一刻拿到的是 null，
   * 所以按帧找一次，找到就交出去；换了文档还要重新找，容器可能整个重建。
   */
  useEffect(() => {
    if (!reading) {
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
  }, [reading, src, viewerRef, onViewportReady]);

  if (!reading) {
    return (
      <main className="card" aria-label="阅读区">
        <div className="stageBody emptyStage">
          <EmptyState
            title="选一篇论文开始读"
            description="左侧文件树点开 PDF，解析结果进右侧信息栏"
            icon={<FileText size={20} strokeWidth={1.7} />}
          />
        </div>
      </main>
    );
  }

  return (
    <main className="card" aria-label="阅读区">
      <div className="stageBody">
        <PDFViewer
          ref={viewerRef}
          src={src}
          fileName={reading.name}
          showUpload={false}
          className="viewer"
          renderPageOverlay={overlay}
          onDocumentLoadSuccess={() => {
            // 加载成功这一刻容器有时还没挂上，拿到空值就交给下面的轮询，别把已有容器清掉
            const element = viewerRef.current?.getViewportElement();
            if (element) onViewportReady(element);
          }}
          onPagePointerDown={(event) => {
            downAt.current = { x: event.clientX, y: event.clientY };
          }}
          onPagePointerUp={(event) => {
            const start = downAt.current;
            downAt.current = null;
            if (!start) return;
            const moved = Math.hypot(event.clientX - start.x, event.clientY - start.y);
            if (moved <= CLICK_SLOP) onClearHighlight();
          }}
        />
      </div>
    </main>
  );
}
