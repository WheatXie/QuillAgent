/** 阅读区面板：有文件时直接铺阅读器，没文件时是空态 */
import type { RefObject } from "react";
import { FileText } from "lucide-react";
import type { FileNode } from "@/api";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import { PDFViewer, type PDFViewerHandle } from "@/components/extend/pdf-viewer";

export interface ReaderPanelProps {
  reading: FileNode | null;
  src: string;
  /** 目录面板点条目时用它跳页 */
  viewerRef: RefObject<PDFViewerHandle | null>;
}

/** 阅读区本体，文件名由阅读器自己的工具栏承担，不再单开一条标签 */
export function ReaderPanel({ reading, src, viewerRef }: ReaderPanelProps) {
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
        />
      </div>
    </main>
  );
}
