/** 解析状态标记：行尾一处小标记，已解析是常态不占位置 */
import type { ParseStatus } from "@/api";
import { STATUS } from "./status";

/** 排队、解析、失败、待重解析才画出来，解析中额外带上进度 */
export function StatusMark({ status, progress }: { status: ParseStatus; progress: number }) {
  if (status === "ready") return null;
  if (status === "parsing") {
    return (
      <span className="statusProgress" title={`解析中 ${progress}%`}>
        <span className="statusDot" data-tone="info" aria-hidden="true" />
        {progress}%
      </span>
    );
  }
  const label = STATUS[status].label;
  return (
    <span
      className="statusDot"
      data-tone={STATUS[status].tone}
      role="img"
      aria-label={label}
      title={label}
    />
  );
}
