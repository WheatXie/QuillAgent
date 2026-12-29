/** 把后端业务错误码翻成一句提示；没登记过的码退回后端给的说法 */

import { ApiFailure } from "@/api";
import type { ToastType } from "@/components/arc/toast-stack/toast-stack";

export interface Notice {
  type: ToastType;
  title: string;
  description?: string;
  /** 这条错误只有打开设置才能解决，调用方据此把设置弹窗拉起来 */
  openSettings?: boolean;
}

/** 键与 backend/src/quill_agent/errors.py 的 ErrorCode 数值一一对应，前三位是状态码 */
const TEXT: Record<number, Notice> = {
  40001: { type: "error", title: "设置不完整", openSettings: true },
  40002: { type: "warning", title: "请求被模型服务拒绝", openSettings: true },
  40003: { type: "warning", title: "请选择 PDF 或 Markdown（.md）文件" },
  40005: { type: "warning", title: "请上传非空的 UTF-8 Markdown 文本" },
  40006: { type: "warning", title: "改名时请保留文件扩展名" },
  41301: { type: "warning", title: "Markdown 文件过大，请拆分后导入" },
  40401: { type: "error", title: "项目不存在" },
  40402: { type: "error", title: "文件夹不存在" },
  40403: { type: "error", title: "文件不存在" },
  40404: { type: "error", title: "文件在磁盘上已缺失" },
  40405: { type: "error", title: "会话不存在" },
  40406: { type: "info", title: "没有可撤回的删除" },
  40901: { type: "warning", title: "项目已存在" },
  40902: { type: "warning", title: "文件夹已存在" },
  40903: { type: "warning", title: "文件夹里还有内容" },
  40904: { type: "warning", title: "文件名重复" },
  40905: { type: "info", title: "这份文件正在解析" },
  40906: { type: "info", title: "解析还没完成" },
  40907: { type: "info", title: "上一轮还在生成" },
  40970: {
    type: "warning",
    title: "修订项选择无效",
    description: "同一关联组需一起勾选，请调整后重新提交",
  },
  41201: { type: "warning", title: "还没配置模型", openSettings: true },
  50001: { type: "error", title: "模型设置读不出来" },
  50201: { type: "error", title: "模型服务拒绝了这次请求" },
  50202: { type: "error", title: "连不上模型服务" },
  50401: { type: "error", title: "模型服务超时" },
};

/** 取一条提示；不发 toast 的情况（比如正文里已经显示的流式错误）返回 null */
export function noticeOf(error: unknown, fallbackTitle: string): Notice | null {
  const failure = error instanceof ApiFailure ? error : null;
  const known = failure && failure.code !== null ? TEXT[failure.code] : undefined;
  if (known) {
    // 后端的 detail 只在这条码需要说清是哪个对象时才有值
    return failure?.detail ? { ...known, description: failure.detail } : known;
  }
  return {
    type: "error",
    title: fallbackTitle,
    description: failure?.message ?? (error instanceof Error ? error.message : undefined),
  };
}
