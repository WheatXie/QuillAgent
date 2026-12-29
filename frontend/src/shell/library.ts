import { ApiFailure, failureOf, send, type FileNode } from "../api.ts";

export interface Candidate {
  candidate_id: string;
  title: string;
  authors: string[];
  source_url: string;
  doi: string | null;
  fetched_at: string;
  license_status: "reported" | "unknown";
  license_url: string | null;
}

export interface Batch {
  files: File[];
  dirId: string | null;
}

export interface ParseJob {
  id: string;
  file_id: string;
  stage: "parse" | "enrich";
  status: "queued" | "running" | "retrying" | "isolated" | "cancelled" | "succeeded";
  priority: number;
  attempts: number;
  progress: number;
  backoff_seconds: number;
  retry_at: string | null;
  reason: string;
}

export function libraryError(error: unknown) {
  if (error instanceof ApiFailure) {
    if (error.status === 422) return error.detail || "请检查输入后重试";
    if (error.code) return error.message;
  }
  return "未收到有效回复，请检查连接后重试";
}

// 预览与请求用同一段文字。更严格的凭据、网址检查由服务端统一执行。
export function keywords(text: string) {
  const query = text.trim().replace(/ +/g, " ");
  return /^[\p{L}\p{N}_ +,.-]{1,160}$/u.test(query) && /[\p{L}\p{N}]/u.test(query) ? query : "";
}

export async function searchPapers(projectId: string, text: string, signal: AbortSignal) {
  const query = keywords(text);
  if (!query) throw new Error("请检查关键词");
  const result = await send<{ candidates: Candidate[] }>(
    "POST",
    `/api/projects/${projectId}/arxiv/search`,
    { query, allow_external: true },
    signal,
  );
  return result.candidates.slice(0, 5);
}

export function importPaper(projectId: string, candidateId: string) {
  return send<FileNode>("POST", `/api/projects/${projectId}/arxiv/import`, {
    candidate_id: candidateId,
    confirm_import: true,
  });
}

export async function uploadBatch(projectId: string, batch: Batch, priority: number) {
  const form = new FormData();
  if (batch.dirId) form.append("dir_id", batch.dirId);
  form.append("priority", String(priority));
  for (const file of batch.files) form.append("files", file);
  const response = await fetch(`/api/projects/${projectId}/files/batch`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) throw await failureOf(response);
  const rows = (await response.json()) as (FileNode | { code: number; message: string })[];
  if (rows.length !== batch.files.length) throw new Error("上传回执不完整");
  return rows.flatMap((row, i) =>
    "code" in row ? [`${batch.files[i].name} · ${row.message}`] : [],
  );
}

export const waiting = (job: ParseJob) => job.status === "queued" || job.status === "retrying";
export const active = (job: ParseJob) => waiting(job) || job.status === "running";

// 增强时 progress 沿用快版的 100%，任务结束也可能只保留快版。
export function fastOnly(job: ParseJob, file?: FileNode) {
  return (
    job.stage === "enrich" &&
    job.status === "succeeded" &&
    file?.status === "ready" &&
    file.engine === "pymupdf"
  );
}

export function jobStatus(job: ParseJob, file?: FileNode) {
  switch (job.status) {
    case "queued":
      return "排队中";
    case "running":
      return job.stage === "enrich" ? "进行中" : `进行中 ${job.progress}%`;
    case "retrying": {
      // SQLite 的 retry_at 是不带时区的 UTC。
      const time = job.retry_at ? new Date(job.retry_at + "Z").toLocaleTimeString() : "";
      return `等待重试 · 退避 ${job.backoff_seconds} 秒${time ? " · " + time + " 起可重试" : ""}`;
    }
    case "isolated":
      return "失败，已隔离";
    case "cancelled":
      return "已取消";
    case "succeeded":
      if (fastOnly(job, file)) return "快版可读，未补全结构";
      return job.stage === "enrich" ? "本轮已结束" : "已完成";
  }
}
