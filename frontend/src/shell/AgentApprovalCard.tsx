import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import {
  AnimatePresence,
  animate,
  motion,
  useMotionValue,
  useReducedMotion,
  useTransform,
} from "motion/react";
import {
  Check,
  ChevronDown,
  CircleAlert,
  FilePen,
  RotateCcw,
  ShieldAlert,
  Terminal,
  X,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { CodeBlock } from "@/components/arc/code-block/code-block";
import { motionTokens } from "@/components/arc/lib/motion-tokens";
import styles from "./AgentApprovalCard.module.css";

export type AgentApprovalStatus = "pending" | "approved" | "rejected" | "cancelled";

export interface AgentApprovalItem {
  approvalId: string;
  callId: string;
  tool: string;
  arguments: Record<string, unknown>;
  reason: string;
  status: AgentApprovalStatus;
}

export interface AgentApprovalCardProps {
  approval: AgentApprovalItem;
  onApprove: (approvalId: string) => Promise<void>;
  onDeny: (approvalId: string) => Promise<void>;
}

type DecisionAction = "approve" | "deny";

type SubmissionState =
  | { phase: "idle" }
  | { phase: "submitting"; action: DecisionAction }
  | { phase: "error"; action: DecisionAction; message: string };

const ENTER_TWEEN = {
  duration: motionTokens.duration.fast,
  ease: [...motionTokens.ease.enter] as [number, number, number, number],
} as const;

const EXIT_TWEEN = {
  duration: motionTokens.duration.instant,
  ease: [...motionTokens.ease.standard] as [number, number, number, number],
} as const;

const INSTANT = { duration: 0 } as const;
const PRESS_SPRING = { type: "spring", stiffness: 620, damping: 34, mass: 0.72 } as const;
const RELEASE_SPRING = { type: "spring", stiffness: 460, damping: 28, mass: 0.76 } as const;

/** 平滑跟随子内容高度，切换按钮态与结果条时不跳动 */
function AutoHeight({
  children,
  reduced,
  className,
}: {
  children: ReactNode;
  reduced: boolean;
  className?: string;
}) {
  const innerRef = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState<number | "auto">("auto");

  useLayoutEffect(() => {
    const node = innerRef.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      const measured = entry?.borderBoxSize?.[0]?.blockSize ?? node.offsetHeight;
      setHeight(measured);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  return (
    <motion.div
      className={[styles.autoHeight, className].filter(Boolean).join(" ")}
      initial={false}
      animate={{ height }}
      transition={reduced ? INSTANT : motionTokens.spring.smooth}
    >
      <div ref={innerRef} className={styles.autoHeightInner}>
        {children}
      </div>
    </motion.div>
  );
}

/** 审批操作按钮：按住即时压感，移出立刻取消回弹，提交态锁定防重复触发 */
function DecisionButton({
  tone,
  loading,
  disabled,
  reduced,
  shortcut,
  onClick,
  children,
}: {
  tone: "primary" | "secondary";
  loading?: boolean;
  disabled?: boolean;
  reduced: boolean;
  shortcut?: string;
  onClick: () => void;
  children: ReactNode;
}) {
  const [pressed, setPressed] = useState(false);
  const pressP = useMotionValue(0);

  useEffect(() => {
    const target = pressed && !disabled ? 1 : 0;
    if (reduced) {
      pressP.jump(target);
      return;
    }
    const ctrl = animate(pressP, target, pressed ? PRESS_SPRING : RELEASE_SPRING);
    return () => ctrl.stop();
  }, [pressed, disabled, reduced, pressP]);

  const scale = useTransform(() => 1 - pressP.get() * 0.036);

  return (
    <motion.button
      type="button"
      className={tone === "primary" ? styles.approveBtn : styles.denyBtn}
      data-loading={loading || undefined}
      aria-busy={loading || undefined}
      disabled={disabled}
      style={disabled ? undefined : { scale }}
      onPointerDown={(event) => {
        if (!disabled && event.button === 0) setPressed(true);
      }}
      onPointerUp={() => setPressed(false)}
      onPointerLeave={() => setPressed(false)}
      onPointerCancel={() => setPressed(false)}
      onBlur={() => setPressed(false)}
      onKeyDown={(event) => {
        if (!disabled && (event.key === " " || event.key === "Enter")) setPressed(true);
      }}
      onKeyUp={() => setPressed(false)}
      onClick={onClick}
    >
      {loading ? <span className={styles.btnSpinner} aria-hidden="true" /> : null}
      <span className={styles.btnLabel}>{children}</span>
      {shortcut && !loading ? (
        <kbd className={styles.shortcutHint} aria-hidden="true">
          {shortcut}
        </kbd>
      ) : null}
    </motion.button>
  );
}

function toolMeta(tool: string): {
  title: string;
  approveLabel: string;
  icon: ReactNode;
} {
  if (tool === "run_python") {
    return {
      title: "执行 Python 代码",
      approveLabel: "批准执行",
      icon: <Terminal size={14} strokeWidth={1.75} aria-hidden="true" />,
    };
  }
  if (tool === "write_note") {
    return {
      title: "写入项目笔记",
      approveLabel: "批准写入",
      icon: <FilePen size={14} strokeWidth={1.75} aria-hidden="true" />,
    };
  }
  return {
    title: `执行工具 ${tool}`,
    approveLabel: "批准执行",
    icon: <ShieldAlert size={14} strokeWidth={1.75} aria-hidden="true" />,
  };
}

function statusTagMeta(status: AgentApprovalStatus): {
  tone: "warning" | "success" | "neutral";
  label: string;
} {
  switch (status) {
    case "pending":
      return { tone: "warning", label: "需确认" };
    case "approved":
      return { tone: "success", label: "已批准" };
    case "rejected":
      return { tone: "neutral", label: "已拒绝" };
    case "cancelled":
      return { tone: "neutral", label: "已停止" };
  }
}

function stringArg(args: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const value = args[key];
    if (typeof value === "string" && value.length > 0) return value;
  }
  return "";
}

function payloadTargetSummary(tool: string, args: Record<string, unknown>): string {
  if (tool === "run_python") {
    const code = stringArg(args, ["code", "script", "source"]);
    const lines = code ? code.split("\n").length : 0;
    return lines > 0 ? `sandbox.py · ${lines} 行` : "sandbox.py";
  }
  if (tool === "write_note") {
    const rawName = stringArg(args, ["filename", "path", "name", "file"]) || "note.md";
    return rawName.startsWith("notes/") ? rawName : `notes/${rawName}`;
  }
  const keys = Object.keys(args);
  return keys.length > 0 ? `参数 · ${keys.length} 项` : "查看详情";
}

function formatDataPreview(value: unknown): string | null {
  if (value === undefined || value === null || value === "") return null;
  if (typeof value === "string") {
    try {
      return JSON.stringify(JSON.parse(value), null, 2);
    } catch {
      return value;
    }
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return "[不可序列化数据]";
  }
}

function PythonPayload({ args, reduced }: { args: Record<string, unknown>; reduced: boolean }) {
  const [dataOpen, setDataOpen] = useState(false);
  const dataId = useId();
  const code = stringArg(args, ["code", "script", "source"]);
  const dataText = formatDataPreview(args.data_json ?? args.data);

  return (
    <div className={styles.payloadStack}>
      <p className={styles.reason}>
        仅本次执行 · 离线容器 · 最长 10 秒。请先核对代码和附带数据，输出会发给模型。
      </p>
      <CodeBlock
        code={code || "# 无代码内容"}
        filename="sandbox.py"
        language="python"
        maxLines={8}
        className={styles.codePreview}
      />
      {dataText ? (
        <div className={styles.dataSection}>
          <button
            type="button"
            className={styles.dataToggle}
            aria-expanded={dataOpen}
            aria-controls={dataId}
            onClick={() => setDataOpen((open) => !open)}
          >
            <span>附带数据</span>
            <ChevronDown
              size={14}
              strokeWidth={1.75}
              className={styles.dataChevron}
              data-open={dataOpen || undefined}
              aria-hidden="true"
            />
          </button>
          <AnimatePresence initial={false}>
            {dataOpen ? (
              <motion.div
                key="data"
                id={dataId}
                className={styles.dataClip}
                initial={{ height: 0, opacity: 0 }}
                animate={{ height: "auto", opacity: 1 }}
                exit={{ height: 0, opacity: 0 }}
                transition={
                  reduced
                    ? INSTANT
                    : {
                        ...motionTokens.spring.smooth,
                        opacity: { duration: motionTokens.duration.fast },
                      }
                }
              >
                <pre className={styles.jsonPreview}>{dataText}</pre>
              </motion.div>
            ) : null}
          </AnimatePresence>
        </div>
      ) : null}
    </div>
  );
}

function NotePayload({ args }: { args: Record<string, unknown> }) {
  const [expanded, setExpanded] = useState(false);
  const rawName = stringArg(args, ["filename", "path", "name", "file"]) || "note.md";
  const notePath = rawName.startsWith("notes/") ? rawName : `notes/${rawName}`;
  const content = stringArg(args, ["content", "markdown", "body", "text"]);
  const longNote = content.length > 260 || content.split("\n").length > 7;

  return (
    <div className={styles.noteBox}>
      <div className={styles.noteHeader}>
        <span className={styles.notePath} title={notePath}>
          {notePath}
        </span>
      </div>
      <div className={styles.noteBody} data-expanded={expanded || undefined}>
        {content ? (
          <div className={styles.noteMarkdown}>
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
          </div>
        ) : (
          <p className={styles.noteEmpty}>空白笔记</p>
        )}
      </div>
      {longNote ? (
        <button
          type="button"
          className={styles.noteToggle}
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          <span>{expanded ? "收起预览" : "展开全文"}</span>
          <ChevronDown
            size={14}
            strokeWidth={1.75}
            className={styles.dataChevron}
            data-open={expanded || undefined}
            aria-hidden="true"
          />
        </button>
      ) : null}
    </div>
  );
}

function GenericPayload({ args }: { args: Record<string, unknown> }) {
  const formatted = JSON.stringify(args, null, 2) ?? "{}";
  return (
    <div className={styles.genericBox}>
      <pre className={styles.jsonPreview}>{formatted}</pre>
    </div>
  );
}

export function AgentApprovalCard({ approval, onApprove, onDeny }: AgentApprovalCardProps) {
  const reduced = useReducedMotion() ?? false;
  const titleId = useId();
  const payloadId = useId();
  const [submission, setSubmission] = useState<SubmissionState>({ phase: "idle" });
  /** 已落定（批准/拒绝/停止）后默认收束请求详情，用户随时可一键展开核查原始请求 */
  const [settledExpanded, setSettledExpanded] = useState(false);
  const inFlightRef = useRef(false);

  const meta = toolMeta(approval.tool);
  const tag = statusTagMeta(approval.status);
  const isPending = approval.status === "pending";
  const submittingAction =
    isPending && submission.phase === "submitting" ? submission.action : null;
  const showPayload = isPending || settledExpanded;
  const summaryLabel = payloadTargetSummary(approval.tool, approval.arguments);

  async function submit(action: DecisionAction) {
    if (!isPending || inFlightRef.current) return;
    inFlightRef.current = true;
    setSubmission({ phase: "submitting", action });
    try {
      if (action === "approve") {
        await onApprove(approval.approvalId);
      } else {
        await onDeny(approval.approvalId);
      }
      setSubmission({ phase: "idle" });
    } catch (error) {
      const message = error instanceof Error && error.message ? error.message : "提交失败，请重试";
      setSubmission({ phase: "error", action, message });
    } finally {
      inFlightRef.current = false;
    }
  }

  function handleCardKeyDown(event: ReactKeyboardEvent<HTMLElement>) {
    if (!isPending || submittingAction !== null) return;
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      void submit("approve");
    }
  }

  const footerKey = !isPending
    ? `settled-${approval.status}`
    : submission.phase === "error"
      ? `error-${submission.action}`
      : "pending";

  return (
    <section
      className={styles.card}
      data-status={approval.status}
      aria-labelledby={titleId}
      onKeyDown={handleCardKeyDown}
    >
      <span className={styles.statusRail} aria-hidden="true" />

      <header className={styles.header}>
        <span className={styles.toolWell}>{meta.icon}</span>
        <h4 id={titleId} className={styles.title}>
          {meta.title}
        </h4>
        <span className={styles.statusTag} data-tone={tag.tone}>
          {tag.label}
        </span>
      </header>

      {approval.reason ? <p className={styles.reason}>{approval.reason}</p> : null}

      {!isPending ? (
        <button
          type="button"
          className={styles.settledDisclosure}
          aria-expanded={settledExpanded}
          aria-controls={payloadId}
          onClick={() => setSettledExpanded((open) => !open)}
        >
          <span className={styles.settledSummary} title={summaryLabel}>
            {summaryLabel}
          </span>
          <span className={styles.settledAction}>
            <span>{settledExpanded ? "收起" : "查看"}</span>
            <ChevronDown
              size={13}
              strokeWidth={1.75}
              className={styles.dataChevron}
              data-open={settledExpanded || undefined}
              aria-hidden="true"
            />
          </span>
        </button>
      ) : null}

      <AnimatePresence initial={false}>
        {showPayload ? (
          <motion.div
            key="payload"
            id={payloadId}
            className={styles.payloadClip}
            initial={isPending ? false : { height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={
              reduced
                ? INSTANT
                : {
                    ...motionTokens.spring.smooth,
                    opacity: { duration: motionTokens.duration.fast },
                  }
            }
          >
            <div className={styles.payload}>
              {approval.tool === "run_python" ? (
                <PythonPayload args={approval.arguments} reduced={reduced} />
              ) : approval.tool === "write_note" ? (
                <NotePayload args={approval.arguments} />
              ) : (
                <GenericPayload args={approval.arguments} />
              )}
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <AutoHeight reduced={reduced} className={styles.footerSlot}>
        <AnimatePresence initial={false} mode="popLayout">
          {!isPending ? (
            <motion.div
              key={footerKey}
              className={styles.resultRow}
              initial={{ opacity: 0, y: reduced ? 0 : 2 }}
              animate={{ opacity: 1, y: 0, transition: reduced ? INSTANT : ENTER_TWEEN }}
              exit={{
                opacity: 0,
                pointerEvents: "none",
                transition: reduced ? INSTANT : EXIT_TWEEN,
              }}
            >
              {approval.status === "approved" ? (
                <>
                  <Check
                    size={14}
                    strokeWidth={2}
                    className={styles.resultIcon}
                    data-tone="success"
                    aria-hidden="true"
                  />
                  <span>已批准，继续执行</span>
                </>
              ) : approval.status === "rejected" ? (
                <>
                  <X
                    size={14}
                    strokeWidth={2}
                    className={styles.resultIcon}
                    data-tone="muted"
                    aria-hidden="true"
                  />
                  <span>已拒绝 · 未执行</span>
                </>
              ) : (
                <>
                  <X
                    size={14}
                    strokeWidth={2}
                    className={styles.resultIcon}
                    data-tone="muted"
                    aria-hidden="true"
                  />
                  <span>已停止 · 未执行</span>
                </>
              )}
            </motion.div>
          ) : submission.phase === "error" ? (
            <motion.div
              key={footerKey}
              className={styles.errorBox}
              role="alert"
              initial={{ opacity: 0, y: reduced ? 0 : 2 }}
              animate={{ opacity: 1, y: 0, transition: reduced ? INSTANT : ENTER_TWEEN }}
              exit={{
                opacity: 0,
                pointerEvents: "none",
                transition: reduced ? INSTANT : EXIT_TWEEN,
              }}
            >
              <p className={styles.errorText}>
                <CircleAlert
                  size={14}
                  strokeWidth={1.75}
                  className={styles.resultIcon}
                  data-tone="danger"
                  aria-hidden="true"
                />
                <span>{submission.message}</span>
              </p>
              <div className={styles.actions}>
                <DecisionButton
                  tone="secondary"
                  reduced={reduced}
                  onClick={() => void submit("deny")}
                >
                  拒绝
                </DecisionButton>
                <DecisionButton
                  tone="primary"
                  reduced={reduced}
                  onClick={() => void submit(submission.action)}
                >
                  <RotateCcw size={13} strokeWidth={1.75} aria-hidden="true" />
                  重试
                </DecisionButton>
              </div>
            </motion.div>
          ) : (
            <motion.div
              key={footerKey}
              className={styles.actions}
              initial={{ opacity: 0, y: reduced ? 0 : 2 }}
              animate={{ opacity: 1, y: 0, transition: reduced ? INSTANT : ENTER_TWEEN }}
              exit={{
                opacity: 0,
                pointerEvents: "none",
                transition: reduced ? INSTANT : EXIT_TWEEN,
              }}
            >
              <DecisionButton
                tone="secondary"
                loading={submittingAction === "deny"}
                disabled={submittingAction !== null}
                reduced={reduced}
                onClick={() => void submit("deny")}
              >
                拒绝
              </DecisionButton>
              <DecisionButton
                tone="primary"
                loading={submittingAction === "approve"}
                disabled={submittingAction !== null}
                reduced={reduced}
                shortcut="⌘↵"
                onClick={() => void submit("approve")}
              >
                {meta.approveLabel}
              </DecisionButton>
            </motion.div>
          )}
        </AnimatePresence>
      </AutoHeight>
    </section>
  );
}
