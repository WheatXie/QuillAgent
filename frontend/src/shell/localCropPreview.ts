/**
 * 仅在当前回合明确获得局部读图授权时，从浏览器已渲染的当页 PDF 局部元素截取最小选区缩略图 Blob：
 * - 不发任何网络请求、不截全屏、不建整页副本、不落盘、不写历史
 * - 仅返回短驻内存的 object URL，调用方必须在未收到 crop_response / 切轮 / 卸载时立即 revoke
 * - 页面不可见、画布不可读或无 DOM 环境时静默返回 null，界面只显示真实文字状态
 */
import type { AttachedSelection } from "./readingContext";

const MAX_THUMB_WIDTH = 220;
const MAX_THUMB_HEIGHT = 148;

function clamp01(value: number): number {
  return Math.max(0, Math.min(1, value));
}

export async function captureLocalSelectionCrop(
  selection: AttachedSelection | null | undefined,
): Promise<string | null> {
  if (typeof document === "undefined" || !selection?.box) return null;
  const [x0, y0, x1, y1] = selection.box;
  if (x1 <= x0 || y1 <= y0) return null;

  try {
    const pageEl = document.querySelector<HTMLElement>(
      `[data-pdf-viewer-page="${selection.page}"]`,
    );
    if (!pageEl) return null;

    // 优先取当前页已渲染的底图 img 或 canvas（不重新渲染、不拷贝整页）
    const source =
      pageEl.querySelector<HTMLImageElement>("img") ??
      pageEl.querySelector<HTMLCanvasElement>("canvas");
    if (!source) return null;

    const srcW = source instanceof HTMLImageElement ? source.naturalWidth : source.width;
    const srcH = source instanceof HTMLImageElement ? source.naturalHeight : source.height;
    if (srcW < 4 || srcH < 4) return null;

    const srcRect = source.getBoundingClientRect();
    const selEl = pageEl.querySelector<HTMLElement>('[data-chat-selection="true"]');
    let rx0 = clamp01(x0);
    let ry0 = clamp01(y0);
    let rx1 = clamp01(x1);
    let ry1 = clamp01(y1);

    if (selEl && srcRect.width > 4 && srcRect.height > 4) {
      const selRect = selEl.getBoundingClientRect();
      if (selRect.width > 2 && selRect.height > 2) {
        rx0 = clamp01((selRect.left - srcRect.left) / srcRect.width);
        ry0 = clamp01((selRect.top - srcRect.top) / srcRect.height);
        rx1 = clamp01((selRect.right - srcRect.left) / srcRect.width);
        ry1 = clamp01((selRect.bottom - srcRect.top) / srcRect.height);
      }
    }

    const sx = Math.floor(rx0 * srcW);
    const sy = Math.floor(ry0 * srcH);
    const sw = Math.max(1, Math.ceil((rx1 - rx0) * srcW));
    const sh = Math.max(1, Math.ceil((ry1 - ry0) * srcH));
    if (sw < 2 || sh < 2) return null;

    const scale = Math.min(1, MAX_THUMB_WIDTH / sw, MAX_THUMB_HEIGHT / sh);
    const outW = Math.max(1, Math.round(sw * scale));
    const outH = Math.max(1, Math.round(sh * scale));

    const canvas = document.createElement("canvas");
    canvas.width = outW;
    canvas.height = outH;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.drawImage(source, sx, sy, sw, sh, 0, 0, outW, outH);

    const blob = await new Promise<Blob | null>((resolve) => {
      try {
        canvas.toBlob((result) => resolve(result), "image/png");
      } catch {
        resolve(null);
      }
    });
    if (!blob) return null;
    return URL.createObjectURL(blob);
  } catch {
    return null;
  }
}

export function revokeCropPreview(url: string | null | undefined): void {
  if (!url) return;
  try {
    URL.revokeObjectURL(url);
  } catch {
    // 忽略重复释放
  }
}
