"use client";

import { createContext, useContext, useEffect, useId, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { AnimatePresence, animate, motion, useReducedMotion } from "motion/react";
import { Ban, ChevronDown, CircleAlert, RotateCcw, ShieldQuestionMark } from "lucide-react";
import { Button } from "../button/button";
import { CopyButton } from "../copy-button/copy-button";
import { TextShimmer } from "../text-shimmer/text-shimmer";
import { motionTokens } from "../lib/motion-tokens";
import styles from "./tool-call.module.css";

const easeStandard = [...motionTokens.ease.standard] as [number, number, number, number];
const instantTransition = { duration: 0 } as const;

export type ToolCallStatus = "running" | "success" | "error" | "approval" | "denied";
export type ToolCallValue = string | number | boolean | null | ToolCallValue[];
export type ToolCallTool =
  "github" | "linear" | "postgres" | "slack" | "gmail" | "web" | { name: string; mark: ReactNode };

export interface ToolCallListItem {
  lead?: string;
  title: string;
  tag?: string;
}

export type ToolCallOutput =
  | { type: "list"; items: ToolCallListItem[] }
  | { type: "table"; columns: string[]; rows: (string | number | null)[][] }
  | { type: "json"; value: unknown }
  | { type: "text"; text: string };

export interface ToolCallData {
  id: string;
  tool: ToolCallTool;
  title: string;
  titles?: Partial<Record<ToolCallStatus, string>>;
  status: ToolCallStatus;
  input?: Record<string, ToolCallValue>;
  output?: ToolCallOutput;
  summary?: string;
  message?: string;
  durationMs?: number;
}

export interface ToolCallProps {
  id?: string;
  tool?: ToolCallTool;
  title?: string;
  titles?: Partial<Record<ToolCallStatus, string>>;
  status?: ToolCallStatus;
  input?: Record<string, ToolCallValue>;
  output?: ToolCallOutput;
  summary?: string;
  message?: string;
  durationMs?: number;
  defaultOpen?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  onApprove?: () => void;
  onDeny?: () => void;
  onRetry?: () => void;
  showInlineApprovalActions?: boolean;
  renderOutput?: (call: ToolCallData) => ReactNode | undefined;
  className?: string;
}

export interface ToolCallGroupProps {
  calls?: ToolCallData[];
  active?: boolean;
  defaultOpen?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  autoCollapse?: boolean;
  onApprove?: (call: ToolCallData) => void;
  onDeny?: (call: ToolCallData) => void;
  onRetry?: (call: ToolCallData) => void;
  showInlineApprovalActions?: boolean;
  renderOutput?: (call: ToolCallData) => ReactNode | undefined;
  className?: string;
}

const statusWord: Record<ToolCallStatus, string> = {
  running: "正在执行",
  success: "已完成",
  error: "执行失败",
  approval: "等待确认",
  denied: "已拒绝",
};

const toolName: Record<string, string> = {
  github: "GitHub",
  linear: "Linear",
  postgres: "PostgreSQL",
  slack: "Slack",
  gmail: "Gmail",
  web: "网页检索",
};

const ariaMark = { "aria-hidden": true, focusable: false } as const;

function GithubMark() {
  return (
    <svg viewBox="0 0 24 24" width="100%" height="100%" fill="currentColor" {...ariaMark}>
      <path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12" />
    </svg>
  );
}

function LinearMark() {
  return (
    <svg viewBox="0 0 24 24" width="100%" height="100%" fill="#5E6AD2" {...ariaMark}>
      <path d="M2.886 4.18A11.982 11.982 0 0 1 11.99 0C18.624 0 24 5.376 24 12.009c0 3.64-1.62 6.903-4.18 9.105L2.887 4.18ZM1.817 5.626l16.556 16.556c-.524.33-1.075.62-1.65.866L.951 7.277c.247-.575.537-1.126.866-1.65ZM.322 9.163l14.515 14.515c-.71.172-1.443.282-2.195.322L0 11.358a12 12 0 0 1 .322-2.195Zm-.17 4.862 9.823 9.824a12.02 12.02 0 0 1-9.824-9.824Z" />
    </svg>
  );
}

function PostgresMark() {
  return (
    <svg viewBox="0 0 24 24" width="100%" height="100%" fill="#4169E1" {...ariaMark}>
      <path d="M23.5594 14.7228a.5269.5269 0 0 0-.0563-.1191c-.139-.2632-.4768-.3418-1.0074-.2321-1.6533.3411-2.2935.1312-2.5256-.0191 1.342-2.0482 2.445-4.522 3.0411-6.8297.2714-1.0507.7982-3.5237.1222-4.7316a1.5641 1.5641 0 0 0-.1509-.235C21.6931.9086 19.8007.0248 17.5099.0005c-1.4947-.0158-2.7705.3461-3.1161.4794a9.449 9.449 0 0 0-.5159-.0816 8.044 8.044 0 0 0-1.3114-.1278c-1.1822-.0184-2.2038.2642-3.0498.8406-.8573-.3211-4.7888-1.645-7.2219.0788C.9359 2.1526.3086 3.8733.4302 6.3043c.0409.818.5069 3.334 1.2423 5.7436.4598 1.5065.9387 2.7019 1.4334 3.582.553.9942 1.1259 1.5933 1.7143 1.7895.4474.1491 1.1327.1441 1.8581-.7279.8012-.9635 1.5903-1.8258 1.9446-2.2069.4351.2355.9064.3625 1.39.3772a.0569.0569 0 0 0 .0004.0041 11.0312 11.0312 0 0 0-.2472.3054c-.3389.4302-.4094.5197-1.5002.7443-.3102.064-1.1344.2339-1.1464.8115-.0025.1224.0329.2309.0919.3268.2269.4231.9216.6097 1.015.6331 1.3345.3335 2.5044.092 3.3714-.6787-.017 2.231.0775 4.4174.3454 5.0874.2212.5529.7618 1.9045 2.4692 1.9043.2505 0 .5263-.0291.8296-.0941 1.7819-.3821 2.5557-1.1696 2.855-2.9059.1503-.8707.4016-2.8753.5388-4.1012.0169-.0703.0357-.1207.057-.1362.0007-.0005.0697-.0471.4272.0307a.3673.3673 0 0 0 .0443.0068l.2539.0223.0149.001c.8468.0384 1.9114-.1426 2.5312-.4308.6438-.2988 1.8057-1.0323 1.5951-1.6698z" />
    </svg>
  );
}

function SlackMark() {
  return (
    <svg viewBox="0 0 24 24" width="100%" height="100%" {...ariaMark}>
      <path
        fill="#E01E5A"
        d="M5.042 15.165a2.528 2.528 0 0 1-2.52 2.523A2.528 2.528 0 0 1 0 15.165a2.527 2.527 0 0 1 2.522-2.52h2.52v2.52zM6.313 15.165a2.527 2.527 0 0 1 2.521-2.52 2.527 2.527 0 0 1 2.521 2.52v6.313A2.528 2.528 0 0 1 8.834 24a2.528 2.528 0 0 1-2.521-2.522v-6.313z"
      />
      <path
        fill="#36C5F0"
        d="M8.834 5.042a2.528 2.528 0 0 1-2.521-2.52A2.528 2.528 0 0 1 8.834 0a2.528 2.528 0 0 1 2.521 2.522v2.52H8.834zM8.834 6.313a2.528 2.528 0 0 1 2.521 2.521 2.528 2.528 0 0 1-2.521 2.521H2.522A2.528 2.528 0 0 1 0 8.834a2.528 2.528 0 0 1 2.522-2.521h6.312z"
      />
      <path
        fill="#2EB67D"
        d="M18.956 8.834a2.528 2.528 0 0 1 2.522-2.521A2.528 2.528 0 0 1 24 8.834a2.528 2.528 0 0 1-2.522 2.521h-2.522V8.834zM17.688 8.834a2.528 2.528 0 0 1-2.523 2.521 2.527 2.527 0 0 1-2.52-2.521V2.522A2.527 2.527 0 0 1 15.165 0a2.528 2.528 0 0 1 2.523 2.522v6.312z"
      />
      <path
        fill="#ECB22E"
        d="M15.165 18.956a2.528 2.528 0 0 1 2.523 2.522A2.528 2.528 0 0 1 15.165 24a2.527 2.527 0 0 1-2.52-2.522v-2.522h2.52zM15.165 17.688a2.527 2.527 0 0 1-2.52-2.523 2.526 2.526 0 0 1 2.52-2.52h6.313A2.527 2.527 0 0 1 24 15.165a2.528 2.528 0 0 1-2.522 2.523h-6.313z"
      />
    </svg>
  );
}

function GmailMark() {
  return (
    <svg viewBox="52 42 88 66" width="100%" height="100%" {...ariaMark}>
      <path fill="#4285F4" d="M58 108h14V74L52 59v43c0 3.32 2.69 6 6 6" />
      <path fill="#34A853" d="M120 108h14c3.32 0 6-2.69 6-6V59l-20 15" />
      <path fill="#FBBC04" d="M120 48v26l20-15v-8c0-7.42-8.47-11.65-14.4-7.2" />
      <path fill="#EA4335" d="M72 74V48l24 18 24-18v26L96 92" />
      <path fill="#C5221F" d="M52 51v8l20 15V48l-5.6-4.2c-5.94-4.45-14.4-.22-14.4 7.2" />
    </svg>
  );
}

function WebMark() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="100%"
      height="100%"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      {...ariaMark}
    >
      <circle cx="12" cy="12" r="10" />
      <path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20" />
      <path d="M2 12h20" />
    </svg>
  );
}

