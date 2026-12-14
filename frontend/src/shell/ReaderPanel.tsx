/** 阅读区面板：有文件时铺阅读器，没文件时是空态 */
import { useCallback, useEffect, useState, type RefObject } from "react";
import { FileText, PanelRightOpen } from "lucide-react";
import type { FileNode } from "@/api";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import {
  PDFViewer,
  type PDFViewerHandle,
  type PDFViewerPageOverlayProps,
} from "@/components/extend/pdf-viewer";
import { pageBoxPercent } from "./geometry";
import type { RefHighlight } from "./refs";

export interface ReaderPanelProps {
  reading: FileNode | null;
  src: string;
  /** 目录面板点条目时用它跳转 */
  viewerRef: RefObject<PDFViewerHandle | null>;
  /** 滚动容器交给上层，目录跟随滚动要量页的位置 */
  onViewportReady: (element: HTMLDivElement | null) => void;
  /** 引用定位到的原文范围，换文件时上层会清空 */
  highlight: RefHighlight | null;
  /** 信息栏被折起来时，这里出一个小按钮把它叫回来 */
  metaHidden: boolean;
  onShowMeta: () => void;
}

/** 阅读区本体，文件名由阅读器自己的工具栏承担，不再单开一条标签 */
export function ReaderPanel({
  reading,
  src,
  viewerRef,
  onViewportReady,
  highlight,
  metaHidden,
  onShowMeta,
}: ReaderPanelProps) {
  // 哪一份 src 的文档已经挂上；换文件后要等新的 onDocumentLoadSuccess
  const [readySrc, setReadySrc] = useState<string | null>(null);

  /**
   * 滚动容器要等阅读器把文档挂上之后才存在，onDocumentLoadSuccess 那一刻拿到的是 null，
   * 所以按帧找一次，找到就交出去；换了文档还要重新找，容器可能整个重建。
   */
  useEffect(() => {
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

  // 只给命中页画一条行框：百分比定位，阅读器缩放时页尺寸变了但比例不变
  const renderOverlay = useCallback(
    ({ pageNumber }: PDFViewerPageOverlayProps) => {
      if (!highlight || highlight.page !== pageNumber || !highlight.bbox || !highlight.frame) {
        return null;
      }
      const box = pageBoxPercent(highlight.bbox, highlight.frame, highlight.rotation);
      if (!box) return null;
      return (
        <div
          className="refHighlight"
          data-ref-highlight={pageNumber}
          aria-hidden="true"
          style={{
            left: `${box.left}%`,
            top: `${box.top}%`,
            width: `${box.width}%`,
            height: `${box.height}%`,
          }}
        />
      );
    },
    [highlight],
  );

  return (
    <main className="card" aria-label="阅读区">
      {metaHidden && (
        <Tooltip content="显示文献信息" side="left">
          <button
            type="button"
            className="readerRestore"
            aria-label="显示文献信息"
            onClick={onShowMeta}
          >
            <PanelRightOpen size={16} strokeWidth={1.8} />
          </button>
        </Tooltip>
      )}
      {reading ? (
        <div className="stageBody">
          <PDFViewer
            ref={viewerRef}
            src={src}
            fileName={reading.name}
            showUpload={false}
            /* 阅读区是主体：默认按卡宽铺满，窗口窄了也不出现横向裁切 */
            defaultZoom="fit-width"
            className="viewer"
            renderPageOverlay={renderOverlay}
            onDocumentLoadSuccess={() => {
              // 新文档真正挂上才放行；容器由上面的轮询等这个信号后再交出去
              setReadySrc(src);
            }}
          />
        </div>
      ) : (
        <div className="stageBody emptyStage">
          <EmptyState title="未选择文档" icon={<FileText size={20} strokeWidth={1.7} />} />
        </div>
      )}
    </main>
  );
}
