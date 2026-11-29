/** 把后端业务错误码翻成一句提示；没登记过的码退回后端原文 */

import { ApiFailure } from "@/api";
import type { ToastType } from "@/components/arc/toast-stack/toast-stack";

export interface Notice {
  type: ToastType;
  title: string;
  description?: string;
  /** 这条错误只有打开设置才能解决，调用方据此把设置弹窗拉起来 */
  openSettings?: boolean;
}

/** code 与 backend/src/folio_api/errors.py 的 ErrorCode 一一对应 */
const TEXT: Record<string, Notice> = {
  project_missing: { type: "error", title: "项目不存在" },
  project_exists: { type: "warning", title: "项目已存在" },
  dir_missing: { type: "error", title: "文件夹不存在" },
  dir_exists: { type: "warning", title: "文件夹已存在" },
  dir_not_empty: { type: "warning", title: "文件夹非空" },
  file_missing: { type: "error", title: "文件不存在" },
  file_missing_on_disk: { type: "error", title: "文件缺失" },
  file_name_taken: { type: "warning", title: "文件名重复" },
  file_not_pdf: { type: "warning", title: "仅支持 PDF" },
  parse_busy: { type: "info", title: "正在解析" },
  parse_incomplete: { type: "info", title: "未解析完成" },
  nothing_to_restore: { type: "info", title: "无可撤回项" },
  session_missing: { type: "error", title: "会话不存在" },
  session_busy: { type: "info", title: "上一轮未完成" },
  model_not_configured: { type: "warning", title: "未配置模型", openSettings: true },
  settings_invalid: { type: "error", title: "设置不完整", openSettings: true },
  settings_unreadable: { type: "error", title: "设置读取失败" },
  provider_bad_request: { type: "warning", title: "请求被拒绝", openSettings: true },
  provider_rejected: { type: "error", title: "凭据无效" },
  provider_unreachable: { type: "error", title: "连接失败" },
  provider_timeout: { type: "error", title: "请求超时" },
};

/** 取一条提示；不发 toast 的情况（比如正文里已经显示的流式错误）返回 null */
export function noticeOf(error: unknown, fallbackTitle: string): Notice | null {
  if (error instanceof ApiFailure && error.code && TEXT[error.code]) {
    return TEXT[error.code];
  }
  return {
    type: "error",
    title: fallbackTitle,
    description: error instanceof Error ? error.message : undefined,
  };
}