const markRegistry: Record<string, ReactNode> = {
  github: <GithubMark />,
  linear: <LinearMark />,
  postgres: <PostgresMark />,
  slack: <SlackMark />,
  gmail: <GmailMark />,
  web: <WebMark />,
};

function ToolMark({
  tool,
  size = 16,
  className,
}: {
  tool: ToolCallTool;
  size?: number;
  className?: string;
}) {
  if (typeof tool !== "string") {
    return (
      <span className={className} style={{ width: size, height: size }} aria-hidden="true">
        <span style={{ display: "contents" }}>{tool.mark}</span>
      </span>
    );
  }
  const mark = markRegistry[tool];
  return (
    <span className={className} style={{ width: size, height: size }} aria-hidden="true">
      {mark ?? null}
    </span>
  );
}

function toolLabel(tool: ToolCallTool): string {
  return typeof tool === "string" ? (toolName[tool] ?? tool) : tool.name;
}

function toolKey(tool: ToolCallTool): string {
  return typeof tool === "string" ? tool : tool.name;
}

function cellText(value: ToolCallValue): string {
  return value === null ? "null" : String(value);
}

/** 1180 -> "1.2s", 5000 -> "5.0s", 420 -> "420ms". */
function formatDuration(ms?: number): string | undefined {
  if (ms === undefined || !Number.isFinite(ms)) return undefined;
  if (ms < 1000) return `${Math.max(1, Math.round(ms))}ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)}s`;
}

