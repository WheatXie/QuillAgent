/**
 * 块坐标到页内跳转位置的换算。两套坐标系只差旋转，
 * 方向搞反就会落到页中别的段落，所以把推导写成一处，别处只调这里的函数。
 *
 * 载荷坐标：pt、原点左上、方向已按该页 rotation 摆正（后端 _page_meta 的 rect 已摆正）。
 * scrollToPageArea 收的上边：相对未旋转页高的百分比，旋转由阅读器施加在整页上。
 * 所以块坐标要先逆变换回未旋转方向，再取上边比例送过去。
 */
import type { BBox, BlocksPayload, PageMeta } from "@/api";

/** 页框尺寸，pt，方向与块坐标一致 */
export interface FrameSize {
  width: number;
  height: number;
}

/** 按页码查页面元信息，留在纯几何模块内部避免运行期依赖 api */
function metaOf(payload: BlocksPayload, page: number): PageMeta | null {
  return payload.pages.find((meta) => meta.page === page) ?? null;
}

/** 取某页的摆正尺寸。载荷里缺这页或尺寸无效就没法换算，调用方跳过即可 */
export function frameOf(payload: BlocksPayload, page: number): FrameSize | null {
  const meta = metaOf(payload, page);
  if (
    !meta ||
    !Number.isFinite(meta.width) ||
    !Number.isFinite(meta.height) ||
    meta.width <= 0 ||
    meta.height <= 0
  ) {
    return null;
  }
  return { width: meta.width, height: meta.height };
}

/** 取某页旋转角。缺页或非有限值时按 0 处理，宁可算错方向也不要整篇跳不动 */
export function rotationOf(payload: BlocksPayload, page: number): number {
  const rotation = metaOf(payload, page)?.rotation;
  return typeof rotation === "number" && Number.isFinite(rotation) ? rotation : 0;
}

type Quarter = 0 | 90 | 180 | 270;

/** PDF 只允许 90 的整数倍，先归一再落到四个值上 */
function quarterTurn(rotation: number): Quarter {
  if (!Number.isFinite(rotation)) return 0;
  const wrapped = (((Math.round(rotation / 90) * 90) % 360) + 360) % 360;
  if (wrapped === 90) return 90;
  if (wrapped === 180) return 180;
  if (wrapped === 270) return 270;
  return 0;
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

/**
 * 把块框裁剪到页框内；非有限数、宽或高 ≤ 0、或完全落在页外都返回 null。
 * 部分越界的框先截回页内再换算，既保留落点也不让高亮溢出页框。
 */
export function clipBox(box: BBox, frame: FrameSize): BBox | null {
  if (
    !Number.isFinite(frame.width) ||
    !Number.isFinite(frame.height) ||
    frame.width <= 0 ||
    frame.height <= 0
  ) {
    return null;
  }
  const [x0, y0, x1, y1] = box;
  if (
    !Number.isFinite(x0) ||
    !Number.isFinite(y0) ||
    !Number.isFinite(x1) ||
    !Number.isFinite(y1)
  ) {
    return null;
  }
  if (x1 <= x0 || y1 <= y0) return null;
  const cx0 = Math.max(0, Math.min(frame.width, x0));
  const cy0 = Math.max(0, Math.min(frame.height, y0));
  const cx1 = Math.max(0, Math.min(frame.width, x1));
  const cy1 = Math.max(0, Math.min(frame.height, y1));
  if (cx1 <= cx0 || cy1 <= cy0) return null;
  return [cx0, cy0, cx1, cy1];
}

/** 块在未旋转页框里的归一化外接框；先裁剪到页内，两角各自变换后取 min/max，翻转由它自动吃掉 */
function rawBox(
  box: BBox,
  frame: FrameSize,
  turn: Quarter,
): { u0: number; v0: number; u1: number; v1: number } | null {
  const clipped = clipBox(box, frame);
  if (!clipped) return null;
  const [x0, y0, x1, y1] = clipped;
  const a = toRaw(x0 / frame.width, y0 / frame.height, turn);
  const b = toRaw(x1 / frame.width, y1 / frame.height, turn);
  return {
    u0: Math.min(a[0], b[0]),
    v0: Math.min(a[1], b[1]),
    u1: Math.max(a[0], b[0]),
    v1: Math.max(a[1], b[1]),
  };
}

/**
 * 跳到块要用 scrollToPageArea 的 top，它是「相对未旋转页高的百分比」，
 * 分子取块在未旋转方向的上边，旋转页上这个上边可能来自摆正方向的左边。
 * 框无效或完全落在页外时退回页顶 0，不抛异常。
 */
export function anchorTopPercent(box: BBox, frame: FrameSize, rotation: number): number {
  const raw = rawBox(box, frame, quarterTurn(rotation));
  if (!raw) return 0;
  return Math.min(100, Math.max(0, raw.v0 * 100));
}

/** 页内叠加层用的百分比框，坐标系与阅读器的页容器一致：未旋转、左上原点 */
export interface PageBoxPercent {
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * 把块坐标换到叠加层能直接用的百分比框。缩放只改页的像素尺寸，
 * 百分比不变，所以高亮在任意缩放下都贴着同一行。
 */
export function pageBoxPercent(
  box: BBox,
  frame: FrameSize,
  rotation: number,
): PageBoxPercent | null {
  const raw = rawBox(box, frame, quarterTurn(rotation));
  if (!raw) return null;
  return {
    left: raw.u0 * 100,
    top: raw.v0 * 100,
    width: Math.max(0, (raw.u1 - raw.u0) * 100),
    height: Math.max(0, (raw.v1 - raw.v0) * 100),
  };
}
