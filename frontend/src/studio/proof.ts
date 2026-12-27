import { PdfErrorCode, type PdfEngine } from "@embedpdf/models";
import { failureOf } from "../api.ts";
import { uniqueId, type Content } from "./protocol.ts";
import type { Replica } from "./replica";

export type ExportFormat = "pdf" | "md" | "html";

/** 预览和直接下载都等待同一条保存队列。未确认的内容不能借用上一次成功的版本。 */
export async function exportCopy<T extends Content>(
  doc: Replica<T>,
  path: string,
  format: ExportFormat,
  signal?: AbortSignal,
) {
  signal?.throwIfAborted();
  const saved = await doc.flush();
  signal?.throwIfAborted();
  const state = doc.get();
  if (!saved || state.doc !== saved || state.phase !== "ready" || doc.changed()) {
    throw Error(
      state.phase === "conflict"
        ? "稿件版本有冲突，请先返回编辑器处理。"
        : "当前修改尚未保存，请先返回编辑器完成保存。",
    );
  }
  if (saved.busy) throw Error("请先完成正在进行的编辑。");
  const layout = saved.content.kind === "draft" ? saved.content.layout : null;
  const response = await fetch(
    path + (saved.content.kind === "draft" ? "/export/" + format : "/pdf"),
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: saved.version }),
      signal,
    },
  );
  if (!response.ok) throw await failureOf(response);
  const blob = await response.blob();
  signal?.throwIfAborted();
  if (!blob.size) throw Error("导出的副本为空，请重试。");
  return { version: saved.version, layout, blob };
}

export type ExportCopy = Awaited<ReturnType<typeof exportCopy>>;
export type Proof = Awaited<ReturnType<typeof openProof>>;

/** 不把短期稿件放进阅读器的长期缩略图缓存。关闭时只释放本次文档，保留共享引擎。 */
export async function openProof(engine: PdfEngine, blob: Blob, signal: AbortSignal) {
  signal.throwIfAborted();
  const content = await blob.arrayBuffer();
  signal.throwIfAborted();
  const doc = await engine.openDocumentBuffer({ id: "proof-" + uniqueId(), content }).toPromise();
  const images = new Map<number, string>();
  function close() {
    for (const url of images.values()) URL.revokeObjectURL(url);
    images.clear();
    void engine
      .closeDocument(doc)
      .toPromise()
      .catch(() => {});
  }
  // 即使用户在 PDFium 打开文件时退出，也要拿到句柄再释放。
  if (signal.aborted || !doc.pages.length) {
    close();
    signal.throwIfAborted();
    throw Error("PDF 中没有可预览的页面。");
  }
  signal.addEventListener("abort", close, { once: true });

  function discard(index: number) {
    const url = images.get(index);
    if (url) URL.revokeObjectURL(url);
    images.delete(index);
  }

  async function render(index: number, pageSignal: AbortSignal) {
    signal.throwIfAborted();
    pageSignal.throwIfAborted();
    const cached = images.get(index);
    if (cached) {
      images.delete(index);
      images.set(index, cached);
      return cached;
    }
    const page = doc.pages[index];
    if (!page) throw Error("页码超出范围。");
    const { width, height } = page.size;
    const task = engine.renderPage(doc, page, {
      dpr: 1,
      scaleFactor: Math.min(2.5, Math.sqrt(3_200_000 / (width * height))),
      imageType: "image/png",
      withAnnotations: true,
    });
    const cancel = () => task.abort({ code: PdfErrorCode.Cancelled, message: "关闭或切换预览页" });
    const pending = AbortSignal.any([signal, pageSignal]);
    pending.addEventListener("abort", cancel, { once: true });
    const image = await task
      .toPromise()
      .finally(() => pending.removeEventListener("abort", cancel));
    signal.throwIfAborted();
    pageSignal.throwIfAborted();
    // 只缓存当前页和最近翻过的一页，放大检查时直接使用原图。
    const oldest = images.keys().next().value;
    if (images.size >= 2 && oldest !== undefined) discard(oldest);
    const url = URL.createObjectURL(image);
    images.set(index, url);
    return url;
  }
  return { count: doc.pages.length, render, discard };
}