function derivedSummary(output?: ToolCallOutput): string | undefined {
  if (!output) return undefined;
  if (output.type === "list") return `${output.items.length} 条结果`;
  if (output.type === "table") return `${output.rows.length} 行`;
  if (output.type === "json") {
    const value = output.value;
    if (Array.isArray(value)) return `${value.length} 项`;
    if (value && typeof value === "object") {
      return `${Object.keys(value).length} 个字段`;
    }
  }
  return undefined;
}

function Spinner({ reduced }: { reduced: boolean }) {
  return (
    <svg
      className={reduced ? undefined : styles.spinner}
      width="100%"
      height="100%"
      viewBox="0 0 16 16"
      fill="none"
      aria-hidden="true"
    >
      <circle cx="8" cy="8" r="5.5" stroke="currentColor" strokeOpacity=".22" strokeWidth="1.6" />
      <path
        d="M8 2.5a5.5 5.5 0 0 1 5.5 5.5"
        stroke="currentColor"
        strokeWidth="1.75"
        strokeLinecap="round"
      />
      {reduced ? <circle cx="8" cy="8" r="1.5" fill="currentColor" /> : null}
    </svg>
  );
}

function DrawnCheck({ reduced }: { reduced: boolean }) {
  return (
    <svg
      width="100%"
      height="100%"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <motion.path
        d="M3.25 8.5 6.5 11.75 12.75 4.75"
        initial={reduced ? false : { pathLength: 0 }}
        animate={{ pathLength: 1 }}
        transition={{ duration: 0.32, ease: easeStandard, delay: 0.04 }}
      />
    </svg>
  );
}

function StatusIcon({ status, reduced }: { status: ToolCallStatus; reduced: boolean }) {
  return (
    <span className={styles.status} aria-hidden="true">
      <AnimatePresence initial={false} mode="popLayout">
        <motion.span
          key={status}
          className={styles.statusIcon}
          data-status={status}
          initial={reduced ? { opacity: 0 } : { opacity: 0, scale: 0.6 }}
          animate={{ opacity: 1, scale: 1 }}
          exit={reduced ? { opacity: 0 } : { opacity: 0, scale: 0.6 }}
          transition={
            reduced
              ? instantTransition
              : {
                  ...motionTokens.spring.snappy,
                  opacity: { duration: motionTokens.duration.instant },
                }
          }
        >
          {status === "running" ? (
            <Spinner reduced={reduced} />
          ) : status === "success" ? (
            <DrawnCheck reduced={reduced} />
          ) : status === "error" ? (
            <CircleAlert size={16} strokeWidth={1.75} aria-hidden="true" />
          ) : status === "approval" ? (
            <ShieldQuestionMark size={16} strokeWidth={1.75} aria-hidden="true" />
          ) : (
            <Ban size={16} strokeWidth={1.75} aria-hidden="true" />
          )}
        </motion.span>
      </AnimatePresence>
    </span>
  );
}

const jsonToken =
  /("(?:[^"\\]|\\.)*")(\s*:)?|(-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|\b(true|false|null)\b/g;

function JsonLine({ line }: { line: string }) {
  const parts: ReactNode[] = [];
  let cursor = 0;
  let key = 0;
  for (const match of line.matchAll(jsonToken)) {
    const index = match.index ?? 0;
    if (index > cursor) parts.push(line.slice(cursor, index));
    if (match[1]) {
      parts.push(
        <span key={key++} className={match[2] ? styles.jsonKey : styles.jsonString}>
          {match[1]}
          {match[2] ?? ""}
        </span>,
      );
    } else if (match[3]) {
      parts.push(
        <span key={key++} className={styles.jsonNumber}>
          {match[3]}
        </span>,
      );
    } else {
      parts.push(
        <span key={key++} className={styles.literal}>
          {match[0]}
        </span>,
      );
    }
    cursor = index + match[0].length;
  }
  if (cursor < line.length) parts.push(line.slice(cursor));
  return <>{parts}</>;
}

