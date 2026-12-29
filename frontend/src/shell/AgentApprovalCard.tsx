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
  MapPin,
  PenTool,
  RotateCcw,
  ShieldAlert,
  Terminal,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ApiFailure, type StudioPreview } from "@/api";
import { CodeBlock } from "@/components/arc/code-block/code-block";
import { motionTokens } from "@/components/arc/lib/motion-tokens";
import { inkColor, type Ink } from "@/studio/ink";
import {
  describeStudioDiffText,
  formatStepNumbers,
  initialStepSelection,
  isRetryableSelectionError,
  linkedStepIndices,
  normalizeAcceptedSteps,
  resolveStudioApprovalOutcome,
  studioOperationLabel,
  studioPreviewTarget,
  studioShapeLabel,
  supportsStepSelection,
  toggleStepSelection,
  type StudioPreviewTarget,
} from "./readingContext";
import styles from "./AgentApprovalCard.module.css";

export type AgentApprovalStatus = "pending" | "approved" | "rejected" | "cancelled";

export interface AgentApprovalItem {
  approvalId: string;
  callId: string;
  tool: string;
  arguments: Record<string, unknown>;
  reason: string;
  preview?: StudioPreview;
  previewUnsafe?: boolean;
  /** 断线或正在停止时立即冻结未决审批，只有服务端重新核验后方可解冻 */
  frozen?: boolean;
  frozenMessage?: string;
  /** 本轮实际提交或由服务端 approval_resolved 确认的 0 基采纳序号 */
  acceptedSteps?: number[];
  /** 同 call_id 对应的 tool_result，作为实际写入/采纳状态的唯一依据 */
  result?: {
    ok: boolean;
    error?: string | null;
    summary?: string;
  };
  status: AgentApprovalStatus;
}

export interface AgentApprovalCardProps {
  approval: AgentApprovalItem;
  fileName?: string;
  onApprove: (approvalId: string, acceptedSteps?: number[]) => Promise<void>;
  onDeny: (approvalId: string) => Promise<void>;
  onLocatePreview?: (target: StudioPreviewTarget) => void;
  onReloadStudioLayer?: (fileId: string, kind: "notes" | "draft") => void;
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
  countLabel,
  onClick,
  children,
}: {
  tone: "primary" | "secondary";
  loading?: boolean;
  disabled?: boolean;
  reduced: boolean;
  shortcut?: string;
  countLabel?: string;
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
      aria-label={
        countLabel && typeof children === "string" ? `${children} ${countLabel}` : undefined
      }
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
      <span className={styles.btnLabel}>
        {children}
        {countLabel ? <span className={styles.countLabel}>{countLabel}</span> : null}
      </span>
      {shortcut && !loading ? (
        <kbd className={styles.shortcutHint} aria-hidden="true">
          {shortcut}
        </kbd>
      ) : null}
    </motion.button>
  );
}

function toolMeta(
  tool: string,
  preview?: StudioPreview,
  selection?: { enabled: boolean; selectedCount: number },
): {
  title: string;
  shortTitle: string;
  approveLabel: string;
  countLabel?: string;
  icon: ReactNode;
} {
  if (tool === "propose_studio") {
    const isDraft = preview?.kind === "draft";
    const count = preview?.steps.length ?? 0;
    let approveLabel = count > 1 ? "采纳本组" : "采纳本组改动";
    let countLabel = count > 1 ? `${count} 项` : undefined;
    if (selection?.enabled && count > 0) {
      if (selection.selectedCount === 0) {
        approveLabel = "请选择改动项";
        countLabel = undefined;
      } else if (selection.selectedCount === count) {
        approveLabel = count > 1 ? "采纳全部" : "采纳此项";
      } else {
        approveLabel = "采纳所选";
        countLabel = `${selection.selectedCount}/${count} 项`;
      }
    }
    return {
      title: isDraft ? "编辑稿修改预演" : "批注与图示预演",
      shortTitle: isDraft ? "编辑稿预演" : "批注预演",
      approveLabel,
      countLabel,
      icon: isDraft ? (
        <FilePen size={14} strokeWidth={1.75} aria-hidden="true" />
      ) : (
        <PenTool size={14} strokeWidth={1.75} aria-hidden="true" />
      ),
    };
  }
  if (tool === "run_python") {
    return {
      title: "执行 Python 代码",
      shortTitle: "执行 Python",
      approveLabel: "批准执行",
      icon: <Terminal size={14} strokeWidth={1.75} aria-hidden="true" />,
    };
  }
  if (tool === "write_note") {
    return {
      title: "写入项目笔记",
      shortTitle: "写入笔记",
      approveLabel: "批准写入",
      icon: <FilePen size={14} strokeWidth={1.75} aria-hidden="true" />,
    };
  }
  return {
    title: `执行工具 ${tool}`,
    shortTitle: tool,
    approveLabel: "批准执行",
    icon: <ShieldAlert size={14} strokeWidth={1.75} aria-hidden="true" />,
  };
}

