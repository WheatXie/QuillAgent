/** 解析状态标记：行尾一处小标记，已解析是常态不占位置 */
import type { ParseStatus } from "@/api";
import { STATUS } from "./status";

/** 排队、解析、补结构、失败、待重解析才画出来，进行中的两种额外带一句进度或说明 */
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
  // 补公式表格没有百分比可看（进度恒为 100），只在原地说明还在跑，别让它掉进下面那条失败分支
  if (status === "enriching") {
    return (
      <span
        className="statusProgress"
        title={STATUS.enriching.label}
        role="img"
        aria-label={STATUS.enriching.label}
      >
        <span className="statusDot" data-tone="info" aria-hidden="true" />
        补结构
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