function Fold({
  total,
  visible,
  row,
  head = 0,
  unit,
  children,
}: {
  total: number;
  visible: number;
  row: number;
  head?: number;
  unit: string;
  children: (hidden: (index: number) => boolean) => ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  const reduced = useReducedMotion() ?? false;
  const id = useId();
  const folding = total > visible + 1;
  const hidden = (index: number) => folding && !expanded && index >= visible;

  if (!folding) return <div className={styles.foldBody}>{children(hidden)}</div>;

  return (
    <>
      <motion.div
        id={id}
        className={styles.foldBody}
        initial={false}
        animate={{ height: expanded ? "auto" : visible * row + head }}
        transition={reduced ? instantTransition : motionTokens.spring.smooth}
        style={{ overflow: "hidden" }}
      >
        {children(hidden)}
      </motion.div>
      <button
        type="button"
        className={styles.more}
        aria-expanded={expanded}
        aria-controls={id}
        onClick={() => setExpanded((value) => !value)}
      >
        <ChevronDown
          size={14}
          strokeWidth={1.75}
          className={styles.moreIcon}
          data-open={expanded || undefined}
          aria-hidden="true"
        />
        <span>{expanded ? "收起" : `展开其余 ${total - visible} ${unit}`}</span>
      </button>
    </>
  );
}

function OutputBody({ output }: { output: ToolCallOutput }) {
  if (output.type === "text") {
    const lines = output.text.split("\n");
    if (lines.length <= 9) return <p className={styles.text}>{output.text}</p>;
    return (
      <Fold total={lines.length} visible={8} row={18} unit="行">
        {(hidden) => (
          <pre className={styles.textLines} style={{ "--row": "18px" } as CSSProperties}>
            {lines.map((line, index) => (
              <span
                key={index}
                className={styles.textLine}
                aria-hidden={hidden(index) || undefined}
              >
                {line || " "}
              </span>
            ))}
          </pre>
        )}
      </Fold>
    );
  }

  if (output.type === "json") {
    const formatted = JSON.stringify(output.value, null, 2) ?? "";
    const lines = formatted.split("\n");
    return (
      <Fold total={lines.length} visible={8} row={20} unit="行">
        {(hidden) => (
          <pre className={styles.json} style={{ "--row": "20px" } as CSSProperties}>
            {lines.map((line, index) => (
              <span
                key={index}
                className={styles.jsonLine}
                aria-hidden={hidden(index) || undefined}
              >
                <JsonLine line={line} />
              </span>
            ))}
          </pre>
        )}
      </Fold>
    );
  }

  if (output.type === "list") {
    return (
      <Fold total={output.items.length} visible={5} row={32} unit="条结果">
        {(hidden) => (
          <ul className={styles.list} style={{ "--row": "32px" } as CSSProperties}>
            {output.items.map((item, index) => (
              <li key={index} className={styles.listRow} aria-hidden={hidden(index) || undefined}>
                {item.lead ? <span className={styles.listLead}>{item.lead}</span> : <span />}
                <span className={styles.listTitle}>{item.title}</span>
                {item.tag ? <span className={styles.listTag}>{item.tag}</span> : <span />}
              </li>
            ))}
          </ul>
        )}
      </Fold>
    );
  }

  return (
    <Fold total={output.rows.length} visible={5} row={30} head={30} unit="行">
      {(hidden) => (
        <div className={styles.tableScroll}>
          <table className={styles.table} style={{ "--row": "30px" } as CSSProperties}>
            <thead>
              <tr>
                {output.columns.map((column) => (
                  <th key={column} scope="col">
                    {column}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {output.rows.map((row, index) => (
                <tr key={index} aria-hidden={hidden(index) || undefined}>
                  {row.map((cell, column) => (
                    <td key={column} className={cell === null ? styles.literal : undefined}>
                      {cellText(cell)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Fold>
  );
}

function InputList({ input }: { input: Record<string, ToolCallValue> }) {
  return (
    <dl className={styles.kv}>
      {Object.entries(input).map(([key, value]) => (
        <div key={key} className={styles.kvRow}>
          <dt className={styles.kvKey}>{key}</dt>
          <dd className={styles.kvValue}>
            {Array.isArray(value) ? (
              value.every((item) => typeof item !== "object") ? (
                value.map((item) => String(item)).join(", ")
              ) : (
                JSON.stringify(value)
              )
            ) : (
              <span className={value === null ? styles.literal : undefined}>{cellText(value)}</span>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Section({ label, copy, children }: { label: string; copy?: string; children: ReactNode }) {
  return (
    <div className={styles.section} role="group" aria-label={label}>
      <div className={styles.sectionHead}>
        <span className={styles.sectionLabel} aria-hidden="true">
          {label}
        </span>
        {copy ? (
          <CopyButton
            value={copy}
            label={`复制${label}`}
            iconOnly
            variant="plain"
            className={styles.copy}
          />
        ) : null}
      </div>
      <div className={styles.well}>{children}</div>
    </div>
  );
}

const GroupTouch = createContext<{ touch: () => void } | null>(null);

function useHeadSpring(reduced: boolean) {
  const outerRef = useRef<HTMLDivElement | null>(null);
  const innerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const outer = outerRef.current;
    const inner = innerRef.current;
    if (!outer || !inner || typeof ResizeObserver === "undefined") return;
    let height = inner.offsetHeight;
    let width = inner.offsetWidth;
    let running: ReturnType<typeof animate> | undefined;
    const clear = () => {
      outer.style.height = "";
      outer.style.overflow = "";
      running = undefined;
    };
    const observer = new ResizeObserver(() => {
      const nextHeight = inner.offsetHeight;
      const nextWidth = inner.offsetWidth;
      const widthChanged = nextWidth !== width;
      width = nextWidth;
      if (nextHeight === height) return;
      const from = running ? outer.getBoundingClientRect().height : height;
      height = nextHeight;
      if (reduced || widthChanged) {
        clear();
        return;
      }
      outer.style.overflow = "hidden";
      running = animate(
        outer,
        { height: [from, nextHeight] },
        { ...motionTokens.spring.smooth, onComplete: clear },
      );
    });
    observer.observe(inner);
    return () => {
      observer.disconnect();
      running?.stop();
    };
  }, [reduced]);

  return { outerRef, innerRef };
}

function ToolCallRow({
  call,
  flush = false,
  open,
  defaultOpen = false,
  onOpenChange,
  onApprove,
  onDeny,
  onRetry,
  showInlineApprovalActions = true,
  renderOutput,
  className,
}: {
  call: ToolCallData;
  flush?: boolean;
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  onApprove?: () => void;
  onDeny?: () => void;
  onRetry?: () => void;
  showInlineApprovalActions?: boolean;
  renderOutput?: (call: ToolCallData) => ReactNode | undefined;
  className?: string;
}) {
  const reduced = useReducedMotion() ?? false;
  const group = useContext(GroupTouch);
  const uid = useId();
  const [localOpen, setLocalOpen] = useState(defaultOpen);
  const expanded = open ?? localOpen;
  const { outerRef, innerRef } = useHeadSpring(reduced);

  const [flash, setFlash] = useState<{ base: ToolCallStatus; status: ToolCallStatus } | null>(null);
  const status = flash && flash.base === call.status ? flash.status : call.status;
  const live: ToolCallData = { ...call, status };
  const title = live.titles?.[status] ?? live.title;
  const summary = live.summary ?? derivedSummary(live.output);

  const [announcedStatus, setAnnouncedStatus] = useState<ToolCallStatus>(status);
  const [announcement, setAnnouncement] = useState("");
  const [flashNote, setFlashNote] = useState("");
  const flashTimer = useRef<number | undefined>(undefined);

  if (announcedStatus !== status) {
    setAnnouncedStatus(status);
    const name = toolLabel(live.tool);
    setAnnouncement(
      status === "running"
        ? `${name}：${title}`
        : status === "success"
          ? `${name}：${[title, summary].filter(Boolean).join("，")}`
          : status === "error"
            ? `${name}：${title}。${live.message ?? ""}`.trim()
            : status === "approval"
              ? `${name}：${title} 等待确认`
              : `${name}：${title}，已拒绝`,
    );
  }

  const flashStatus = (next: ToolCallStatus, then: ToolCallStatus | undefined, note: string) => {
    const base = call.status;
    setFlash({ base, status: next });
    setFlashNote(note);
    window.clearTimeout(flashTimer.current);
    if (then) flashTimer.current = window.setTimeout(() => setFlash({ base, status: then }), 900);
  };

  useEffect(() => () => window.clearTimeout(flashTimer.current), []);

  const duration = formatDuration(live.durationMs);
  const note =
    (status === "error" || status === "approval") && live.message ? live.message : undefined;
  const label = toolLabel(live.tool);
  const ids = {
    name: `${uid}-name`,
    title: `${uid}-title`,
    state: `${uid}-state`,
    body: `${uid}-body`,
  };
  const spokenState =
    status === "success"
      ? [statusWord.success, summary, duration].filter(Boolean).join("，")
      : status === "error"
        ? [statusWord.error, live.message].filter(Boolean).join("：")
        : statusWord[status];

  const aside =
    status === "approval"
      ? showInlineApprovalActions
        ? "approval"
        : "approval-label"
      : status === "error" && onRetry
        ? "error"
        : status === "denied"
          ? "denied"
          : (status === "success" || status === "error") && (summary || duration)
            ? "meta"
            : null;

  const asideContent =
    aside === "approval" ? (
      <span className={styles.actions}>
        <Button
          variant="secondary"
          size="sm"
          className={styles.action}
          onClick={() => (onDeny ? onDeny() : flashStatus("denied", undefined, "已拒绝，未执行。"))}
          aria-label={`拒绝：${title}`}
        >
          拒绝
        </Button>
        <Button
          variant="primary"
          size="sm"
          className={`${styles.action} ${styles.allow}`}
          onClick={() => (onApprove ? onApprove() : flashStatus("running", "success", "已批准。"))}
          aria-label={`批准：${title}`}
        >
          批准
        </Button>
      </span>
    ) : aside === "approval-label" ? (
      <span className={styles.meta} aria-hidden="true">
        等待确认
      </span>
    ) : aside === "error" ? (
      <span className={styles.actions}>
        <Button
          variant="secondary"
          size="sm"
          className={styles.action}
          onClick={() => onRetry?.()}
          aria-label={`重试：${title}`}
        >
          <RotateCcw size={14} strokeWidth={1.75} aria-hidden="true" />
          重试
        </Button>
      </span>
    ) : aside === "meta" ? (
      <span className={styles.meta} aria-hidden="true">
        {summary ? (
          <span className={styles.metaSummary}>
            {summary}
            {duration ? <span className={styles.metaDot}>·</span> : null}
          </span>
        ) : null}
        {duration ? <span className={styles.metaDuration}>{duration}</span> : null}
      </span>
    ) : aside === "denied" ? (
      <span className={styles.meta} aria-hidden="true">
        已拒绝
      </span>
    ) : null;

  const renderedOutput = status === "success" ? renderOutput?.(live) : undefined;
  const body =
    status === "running"
      ? {
          label: "返回结果",
          body: <TextShimmer className={styles.pending}>正在等待结果</TextShimmer>,
        }
      : status === "approval"
        ? { label: "返回结果", body: <p className={styles.pending}>确认后开始执行。</p> }
        : status === "denied"
          ? { label: "返回结果", body: <p className={styles.pending}>已拒绝，未执行。</p> }
          : status === "error"
            ? {
                label: "错误信息",
                body: (
                  <p className={styles.errorText}>{live.message ?? "执行失败，未返回具体原因。"}</p>
                ),
                copy: live.message,
              }
            : renderedOutput !== undefined
              ? { label: "返回结果", body: renderedOutput, copy: undefined as string | undefined }
              : live.output
                ? {
                    label: "返回结果",
                    body: <OutputBody output={live.output} />,
                    copy: outputCopyText(live.output),
                  }
                : {
                    label: "返回结果",
                    body: <p className={styles.pending}>无返回内容。</p>,
                    copy: undefined as string | undefined,
                  };

  return (
    <div
      className={[styles.call, flush ? styles.flush : styles.standalone, className]
        .filter(Boolean)
        .join(" ")}
      data-status={status}
      data-open={expanded || undefined}
    >
      <div
        ref={(node) => {
          outerRef.current = node;
        }}
        className={styles.headClip}
      >
        <div
          ref={(node) => {
            innerRef.current = node;
          }}
          className={styles.head}
        >
          <button
            type="button"
            className={styles.toggle}
            aria-expanded={expanded}
            aria-controls={ids.body}
            aria-labelledby={`${ids.name} ${ids.title} ${ids.state}`}
            onClick={() => {
              group?.touch();
              const next = !expanded;
              if (open === undefined) setLocalOpen(next);
              onOpenChange?.(next);
            }}
          />
          <ToolMark tool={live.tool} className={styles.mark} />
          <span className={styles.title} aria-hidden="true">
            <span id={ids.name} className={styles.srOnly}>
              {label}：
            </span>
            <span id={ids.title} className={styles.titleInner}>
              <TextShimmer active={status === "running"} className={styles.titleText}>
                {title}
              </TextShimmer>
            </span>
          </span>
          {note ? (
            <span className={styles.note} aria-hidden="true">
              {note}
            </span>
          ) : null}
          <span className={styles.aside}>
            <AnimatePresence initial={false} mode="popLayout">
              {aside ? (
                <motion.span
                  key={aside}
                  className={styles.asideInner}
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  exit={{ opacity: 0 }}
                  transition={{
                    duration: reduced ? 0 : motionTokens.duration.fast,
                    ease: easeStandard,
                  }}
                >
                  {asideContent}
                </motion.span>
              ) : null}
            </AnimatePresence>
          </span>
          <StatusIcon status={status} reduced={reduced} />
          <span id={ids.state} className={styles.srOnly}>
            {spokenState}
          </span>
          <ChevronDown size={16} strokeWidth={1.75} className={styles.chevron} aria-hidden="true" />
        </div>
      </div>
      <AnimatePresence initial={false}>
        {expanded ? (
          <motion.div
            key="body"
            id={ids.body}
            className={styles.bodyClip}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={
              reduced
                ? instantTransition
                : {
                    ...motionTokens.spring.smooth,
                    opacity: { duration: motionTokens.duration.fast },
                  }
            }
          >
            <div className={styles.body}>
              {live.input && Object.keys(live.input).length ? (
                <Section label="输入参数" copy={JSON.stringify(live.input, null, 2)}>
                  <InputList input={live.input} />
                </Section>
              ) : null}
              <Section label={body.label} copy={body.copy}>
                {body.body}
              </Section>
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>
      <span className={styles.srOnly} role="status" aria-live="polite">
        {announcement}
        {flashNote ? ` ${flashNote}` : ""}
      </span>
    </div>
  );
}

function outputCopyText(output: ToolCallOutput): string {
  if (output.type === "text") return output.text;
  if (output.type === "json") return JSON.stringify(output.value, null, 2) ?? "";
  if (output.type === "list") {
    return output.items
      .map((item) => [item.lead, item.title, item.tag && `(${item.tag})`].filter(Boolean).join(" "))
      .join("\n");
  }
  return [output.columns, ...output.rows.map((row) => row.map(cellText))]
    .map((row) => row.join("\t"))
    .join("\n");
}

export function ToolCall(props: ToolCallProps) {
  const {
    id,
    tool,
    title,
    titles,
    status,
    input,
    output,
    summary,
    message,
    durationMs,
    defaultOpen,
    open,
    onOpenChange,
    onApprove,
    onDeny,
    onRetry,
    showInlineApprovalActions,
    renderOutput,
    className,
  } = props;
  const call: ToolCallData = {
    id: id ?? "tool-call",
    tool: tool ?? "web",
    title: title ?? "调用工具",
    titles,
    status: status ?? "success",
    input,
    output,
    summary,
    message,
    durationMs,
  };
  return (
    <div className={styles.root}>
      <ToolCallRow
        call={call}
        open={open}
        defaultOpen={defaultOpen}
        onOpenChange={onOpenChange}
        onApprove={onApprove}
        onDeny={onDeny}
        onRetry={onRetry}
        showInlineApprovalActions={showInlineApprovalActions}
        renderOutput={renderOutput}
        className={className}
      />
    </div>
  );
}

export function ToolCallGroup({
  calls = [],
  active,
  defaultOpen,
  open,
  onOpenChange,
  autoCollapse = true,
  onApprove,
  onDeny,
  onRetry,
  showInlineApprovalActions = true,
  renderOutput,
  className,
}: ToolCallGroupProps) {
  const reduced = useReducedMotion() ?? false;
  const uid = useId();
  const [openState, setOpenState] = useState(
    () =>
      defaultOpen ??
      calls.some(
        (call) =>
          call.status === "running" || call.status === "approval" || call.status === "error",
      ),
  );
  const expanded = open ?? openState;
  const [stagger, setStagger] = useState(false);
  const touched = useRef(false);
  const wasLive = useRef(false);

  const anyRunning = calls.some((call) => call.status === "running");
  const anyApproval = calls.some((call) => call.status === "approval");
  const errorCount = calls.filter((call) => call.status === "error").length;
  const running = active ?? anyRunning;
  const live = anyRunning || anyApproval || errorCount > 0 || running;
  const total = calls.reduce(
    (sum, call) =>
      sum + (call.status === "success" || call.status === "error" ? (call.durationMs ?? 0) : 0),
    0,
  );
  const label =
    anyApproval && !anyRunning
      ? "等待确认"
      : (anyRunning || running) && errorCount === 0
        ? calls.length > 1
          ? `正在执行（${calls.length} 步）`
          : "正在执行"
        : `已完成 ${calls.length} 步`;
  const meta =
    errorCount && !anyRunning
      ? `${errorCount} 步失败`
      : anyApproval || anyRunning || running
        ? undefined
        : formatDuration(total);
  const signature = calls
    .filter((call) => call.status === "approval" || call.status === "error")
    .map((call) => `${call.id}:${call.status}`)
    .join("|");
  const [lastSignature, setLastSignature] = useState(signature);

  if (signature !== lastSignature) {
    setLastSignature(signature);
    if (signature && open === undefined && !openState) setOpenState(true);
  }

  useEffect(() => {
    if (live) wasLive.current = true;
  }, [live]);

  useEffect(() => {
    if (live || !autoCollapse || !expanded || touched.current || !wasLive.current || !calls.length)
      return;
    const timer = window.setTimeout(() => {
      wasLive.current = false;
      if (open === undefined) setOpenState(false);
      onOpenChange?.(false);
    }, 450);
    return () => window.clearTimeout(timer);
  }, [live, autoCollapse, expanded, calls.length, open, onOpenChange]);

  const tools = calls.reduce<ToolCallTool[]>(
    (list, call) =>
      list.some((tool) => toolKey(tool) === toolKey(call.tool)) ? list : [...list, call.tool],
    [],
  );
  const stack = tools.slice(0, 4);

  const groupState = anyApproval
    ? "approval"
    : anyRunning || running
      ? "running"
      : errorCount > 0
        ? "error"
        : "settled";

  return (
    <GroupTouch.Provider
      value={{
        touch: () => {
          touched.current = true;
        },
      }}
    >
      <div
        className={[styles.root, styles.group, className].filter(Boolean).join(" ")}
        data-open={expanded || undefined}
        data-state={groupState}
      >
        <div className={styles.groupHead}>
          <button
            type="button"
            className={styles.groupToggle}
            aria-expanded={expanded}
            aria-controls={`${uid}-list`}
            onClick={() => {
              const next = !expanded;
              touched.current = true;
              if (next) setStagger(true);
              if (open === undefined) setOpenState(next);
              onOpenChange?.(next);
            }}
          >
            <span className={styles.stack} aria-hidden="true">
              <AnimatePresence initial={false}>
                {stack.map((tool, index) => (
                  <motion.span
                    key={toolKey(tool)}
                    className={styles.stackItem}
                    style={{ zIndex: index + 1 }}
                    initial={
                      reduced ? { opacity: 0 } : { opacity: 0, scale: 0.6, width: 0, marginLeft: 0 }
                    }
                    animate={{ opacity: 1, scale: 1, width: 20, marginLeft: index ? -4 : 0 }}
                    exit={
                      reduced ? { opacity: 0 } : { opacity: 0, scale: 0.6, width: 0, marginLeft: 0 }
                    }
                    transition={
                      reduced
                        ? instantTransition
                        : {
                            ...motionTokens.spring.morph,
                            opacity: { duration: motionTokens.duration.fast },
                          }
                    }
                  >
                    <ToolMark tool={tool} size={12} className={styles.stackMark} />
                  </motion.span>
                ))}
              </AnimatePresence>
              {tools.length > stack.length ? (
                <span className={styles.stackMore}>+{tools.length - stack.length}</span>
              ) : null}
            </span>
            <TextShimmer
              active={(anyRunning || running) && !anyApproval && errorCount === 0}
              className={styles.groupLabel}
            >
              {label}
            </TextShimmer>
            <span className={styles.groupMeta}>
              <AnimatePresence initial={false} mode="popLayout">
                {meta ? (
                  <motion.span
                    key={meta}
                    className={errorCount ? styles.groupMetaFailed : undefined}
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: reduced ? 0 : motionTokens.duration.fast }}
                  >
                    {meta}
                  </motion.span>
                ) : null}
              </AnimatePresence>
            </span>
            <ChevronDown
              size={16}
              strokeWidth={1.75}
              className={styles.chevron}
              aria-hidden="true"
            />
          </button>
        </div>
        <AnimatePresence initial={false}>
          {expanded ? (
            <motion.div
              key="list"
              id={`${uid}-list`}
              className={styles.listClip}
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: "auto", opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              transition={
                reduced
                  ? instantTransition
                  : {
                      ...motionTokens.spring.smooth,
                      opacity: { duration: motionTokens.duration.fast },
                    }
              }
              onAnimationComplete={() => setStagger(false)}
            >
              <div className={styles.calls} role="list">
                <AnimatePresence initial={stagger}>
                  {calls.map((call, index) => (
                    <motion.div
                      key={call.id}
                      role="listitem"
                      className={styles.item}
                      initial={
                        reduced
                          ? { opacity: 0 }
                          : stagger
                            ? { opacity: 0, y: -6 }
                            : { opacity: 0, height: 0 }
                      }
                      animate={{ opacity: 1, y: 0, height: "auto" }}
                      exit={{ opacity: 0, height: 0 }}
                      transition={
                        reduced
                          ? instantTransition
                          : stagger
                            ? {
                                opacity: {
                                  duration: motionTokens.duration.standard,
                                  delay: 0.02 * index,
                                },
                                y: { ...motionTokens.spring.snappy, delay: 0.02 * index },
                              }
                            : {
                                height: motionTokens.spring.smooth,
                                opacity: { duration: motionTokens.duration.fast, delay: 0.06 },
                              }
                      }
                    >
                      <ToolCallRow
                        call={call}
                        flush
                        showInlineApprovalActions={showInlineApprovalActions}
                        renderOutput={renderOutput}
                        onApprove={onApprove ? () => onApprove(call) : undefined}
                        onDeny={onDeny ? () => onDeny(call) : undefined}
                        onRetry={onRetry ? () => onRetry(call) : undefined}
                      />
                    </motion.div>
                  ))}
                </AnimatePresence>
              </div>
            </motion.div>
          ) : null}
        </AnimatePresence>
      </div>
    </GroupTouch.Provider>
  );
}

export default ToolCallGroup;
