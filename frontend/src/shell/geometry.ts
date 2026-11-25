/**
 * 块坐标到阅读器叠加层的换算。两套坐标系只差旋转与缩放，
 * 但方向搞反就会整体偏移半页，所以把推导写成一处，别处只调这里的函数。
 *
 * 载荷坐标：pt、原点左上、方向已按该页 rotation 摆正（后端 _page_meta 的 rect 已摆正）。
 * 叠加层容器：@embedpdf 的 PagePointerProvider，尺寸是「未旋转页框 × 缩放」的 px，
 * 旋转由外层 CSS 矩阵施加。所以块坐标要先逆变换回未旋转方向，外层再转回去才刚好重合。
 */
import { pageMeta, type BBox, type BlockOut, type BlocksPayload } from "@/api";

/** 页框尺寸，pt，方向与块坐标一致 */
export interface FrameSize {
  width: number;
  height: number;
}

/** 叠加层的一个色块，px，原点在未旋转页框左上 */
export interface OverlayRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** 未旋转页框的像素尺寸，取自 overlay 回调给的 pageWidth/pageHeight */
export interface OverlayFrame {
  pageWidth: number;
  pageHeight: number;
}

/** 取某页的摆正尺寸。载荷里缺这页就没法换算，调用方跳过即可 */
export function frameOf(payload: BlocksPayload, page: number): FrameSize | null {
  const meta = pageMeta(payload, page);
  return meta ? { width: meta.width, height: meta.height } : null;
}

/** 取某页旋转角。缺页时按 0 处理，宁可摆错方向也不要整页不画 */
export function rotationOf(payload: BlocksPayload, page: number): number {
  return pageMeta(payload, page)?.rotation ?? 0;
}

type Quarter = 0 | 90 | 180 | 270;

/** PDF 只允许 90 的整数倍，先归一再落到四个值上 */
function quarterTurn(rotation: number): Quarter {
  const wrapped = (((Math.round(rotation / 90) * 90) % 360) + 360) % 360;
  if (wrapped === 90) return 90;
  if (wrapped === 180) return 180;
  if (wrapped === 270) return 270;
  return 0;
}

/** 是否为奇数次旋转：这种页在屏幕上宽高互换 */
function isOddTurn(turn: Quarter): boolean {
  return turn === 90 || turn === 270;
}

/**
 * 摆正方向的一对归一化坐标 → 未旋转方向的归一化坐标。
 * 四条公式就是 CSS 矩阵 matrix(0,1,-1,0,h,0) 等的逆运算。
 */
function toRaw(u: number, v: number, turn: Quarter): readonly [number, number] {
  if (turn === 90) return [v, 1 - u];
  if (turn === 180) return [1 - u, 1 - v];
  if (turn === 270) return [1 - v, u];
  return [u, v];
}

/** 块在未旋转页框里的归一化外接框；两角各自变换后取 min/max，翻转由它自动吃掉 */
function rawBox(
  box: BBox,
  frame: FrameSize,
  turn: Quarter,
): { u0: number; v0: number; u1: number; v1: number } | null {
  if (frame.width <= 0 || frame.height <= 0) return null;
  const [x0, y0, x1, y1] = box;
  const a = toRaw(x0 / frame.width, y0 / frame.height, turn);
  const b = toRaw(x1 / frame.width, y1 / frame.height, turn);
  return {
    u0: Math.min(a[0], b[0]),
    v0: Math.min(a[1], b[1]),
    u1: Math.max(a[0], b[0]),
    v1: Math.max(a[1], b[1]),
  };
}

/** 一个块要画的框。多框块（同一切片被栏缝切开）比外接框准，只有一个框时两者相同 */
export function blockBoxes(block: BlockOut): readonly BBox[] {
  return block.rects.length > 1 ? block.rects : [block.bbox];
}

/** 块在叠加层里的色块，px。旋转 90/270 时未旋转页的宽轴对应摆正页的高轴，两个尺寸要换位 */
export function overlayRects(
  block: BlockOut,
  frame: FrameSize,
  rotation: number,
  overlay: OverlayFrame,
): OverlayRect[] {
  const turn = quarterTurn(rotation);
  const odd = isOddTurn(turn);
  const rawWidth = odd ? overlay.pageHeight : overlay.pageWidth;
  const rawHeight = odd ? overlay.pageWidth : overlay.pageHeight;
  const rects: OverlayRect[] = [];
  for (const box of blockBoxes(block)) {
    const raw = rawBox(box, frame, turn);
    if (!raw) return rects;
    rects.push({
      left: raw.u0 * rawWidth,
      top: raw.v0 * rawHeight,
      width: (raw.u1 - raw.u0) * rawWidth,
      height: (raw.v1 - raw.v0) * rawHeight,
    });
  }
  return rects;
}

/**
 * 跳到块要用 scrollToPageArea 的 top，它是「相对未旋转页高的百分比」，
 * 分子取块在未旋转方向的上边，旋转页上这个上边可能来自摆正方向的左边。
 */
export function anchorTopPercent(box: BBox, frame: FrameSize, rotation: number): number {
  const raw = rawBox(box, frame, quarterTurn(rotation));
  if (!raw) return 0;
  return Math.min(100, Math.max(0, raw.v0 * 100));
}
