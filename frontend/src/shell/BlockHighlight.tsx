/**
 * 阅读器上的块高亮层：每页一层，坐标换算全部交给 geometry，
 * 这里只负责把算出来的框按类型上色。层本身不吃指针事件，
 * 否则点空白取消、选中文字都会被这层挡住。
 */
import type { BlockOut, BlocksPayload } from "@/api";
import type { PDFViewerPageOverlayProps } from "@/components/extend/pdf-viewer";
import { TYPE_TONE } from "./block-tone";
import { frameOf, overlayRects, rotationOf } from "./geometry";

export interface BlockHighlightProps extends PDFViewerPageOverlayProps {
  payload: BlocksPayload;
  /** 要高亮的块，通常只有一个；多选留了余地 */
  blocks: readonly BlockOut[];
}

/** 单页高亮层。pageWidth/pageHeight 是未旋转页框的像素尺寸，rotation 是载荷方向 */
export function BlockHighlight({
  payload,
  blocks,
  pageNumber,
  pageWidth,
  pageHeight,
}: BlockHighlightProps) {
  const frame = frameOf(payload, pageNumber);
  if (!frame) return null;
  // 页内旋转用载荷里的角度，不用回调给的 rotation：回调含用户手动旋转的增量，
  // 那部分由外层 CSS 矩阵作用在整页上，色块跟着一起转才对得上。
  const rotation = rotationOf(payload, pageNumber);
  const boxes = blocks
    .filter((block) => block.page === pageNumber)
    .flatMap((block) =>
      overlayRects(block, frame, rotation, { pageWidth, pageHeight }).map((rect, index) => ({
        key: `${block.id}-${index}`,
        tone: TYPE_TONE[block.type],
        rect,
      })),
    );
  if (boxes.length === 0) return null;
  return (
    <div className="blockHighlightLayer" aria-hidden="true">
      {boxes.map((box) => (
        <span
          key={box.key}
          className="blockHighlight"
          data-tone={box.tone}
          style={{
            left: box.rect.left,
            top: box.rect.top,
            width: box.rect.width,
            height: box.rect.height,
          }}
        />
      ))}
    </div>
  );
}
