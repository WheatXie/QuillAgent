import type { NormalizedBox } from "@/api";
import { buildReadingContextPayload, type ReaderBinding } from "./readingContext.ts";

export interface CropPreview {
  page: number;
  image: ImageData;
}

// 只在收到 crop_response 时同步读取现有 PDF 底图。坐标来自本轮授权快照，
// 页面标记只作核对，不能扩大范围。旋转或缺少底图时保留纯文字回执。
export function captureLocalSelectionCrop(
  meta: unknown,
  hasVisualConsent: boolean,
): CropPreview | undefined {
  if (!hasVisualConsent || !meta || typeof meta !== "object" || typeof document === "undefined") {
    return;
  }
  const {
    activeFileId,
    mode,
    readingBinding: binding,
  } = meta as { activeFileId?: string; mode?: string; readingBinding?: ReaderBinding };
  if (
    mode !== "agent" ||
    binding?.visualAllowOnce !== true ||
    binding.selection?.nativeRotation !== 0 ||
    binding.fileId !== activeFileId
  ) {
    return;
  }
  try {
    const { reading_context: context } = buildReadingContextPayload({
      binding,
      mode,
      modelSupportsVision: hasVisualConsent,
    });
    const selection = context?.selection;
    if (
      !context?.visual?.allow_once ||
      context.visual.rotation !== 0 ||
      !selection?.box ||
      selection.page !== binding.page
    ) {
      return;
    }
    const { page, box } = selection;
    const source = matchedPageImage(binding.fileId, page, box);
    if (!source) return;
    const [x0, y0, x1, y1] = box;
    // 两端都向选区内取整，避免读到边框外的相邻像素。
    const sx = Math.ceil(x0 * source.naturalWidth);
    const sy = Math.ceil(y0 * source.naturalHeight);
    const sw = Math.floor(x1 * source.naturalWidth) - sx;
    const sh = Math.floor(y1 * source.naturalHeight) - sy;
    if (sw < 2 || sh < 2) return;
    const scale = Math.min(1, 220 / sw, 148 / sh);
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(sw * scale));
    canvas.height = Math.max(1, Math.round(sh * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(source, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
    return { page, image: ctx.getImageData(0, 0, canvas.width, canvas.height) };
  } catch {
    return;
  }
}

function matchedPageImage(activeFileId: string, page: number, box: NormalizedBox) {
  const markers = document.querySelectorAll<HTMLElement>('[data-chat-selection="true"]');
  const marker = markers[0];
  if (markers.length !== 1 || marker.dataset.chatFileId !== activeFileId) return;
  const frame = marker.closest<HTMLElement>("[data-pdf-viewer-page]");
  if (
    frame?.dataset.pdfViewerPage !== String(page) ||
    frame.dataset.pdfViewerRotation !== "0" ||
    frame.closest("[data-mode][data-page]")?.getAttribute("data-page") !== String(page)
  ) {
    return;
  }
  const source = frame.querySelector<HTMLImageElement>(":scope > img.object-fill");
  if (!source?.complete || !source.naturalWidth || !source.naturalHeight) return;
  const [x0, y0, x1, y1] = box;
  const { width, height, left, top } = source.getBoundingClientRect();
  const rect = marker.getBoundingClientRect();
  const matches = (actual: number, expected: number) => Math.abs(actual - expected) <= 0.5;
  if (
    !(width > 0 && height > 0) ||
    !matches(rect.left - left, x0 * width) ||
    !matches(rect.top - top, y0 * height) ||
    !matches(rect.right - left, x1 * width) ||
    !matches(rect.bottom - top, y1 * height)
  ) {
    return;
  }

  return source;
}