type StatusTagTone = ReturnType<typeof resolveStudioApprovalOutcome>["tone"];

interface ApprovalStatusMeta {
  tone: StatusTagTone;
  label: string;
  receipt?: string;
}

function nonStudioStatusMeta(
  status: AgentApprovalStatus,
  result?: AgentApprovalItem["result"],
): ApprovalStatusMeta {
  switch (status) {
    case "pending":
      return { tone: "pending", label: "待确认" };
    case "approved":
      if (result?.ok === true) return { tone: "success", label: "执行成功", receipt: "执行成功" };
      if (result?.ok === false)
        return { tone: "danger", label: "执行未成功", receipt: "执行未成功" };
      return { tone: "waiting_receipt", label: "已批准", receipt: "已批准 · 等待回执" };
    case "rejected":
      return { tone: "neutral", label: "已拒绝", receipt: "已拒绝 · 未执行" };
    case "cancelled":
      return { tone: "neutral", label: "已停止", receipt: "已停止 · 未执行" };
  }
}

function stringArg(args: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const value = args[key];
    if (typeof value === "string" && value.length > 0) return value;
  }
  return "";
}

function settledHeadline(
  tool: string,
  args: Record<string, unknown>,
  shortTitle: string,
  preview?: StudioPreview,
  acceptedSteps?: readonly number[],
  resultOk?: boolean,
): string {
  if (tool === "propose_studio") {
    if (!preview) return shortTitle;
    const total = preview.steps.length;
    if (
      resultOk === true &&
      acceptedSteps &&
      acceptedSteps.length > 0 &&
      acceptedSteps.length < total
    ) {
      return `${shortTitle} · ${acceptedSteps.length}/${total}`;
    }
    return `${shortTitle} · ${total} 项`;
  }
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
  return keys.length > 0 ? `${shortTitle} · ${keys.length} 项` : shortTitle;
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

function StudioPreviewPayload({
  preview,
  unsafe,
  isPending,
  approvalStatus,
  result,
  fileName,
  canSelectSteps,
  selectedSteps,
  acceptedSteps,
  receiptText,
  selectionDisabled,
  onToggleStep,
  onSelectAllSteps,
  onClearAllSteps,
  onLocatePreview,
}: {
  preview?: StudioPreview;
  unsafe?: boolean;
  isPending: boolean;
  approvalStatus: AgentApprovalStatus;
  result?: AgentApprovalItem["result"];
  fileName?: string;
  canSelectSteps: boolean;
  selectedSteps: readonly number[];
  acceptedSteps?: readonly number[];
  receiptText?: string;
  selectionDisabled: boolean;
  onToggleStep: (index: number) => void;
  onSelectAllSteps: () => void;
  onClearAllSteps: () => void;
  onLocatePreview?: AgentApprovalCardProps["onLocatePreview"];
}) {
  const [inspectedIndex, setInspectedIndex] = useState<number | null>(null);

  if (unsafe || !preview) {
    return (
      <div className={styles.studioUnsafe} role="alert">
        无法安全展示预演差异，已拦截确认；原件与已有批注保持不变。
      </div>
    );
  }

  const kindLabel = preview.kind === "draft" ? "编辑稿" : "批注图层";
  const total = preview.steps.length;
  const selectedSet = new Set(selectedSteps);
  const settledAcceptedSet = new Set(
    acceptedSteps && acceptedSteps.length > 0
      ? acceptedSteps
      : preview.steps.map((_, index) => index),
  );
  const canSelect = isPending && canSelectSteps;
  const showSelectAll = canSelect && total > 1;
  const allSelected = selectedSteps.length === total;
  let countText = `共 ${total} 项`;
  if (canSelect) {
    if (total === 1) {
      countText = selectedSteps.length > 0 ? "已选" : "未选";
    } else {
      countText = `已选 ${selectedSteps.length}/${total} 项`;
    }
  }

  return (
    <div className={styles.studioBox}>
      {!isPending && receiptText ? (
        <div className={styles.studioReceipt} role="status">
          <span className={styles.studioReceiptLead}>回执</span>
          <span>{receiptText}</span>
        </div>
      ) : null}

      <div className={styles.studioMeta}>
        {fileName ? (
          <div className={styles.studioFile} title={fileName}>
            {fileName}
          </div>
        ) : null}
        <div className={styles.studioMetaInfo}>
          <span className={styles.studioKind}>{kindLabel}</span>
          <span className={styles.studioSep} aria-hidden="true">
            ·
          </span>
          <span className={styles.studioVersion}>基准 v{preview.version}</span>
          {!showSelectAll ? (
            <>
              <span className={styles.studioSep} aria-hidden="true">
                ·
              </span>
              <span className={styles.studioCount}>{countText}</span>
            </>
          ) : null}
        </div>
        {showSelectAll ? (
          <div className={styles.studioMetaBar}>
            <span className={styles.studioCount}>{countText}</span>
            <button
              type="button"
              className={styles.studioSelectAllBtn}
              disabled={selectionDisabled}
              onClick={() => (allSelected ? onClearAllSteps() : onSelectAllSteps())}
            >
              {allSelected ? "取消全选" : "全选"}
            </button>
          </div>
        ) : null}
      </div>

      <ol className={styles.studioSteps} aria-label="预演改动明细">
        {preview.steps.map((step, index) => {
          const opLabel = studioOperationLabel(step.operation);
          const shapeLabel = studioShapeLabel(step.shape);
          const stepDesc = `第 ${index + 1} 项：${shapeLabel ? `${opLabel}，${shapeLabel}` : opLabel}`;
          const target = studioPreviewTarget(preview, step);
          const beforeText = describeStudioDiffText(step, step.before);
          const afterText = describeStudioDiffText(step, step.after);
          const locationText =
            step.page !== null
              ? `第 ${step.page} 页`
              : preview.kind === "draft"
                ? "编辑稿"
                : "当前页";
          const members = canSelectSteps ? linkedStepIndices(preview.steps, index) : [index];
          const isLinked = canSelectSteps && members.length > 1;
          const isChecked = canSelectSteps ? selectedSet.has(index) : true;
          const isInspected = inspectedIndex === index;

          let settledTag: { label: string; tone: "success" | "muted" | "warning" } | null = null;
          if (!isPending) {
            if (result?.ok === true) {
              settledTag = settledAcceptedSet.has(index)
                ? { label: "已采纳", tone: "success" }
                : { label: "未采纳", tone: "muted" };
            } else if (approvalStatus === "approved" && !result) {
              settledTag = settledAcceptedSet.has(index)
                ? { label: "待回执", tone: "warning" }
                : { label: "未选择", tone: "muted" };
            } else {
              settledTag = { label: "未采纳", tone: "muted" };
            }
          }

          const mutedRow = isPending ? canSelectSteps && !isChecked : settledTag?.tone === "muted";

          return (
            <li
              key={`${preview.proposal_id}-${index}`}
              className={styles.studioStep}
              data-muted={mutedRow || undefined}
              data-inspected={isInspected || undefined}
            >
              <div className={styles.studioStepHead}>
                <div className={styles.studioStepLead}>
                  {isPending && canSelectSteps ? (
                    <input
                      type="checkbox"
                      className={styles.studioCheckbox}
                      checked={isChecked}
                      disabled={selectionDisabled}
                      aria-label={`选择${stepDesc}`}
                      onChange={() => onToggleStep(index)}
                    />
                  ) : null}

                  <button
                    type="button"
                    className={styles.studioInspectBtn}
                    aria-expanded={isInspected}
                    aria-label={`${stepDesc}，${isInspected ? "收起详情" : "查看详情"}`}
                    title={`${stepDesc}（${isInspected ? "收起详情" : "展开详情"}）`}
                    onClick={() =>
                      setInspectedIndex((current) => (current === index ? null : index))
                    }
                  >
                    <span className={styles.studioOpText}>
                      {step.operation === "annotate" && shapeLabel
                        ? shapeLabel
                        : shapeLabel
                          ? `${opLabel} · ${shapeLabel}`
                          : opLabel}
                    </span>
                  </button>
                </div>

                <div className={styles.studioStepRight}>
                  {settledTag ? (
                    <span className={styles.studioStepBadge} data-tone={settledTag.tone}>
                      {settledTag.label}
                    </span>
                  ) : null}

                  {onLocatePreview ? (
                    <button
                      type="button"
                      className={styles.studioLocateBtn}
                      title={`定位到${locationText}`}
                      aria-label={
                        target.outline
                          ? `定位到${locationText}，仅预览${shapeLabel}轮廓`
                          : `定位到${locationText}`
                      }
                      onClick={() => onLocatePreview(target)}
                    >
                      <MapPin size={11} strokeWidth={1.75} aria-hidden="true" />
                      <span>{locationText}</span>
                    </button>
                  ) : (
                    <span className={styles.studioPlace}>{locationText}</span>
                  )}
                </div>
              </div>

              {isLinked ? (
                <div
                  className={styles.studioLinkHint}
                  title="涉及同一对象或关联段落，勾选或取消时会整组联动"
                >
                  关联组 · 与{formatStepNumbers(members)}联选
                </div>
              ) : null}

              {beforeText ? (
                <div
                  className={styles.studioDiffRow}
                  data-side="before"
                  data-replaced={
                    (preview.kind === "draft" && step.operation === "replace") || undefined
                  }
                  data-expanded={isInspected || undefined}
                >
                  <span className={styles.studioDiffLabel}>
                    {step.operation === "reply" ? "原评" : "原文"}
                  </span>
                  <span className={styles.studioDiffText}>{beforeText}</span>
                </div>
              ) : isInspected ? (
                <div className={styles.studioDiffRow} data-side="before" data-expanded="true">
                  <span className={styles.studioDiffLabel}>原文</span>
                  <span className={styles.studioDiffEmpty}>无（新增内容）</span>
                </div>
              ) : null}
              {afterText ? (
                <div
                  className={styles.studioDiffRow}
                  data-side="after"
                  data-expanded={isInspected || undefined}
                >
                  <span className={styles.studioDiffLabel}>
                    {step.operation === "annotate"
                      ? "批注"
                      : step.operation === "reply"
                        ? "回复"
                        : preview.kind === "draft" && beforeText
                          ? "改为"
                          : "新增"}
                  </span>
                  <span className={styles.studioDiffText}>{afterText}</span>
                </div>
              ) : null}
              {isInspected && (step.ink || (step.operation === "annotate" && shapeLabel)) ? (
                <div className={styles.studioInspectMeta}>
                  <span>{opLabel}</span>
                  {shapeLabel ? <span>· {shapeLabel}</span> : null}
                  {step.ink ? (
                    <span className={styles.studioInkNote}>
                      <span
                        className={styles.studioInkDot}
                        style={{ background: inkColor(step.ink as Ink) }}
                        aria-hidden="true"
                      />
                      <span>标色</span>
                    </span>
                  ) : null}
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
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

export function AgentApprovalCard({
  approval,
  fileName,
  onApprove,
  onDeny,
  onLocatePreview,
  onReloadStudioLayer,
}: AgentApprovalCardProps) {
  const reduced = useReducedMotion() ?? false;
  const titleId = useId();
  const payloadId = useId();
  const [submission, setSubmission] = useState<SubmissionState>({ phase: "idle" });
  const [staleSubmission, setStaleSubmission] = useState(false);
  /** 已落定（批准/拒绝/停止）后默认收束请求详情，用户随时可一键展开核查原始请求与回执 */
  const [settledExpanded, setSettledExpanded] = useState(false);
  const inFlightRef = useRef(false);

  const isStudio = approval.tool === "propose_studio";
  const preview = approval.preview;
  const proposalKey = preview?.proposal_id ?? approval.approvalId;
  const previewSteps = preview?.steps ?? [];
  const canSelectSteps = isStudio && Boolean(preview) && supportsStepSelection(previewSteps);

  const [selectionState, setSelectionState] = useState<{
    key: string;
    steps: number[];
  }>(() => ({
    key: proposalKey,
    steps: initialStepSelection(previewSteps),
  }));
  const selectedSteps =
    selectionState.key === proposalKey ? selectionState.steps : initialStepSelection(previewSteps);

  const expiresMs = preview ? Date.parse(preview.expires_at) : Number.NaN;
  const [nowMs, setNowMs] = useState(() => Date.now());
  const isPending = approval.status === "pending";
  const isFrozen = isPending && Boolean(approval.frozen);

  useEffect(() => {
    if (!isStudio || !isPending || !Number.isFinite(expiresMs)) return;
    if (expiresMs <= Date.now()) return;
    const delay = Math.min(30_000, Math.max(250, expiresMs - Date.now() + 50));
    const timer = window.setTimeout(() => setNowMs(Date.now()), delay);
    return () => window.clearTimeout(timer);
  }, [isStudio, isPending, expiresMs, nowMs]);

  const expired = isStudio && isPending && Number.isFinite(expiresMs) && expiresMs <= nowMs;
  const studioOutcome = isStudio
    ? resolveStudioApprovalOutcome({
        status: approval.status,
        expired: expired || staleSubmission,
        result: approval.result,
        acceptedSteps: approval.acceptedSteps,
        totalSteps: previewSteps.length || undefined,
      })
    : undefined;

  const meta = toolMeta(approval.tool, preview, {
    enabled: canSelectSteps,
    selectedCount: selectedSteps.length,
  });
  const submittingAction =
    isPending && submission.phase === "submitting" ? submission.action : null;
  const statusMeta: ApprovalStatusMeta = studioOutcome
    ? {
        tone: studioOutcome.tone,
        label: studioOutcome.badge,
        receipt: studioOutcome.message,
      }
    : nonStudioStatusMeta(approval.status, approval.result);
  const tag: ApprovalStatusMeta = isFrozen
    ? { tone: "neutral", label: "已冻结" }
    : submittingAction
      ? { tone: "waiting_receipt", label: "处理中" }
      : statusMeta;
  const showPayload = isPending || settledExpanded;
  const compactSettledTitle = settledHeadline(
    approval.tool,
    approval.arguments,
    meta.shortTitle,
    preview,
    approval.acceptedSteps,
    approval.result?.ok,
  );

  const noStepsSelected = canSelectSteps && selectedSteps.length === 0;
  const approveBlocked =
    isFrozen ||
    (isStudio &&
      (expired ||
        staleSubmission ||
        Boolean(approval.previewUnsafe) ||
        !preview ||
        noStepsSelected));

  function handleToggleStep(index: number) {
    if (!isPending || isFrozen || submittingAction !== null || !canSelectSteps) return;
    const next = toggleStepSelection(previewSteps, selectedSteps, index);
    setSelectionState({ key: proposalKey, steps: next });
    if (submission.phase === "error") setSubmission({ phase: "idle" });
  }

  function handleSelectAllSteps() {
    if (!isPending || isFrozen || submittingAction !== null || !canSelectSteps) return;
    setSelectionState({ key: proposalKey, steps: initialStepSelection(previewSteps) });
    if (submission.phase === "error") setSubmission({ phase: "idle" });
  }

  function handleClearAllSteps() {
    if (!isPending || isFrozen || submittingAction !== null || !canSelectSteps) return;
    setSelectionState({ key: proposalKey, steps: [] });
    if (submission.phase === "error") setSubmission({ phase: "idle" });
  }

  async function submit(action: DecisionAction) {
    if (!isPending || isFrozen || inFlightRef.current) return;
    if (action === "approve" && approveBlocked) return;
    let acceptedToSend: number[] | undefined;
    if (action === "approve" && canSelectSteps) {
      const normalized = normalizeAcceptedSteps(previewSteps, selectedSteps);
      if (!normalized) {
        setSubmission({
          phase: "error",
          action: "approve",
          message: "请至少选择完整的一组修订项，或点击拒绝",
        });
        return;
      }
      acceptedToSend = normalized;
    }
    inFlightRef.current = true;
    setSubmission({ phase: "submitting", action });
    try {
      if (action === "approve") {
        await onApprove(approval.approvalId, acceptedToSend);
      } else {
        await onDeny(approval.approvalId);
      }
      setSubmission({ phase: "idle" });
    } catch (error) {
      // 40970 表示拆组或越界：后端保留待审租约，保持交互态允许调整勾选后重提
      const retryableSelection = isStudio && isRetryableSelectionError(error);
      const permanentConflict =
        !retryableSelection &&
        error instanceof ApiFailure &&
        (error.status === 404 || error.status === 409);
      if (permanentConflict && isStudio) {
        setStaleSubmission(true);
      }
      const message = error instanceof Error && error.message ? error.message : "提交失败，请重试";
      setSubmission({ phase: "error", action, message });
    } finally {
      inFlightRef.current = false;
    }
  }

  function handleCardKeyDown(event: ReactKeyboardEvent<HTMLElement>) {
    if (!isPending || isFrozen || submittingAction !== null || approveBlocked) return;
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      void submit("approve");
    }
  }

  // 终态仅在等待回执或发生异常/冲突时在底部保留反馈条；正常终态缩成顶部单行摘要，详情内保留完整回执
  const showSettledFooter =
    !isPending &&
    isStudio &&
    Boolean(
      studioOutcome &&
      (studioOutcome.tone === "waiting_receipt" ||
        studioOutcome.tone === "danger" ||
        studioOutcome.tone === "warning"),
    );

  const footerKey = !isPending
    ? `settled-${approval.status}-${approval.result ? (approval.result.ok ? "ok" : "err") : "wait"}`
    : submission.phase === "error"
      ? `error-${submission.action}`
      : expired || staleSubmission
        ? "expired"
        : "pending";

  const receiptText = statusMeta.receipt;

  return (
    <section
      className={styles.card}
      data-status={approval.status}
      data-frozen={isFrozen || undefined}
      data-settled={!isPending || undefined}
      aria-labelledby={titleId}
      onKeyDown={handleCardKeyDown}
    >
      <header className={styles.header}>
        <span className={styles.toolWell} data-tone={tag.tone} aria-hidden="true">
          {meta.icon}
        </span>
        <div className={styles.summary}>
          <h4
            id={titleId}
            className={styles.title}
            title={isPending ? meta.title : compactSettledTitle}
          >
            {isPending ? meta.title : compactSettledTitle}
          </h4>
          {tag.tone !== "pending" ? (
            <span
              className={styles.statusTag}
              data-tone={tag.tone}
              title={isFrozen && approval.frozenMessage ? approval.frozenMessage : undefined}
            >
              {tag.label}
            </span>
          ) : (
            <span className={styles.srOnly}>{tag.label}</span>
          )}
        </div>
        {!isPending ? (
          <button
            type="button"
            className={styles.settledToggle}
            aria-expanded={settledExpanded}
            aria-controls={payloadId}
            aria-label={settledExpanded ? "收起审批详情" : "展开审批详情"}
            title={settledExpanded ? "收起详情" : "查看详情"}
            onClick={() => setSettledExpanded((open) => !open)}
          >
            <span className={styles.settledToggleLabel}>{settledExpanded ? "收起" : "详情"}</span>
            <ChevronDown
              size={13}
              strokeWidth={1.75}
              className={styles.dataChevron}
              data-open={settledExpanded || undefined}
              aria-hidden="true"
            />
          </button>
        ) : null}
      </header>

      {isPending && approval.reason ? <p className={styles.reason}>{approval.reason}</p> : null}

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
              {approval.tool === "propose_studio" ? (
                <StudioPreviewPayload
                  preview={preview}
                  unsafe={approval.previewUnsafe}
                  isPending={isPending}
                  approvalStatus={approval.status}
                  result={approval.result}
                  fileName={fileName}
                  canSelectSteps={canSelectSteps}
                  selectedSteps={selectedSteps}
                  acceptedSteps={approval.acceptedSteps}
                  receiptText={receiptText}
                  selectionDisabled={
                    isFrozen || submittingAction !== null || expired || staleSubmission
                  }
                  onToggleStep={handleToggleStep}
                  onSelectAllSteps={handleSelectAllSteps}
                  onClearAllSteps={handleClearAllSteps}
                  onLocatePreview={onLocatePreview}
                />
              ) : (
                <div className={styles.payloadStack}>
                  {!isPending && receiptText ? (
                    <div className={styles.studioReceipt} role="status">
                      <span className={styles.studioReceiptLead}>回执</span>
                      <span>{receiptText}</span>
                    </div>
                  ) : null}
                  {approval.tool === "run_python" ? (
                    <PythonPayload args={approval.arguments} reduced={reduced} />
                  ) : approval.tool === "write_note" ? (
                    <NotePayload args={approval.arguments} />
                  ) : (
                    <GenericPayload args={approval.arguments} />
                  )}
                </div>
              )}
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>

      {isPending || showSettledFooter ? (
        <AutoHeight reduced={reduced} className={styles.footerSlot}>
          <AnimatePresence initial={false} mode="popLayout">
            {!isPending && showSettledFooter && studioOutcome ? (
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
                <div className={styles.studioResultWrap}>
                  <span className={styles.studioResultMain}>
                    {studioOutcome.tone === "waiting_receipt" ? (
                      <span className={styles.btnSpinner} aria-hidden="true" />
                    ) : studioOutcome.tone === "danger" || studioOutcome.tone === "warning" ? (
                      <CircleAlert
                        size={14}
                        strokeWidth={1.8}
                        className={styles.resultIcon}
                        data-tone="danger"
                        aria-hidden="true"
                      />
                    ) : (
                      <Check
                        size={14}
                        strokeWidth={2}
                        className={styles.resultIcon}
                        data-tone="success"
                        aria-hidden="true"
                      />
                    )}
                    <span>{studioOutcome.message}</span>
                  </span>
                  {studioOutcome.canReloadLayer && preview && onReloadStudioLayer ? (
                    <button
                      type="button"
                      className={styles.reloadLayerBtn}
                      onClick={() => onReloadStudioLayer(preview.file_id, preview.kind)}
                    >
                      <RotateCcw size={12} strokeWidth={1.8} aria-hidden="true" />
                      <span>重新载入图层</span>
                    </button>
                  ) : null}
                </div>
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
                  {isStudio && staleSubmission && preview && onReloadStudioLayer ? (
                    <button
                      type="button"
                      className={styles.reloadLayerBtn}
                      onClick={() => onReloadStudioLayer(preview.file_id, preview.kind)}
                    >
                      <RotateCcw size={12} strokeWidth={1.8} aria-hidden="true" />
                      <span>重新载入图层</span>
                    </button>
                  ) : null}
                  <DecisionButton
                    tone="secondary"
                    reduced={reduced}
                    onClick={() => void submit("deny")}
                  >
                    拒绝
                  </DecisionButton>
                  {!approveBlocked ? (
                    <DecisionButton
                      tone="primary"
                      reduced={reduced}
                      onClick={() => void submit(submission.action)}
                    >
                      <RotateCcw size={13} strokeWidth={1.75} aria-hidden="true" />
                      重试
                    </DecisionButton>
                  ) : null}
                </div>
              </motion.div>
            ) : (
              <motion.div
                key={footerKey}
                className={styles.actionsWrap}
                initial={{ opacity: 0, y: reduced ? 0 : 2 }}
                animate={{ opacity: 1, y: 0, transition: reduced ? INSTANT : ENTER_TWEEN }}
                exit={{
                  opacity: 0,
                  pointerEvents: "none",
                  transition: reduced ? INSTANT : EXIT_TWEEN,
                }}
              >
                {isFrozen ? (
                  <p className={styles.frozenNote} role="status">
                    {approval.frozenMessage ??
                      "连接中断，审批已冻结；重新连上并由服务端核验后方可继续操作。"}
                  </p>
                ) : isStudio && (expired || staleSubmission) && studioOutcome ? (
                  <p className={styles.expiredNote} role="status">
                    {studioOutcome.message}
                  </p>
                ) : noStepsSelected ? (
                  <p className={styles.selectionHint} role="status">
                    请至少勾选一项。
                  </p>
                ) : null}
                <div className={styles.actions}>
                  <DecisionButton
                    tone="secondary"
                    loading={submittingAction === "deny"}
                    disabled={isFrozen || submittingAction !== null}
                    reduced={reduced}
                    onClick={() => void submit("deny")}
                  >
                    拒绝
                  </DecisionButton>
                  <DecisionButton
                    tone="primary"
                    loading={submittingAction === "approve"}
                    disabled={isFrozen || submittingAction !== null || approveBlocked}
                    reduced={reduced}
                    countLabel={meta.countLabel}
                    shortcut={approveBlocked ? undefined : "⌘↵"}
                    onClick={() => void submit("approve")}
                  >
                    {meta.approveLabel}
                  </DecisionButton>
                </div>
              </motion.div>
            )}
          </AnimatePresence>
        </AutoHeight>
      ) : null}
    </section>
  );
}
