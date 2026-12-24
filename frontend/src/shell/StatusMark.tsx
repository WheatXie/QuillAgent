/** 解析状态标记：已解析是常态不占位置；进行中、失败与待重解析用专属笔画与清晰文字并存 */
import type { ParseStatus } from "@/api";
import { STATUS } from "./status";

const RING_R = 4.6;
const RING_C = 2 * Math.PI * RING_R;

/** 排队、解析、补结构、失败、待重解析才画出来，确保不单靠颜色区分 */
export function StatusMark({ status, progress }: { status: ParseStatus; progress: number }) {
  if (status === "ready") return null;

  if (status === "parsing") {
    const clamped = Math.max(0, Math.min(100, Math.round(progress)));
    const offset = RING_C * (1 - clamped / 100);
    return (
      <span
        className="statusChip"
        data-tone="info"
        title={`解析中 ${clamped}%`}
        aria-label={`解析中 ${clamped}%`}
      >
        <svg className="statusRing" viewBox="0 0 12 12" aria-hidden="true">
          <circle
            cx="6"
            cy="6"
            r={RING_R}
            fill="none"
            stroke="currentColor"
            strokeOpacity="0.22"
            strokeWidth="1.5"
          />
          <circle
            cx="6"
            cy="6"
            r={RING_R}
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeDasharray={RING_C}
            strokeDashoffset={offset}
            transform="rotate(-90 6 6)"
          />
        </svg>
        <span className="statusText">{clamped}%</span>
      </span>
    );
  }

  if (status === "enriching") {
    return (
      <span
        className="statusChip"
        data-tone="info"
        title={STATUS.enriching.label}
        aria-label={STATUS.enriching.label}
      >
        <svg className="statusRing statusPulse" viewBox="0 0 12 12" aria-hidden="true">
          <circle
            cx="6"
            cy="6"
            r={RING_R}
            fill="none"
            stroke="currentColor"
            strokeOpacity="0.22"
            strokeWidth="1.5"
          />
          <path
            d="M 6 1.4 A 4.6 4.6 0 0 1 10.6 6"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
        </svg>
        <span className="statusText">补结构</span>
      </span>
    );
  }

  if (status === "failed") {
    return (
      <span
        className="statusChip"
        data-tone="danger"
        title={STATUS.failed.label}
        aria-label={STATUS.failed.label}
      >
        <svg className="statusGlyph" viewBox="0 0 12 12" aria-hidden="true">
          <circle cx="6" cy="6" r="4.8" fill="none" stroke="currentColor" strokeWidth="1.4" />
          <line
            x1="6"
            y1="3.6"
            x2="6"
            y2="6.6"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinecap="round"
          />
          <circle cx="6" cy="8.6" r="0.8" fill="currentColor" />
        </svg>
        <span className="statusText">失败</span>
      </span>
    );
  }

  if (status === "stale") {
    return (
      <span
        className="statusChip"
        data-tone="warning"
        title={STATUS.stale.label}
        aria-label={STATUS.stale.label}
      >
        <svg className="statusGlyph" viewBox="0 0 12 12" aria-hidden="true">
          <path
            d="M 6 1.9 L 10.4 9.5 H 1.6 Z"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.35"
            strokeLinejoin="round"
          />
          <line
            x1="6"
            y1="4.7"
            x2="6"
            y2="6.9"
            stroke="currentColor"
            strokeWidth="1.3"
            strokeLinecap="round"
          />
          <circle cx="6" cy="8.2" r="0.65" fill="currentColor" />
        </svg>
        <span className="statusText">待重解</span>
      </span>
    );
  }

  return (
    <span
      className="statusChip"
      data-tone="neutral"
      title={STATUS.pending.label}
      aria-label={STATUS.pending.label}
    >
      <span className="statusDot" data-tone="neutral" aria-hidden="true" />
      <span className="statusText">排队</span>
    </span>
  );
}
