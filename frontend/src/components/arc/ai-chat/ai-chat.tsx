"use client";

import {
  Children,
  createContext,
  useContext,
  lazy,
  Suspense,
  cloneElement,
  isValidElement,
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ComponentType,
  type CSSProperties,
  type ReactElement,
  type ReactNode,
} from "react";
import { ResumeChat } from "./continuation";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import {
  AnimatePresence,
  animate,
  motion,
  useInView,
  useMotionValue,
  useReducedMotion,
  useTransform,
} from "motion/react";
import {
  Activity,
  AlertCircle,
  ArrowDown,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Database,
  FileText,
  Paperclip,
  Pencil,
  RefreshCw,
  Search,
  Square,
  Settings2,
  SquarePen,
  Timer,
  X,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import { AnswerSources } from "@/shell/sourceContext";
import { EvidenceSpan } from "@/shell/InlineSources";
import { citationText } from "@/shell/citationText";
import { imageDescription } from "@/shell/markdownSource";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import { Tooltip } from "../tooltip/tooltip";
import { DiagramCanvas } from "../diagram-canvas/diagram-canvas";
import { Button } from "../button/button";
import {
  api,
  ApiFailure,
  type NormalizedBox,
  type ResearchContext,
  type RunDetail,
  type RunStatus,
  type SteeringEvent,
  type StreamInvalidEvent,
  type StudioPreview,
  type ToolLocation,
  type TraceEvent,
} from "@/api";
import {
  appendToDraftWithoutOverwrite,
  applySteeringPostFailure,
  applySteeringPostReceipt,
  applySteeringSseEvent,
  beginSteeringSend,
  EMPTY_STEERING_STATE,
  isConfirmedStopStatus,
  reconcileSteeringHistory,
  resolveCancelOutcome,
  resolveSteeringClientId,
  settleSteeringOnRunEnd,
  shouldRestoreDraftOnFailure,
  summarizeSteeringForTimeline,
  validateSteeringSubmit,
  type SteeringEntry,
  type SteeringState,
} from "@/shell/runControl";
import { mergeTrace } from "@/shell/runTrace";
import { ResearchTimeline, UnansweredRuns } from "@/shell/ResearchTimeline";
import { RunArchive } from "@/shell/useRunArchive";
import { SteeringArchive } from "@/shell/useArchivedSteering";
import { TimelineContext, type TimelineController } from "@/shell/TimelineContext";
import { TimelineFloat, type TimelineTurnData } from "@/shell/TimelineFloat";
import {
  applyPublicToolEvent,
  isSameTimelineTarget,
  matchArchivedRun,
  resolveLatestTimelineTarget,
  settlePublicToolCalls,
  type PublicToolCall,
  type TimelineTarget,
} from "@/shell/timelineModel";
import { appendActivityEvent, deriveStopMessage, type ActivityEntry } from "@/shell/activityStream";
import {
  HistoricalSteeringSection,
  HistoricalToolsStrip,
  InlineActivityStream,
} from "@/shell/InlineActivityStream";
import { captureLocalSelectionCrop, revokeCropPreview } from "@/shell/localCropPreview";
import { type AgentApprovalItem } from "@/shell/AgentApprovalCard";
import {
  parseAcceptedStepsReceipt,
  parseStudioPreview,
  stripVisualFromMeta,
  type ReaderBinding,
  type VisualIntentPrompt,
} from "@/shell/readingContext";
import {
  applyDraftPrefix,
  canSendWithModels,
  filterAndSortSlashItems,
  parseSlashTrigger,
  readTurnMeta,
  resolveChatModel,
  resolveSlashKeyAction,
  type SessionDraft,
  type SlashCommandItem,
  type SlashTrigger,
} from "@/shell/chatHubLogic";
import { SlashMenu } from "./SlashMenu";
import styles from "./ai-chat.module.css";

/* ------------------------------------------------------------------ types */

/** Props a model or source mark accepts, so any brand SVG can stand in for the samples. */
export interface ChatMarkProps {
  className?: string;
  style?: CSSProperties;
  title?: string;
  "aria-hidden"?: boolean | "true" | "false";
}

/** An inline SVG mark: the Claude starburst, the OpenAI knot, a Postgres elephant. */
export type ChatMark = ComponentType<ChatMarkProps>;

/** One model in the header menu. */
/** 同一模型下的回答详略。 */
export type ChatEffort = "fast" | "balanced" | "deep";

/** 三档的中文名，菜单与设置页共用。 */
const EFFORT_LABEL: Record<ChatEffort, string> = {
  fast: "简短",
  balanced: "标准",
  deep: "深入",
};

export interface ChatModel {
  /** Stable id passed back to `onModelChange` and forwarded to `respond`. */
  id: string;
  /** Shown next to the mark and read out in the chip's label. */
  name: string;
  /** One short line under the name in the menu, such as the provider. */
  note?: string;
  /** Any SVG component; the chat sizes it and inherits `currentColor`. */
  mark: ChatMark;
  /** Tints a mono mark instead of letting it inherit the text color. */
  color?: string;
}

/** A web source a reply cites, numbered by its position in the list. */
export interface ChatSource {
  title: string;
  url: string;
  snippet?: string;
  mark?: ChatMark;
  color?: string;
}

/** A tool call a reply made: a search, a query, a file read. */
export interface ChatTool {
  id: string;
  /** Past tense label on the settled chip, such as "Searched the web". */
  name: string;
  /** Present tense label while it runs, such as "Searching the web". */
  activeName?: string;
  status: "running" | "done" | "error";
  /** Short result after the name, such as "4 sources" or "40,213,880 rows". */
  summary?: string;
  icon?: "search" | "database" | "code" | "file";
  mark?: ChatMark;
  color?: string;
  /** Search queries, or the statements a query tool ran. */
  input?: string[];
  /** Result of a database or code tool, shown under its input. */
  output?: string;
  sources?: ChatSource[];
}

/** 回答下方的一条引用。组件只管展示，定位与跳转由调用方接在条目上。 */
export interface ChatRef {
  id: string;
  label: string;
  hint?: string;
  /** 定位失败的条目不可点，只留说明 */
  disabled?: boolean;
}

/** A file the person attached to their message. */
export interface ChatAttachment {
  id: string;
  name: string;
  size: number;
  type?: string;
}

export type ChatReplyStatus = "thinking" | "streaming" | "done" | "stopped" | "error";

/** 当前会话的实时执行活跃态，供外层上下文栏与斜杠命令联动展示 */
export interface AiChatActivity {
  busy: boolean;
  waitingApproval: boolean;
  activeTools: number;
  reconnecting?: boolean;
  cancelling?: boolean;
  needsVerify?: boolean;
  /** 当前流式回合实际持有的发问上下文快照（来自对应 TurnVersion.meta），重试与切栏均与真实请求一致 */
  activeMeta?: unknown;
  /** 当前会话是否存在可打开的任务时间线记录 */
  hasTimeline?: boolean;
  /** 当前会话是否存在进行中的运行 */
  timelineRunning?: boolean;
}

/** One message in the conversation, in the shape `respond` receives. */
export interface AiChatMessage {
  id?: string;
  role: "user" | "assistant";
  content: string;
  attachments?: ChatAttachment[];
  /** Model id that wrote an assistant message. */
  model?: string;
  reasoning?: string;
  thoughtFor?: number;
  team?: ResearchContext["team"];
  resumed?: boolean;
  tools?: ChatTool[];
  sources?: ChatSource[];
  /** 回答引用的原文位置 */
  refs?: ChatRef[];
  /** 调用方挂在消息上的上下文，原样随历史交回 respond，重试沿用原值 */
  meta?: unknown;
  status?: ChatReplyStatus;
  error?: string;
}

/** An earlier conversation in the title menu. */
export interface AiChatHistoryItem {
  id: string;
  title: string;
  /** Menu heading it sits under, such as "Today". */
  group?: string;
  messages: AiChatMessage[];
}

/** A prompt offered in the empty state. */
export interface ChatSuggestion {
  label: string;
  prompt?: string;
  icon?: "database" | "timer" | "activity" | "search";
}

/** One event of a reply stream. Text can arrive in any chunk size; the chat paces the reveal. */
export type ChatStreamEvent =
  | TraceEvent
  | SteeringEvent
  | StreamInvalidEvent
  | { type: "run_started"; run_id: string; session_id: string; resumable: boolean }
  | { type: "stream_disconnected"; run_id: string; attempt: number; maxAttempts: number }
  | { type: "stream_reconnected"; run_id: string }
  | {
      type: "approval_reverified";
      approval_id: string;
      call_id: string;
      tool: string;
      arguments: Record<string, unknown>;
      reason: string;
      preview?: unknown;
    }
  | {
      type: "run_stopped";
      run_id: string;
      status: "cancelled" | "paused";
      reason: string | null;
      savedCheckpoint: boolean;
    }
  | {
      type: "run_ended";
      run_id: string;
      status: RunStatus;
      reason: string | null;
    }
  | { type: "saved"; assistantId: string; team?: ResearchContext["team"]; resumed?: boolean }
  | { type: "progress"; call_id: string; message: string }
  | { type: "crop_response" }
  | { type: "reasoning"; delta: string }
  | { type: "reasoning-end"; seconds?: number }
  | { type: "tool"; tool: ChatTool }
  | {
      type: "tool_call";
      call_id: string;
      name: string;
      arguments: Record<string, unknown>;
      summary?: string;
      page_start?: number;
      page_end?: number;
    }
  | {
      type: "tool_result";
      call_id: string;
      name: string;
      ok: boolean;
      summary: string;
      output?: string;
      evidence_ids?: string[];
      locations?: ToolLocation[];
      duration_ms?: number;
      error?: string | null;
    }
  | {
      type: "approval_required";
      approval_id: string;
      call_id: string;
      tool: string;
      arguments: Record<string, unknown>;
      reason: string;
      preview?: unknown;
    }
  | {
      type: "approval_resolved";
      approval_id: string;
      call_id: string;
      tool: string;
      approved: boolean;
      accepted_steps?: number[];
    }
  | { type: "sources"; sources: ChatSource[] }
  | { type: "refs"; refs: ChatRef[] }
  | { type: "text"; delta: string }
  | { type: "error"; message: string };

/** Streams one reply for the messages on screen. */
export type ChatRespond = (
  messages: AiChatMessage[],
  options: { signal: AbortSignal; model: ChatModel; resumeId?: string },
) => AsyncIterable<ChatStreamEvent>;

/** Props for {@link AiChat}. */
export interface AiChatProps {
  /** Streams one reply for the messages on screen. Yield reasoning, reasoning-end, tool, sources and text events; the reply ends when the iterable finishes. Throw or yield an error event to fail it with a Retry. Stop aborts the signal. Without it the chat answers with scripted, simulated replies. */
  respond?: ChatRespond;
  /** Models in the header menu. Defaults to Claude Opus 5.5, Claude Sonnet 5.5, GPT-6.1 Sol, Gemini 4 Argon and Mistral Large 4. */
  models?: ChatModel[];
  /** Id of the model selected first. Defaults to the first model. */
  defaultModel?: string;
  selectedModel?: string;
  /** The open conversation, alternating user and assistant messages. A trailing user message is answered when the card first scrolls into view. */
  initialMessages?: AiChatMessage[];
  /** Title of the open conversation. Defaults to one taken from its first message. */
  title?: string;
  /** Earlier conversations in the title menu. Each opens settled at its latest message and keeps its own scroll position. */
  history?: AiChatHistoryItem[];
  /** Up to three prompts in the empty state. Defaults to the sample database, backfill and replica prompts. */
  suggestions?: ChatSuggestion[];
  /** Heading of the empty state. Defaults to "What are we working on?". */
  greeting?: string;
  /** Composer placeholder. Defaults to "Ask anything". */
  placeholder?: string;
  /** Plays a two turn scripted conversation once the card is in view. Defaults to true only without respond and initialMessages. Typing, sending or switching chats stops it. */
  autoPlay?: boolean;
  /** Called when a reply is rated or the rating is cleared. Without it the preview records the rating locally and announces it as simulated. */
  onFeedback?: (message: AiChatMessage, value: "up" | "down" | null) => void;
  /** Called when a model is picked. New replies use it; earlier replies keep the mark of the model that wrote them. */
  onModelChange?: (model: ChatModel) => void;
  /** Called by the New chat button and menu item. */
  onNewChat?: () => void;
  /** 默认回答详略。 */
  defaultEffort?: ChatEffort;
  /** 设置页和输入栏共用同一份真实模型预算偏好，独立使用时由组件维护。 */
  preferences?: { effort: ChatEffort };
  onPrefsChange?: (prefs: { effort: ChatEffort }) => void;
  /** 打开模型设置。给了才在标题栏右侧出齿轮 */
  onOpenSettings?: () => void;
  /** 从历史菜单里选了另一个会话。给了才由调用方去拉那一份消息 */
  onSelectChat?: (id: string) => void;
  /** 渲染回答下方的引用条目。条目由调用方生成，点击也由调用方处理 */
  renderRefs?: (refs: ChatRef[]) => ReactNode;
  /** 提交研究 Agent 高风险工具的人工审批裁决 */
  onApprovalDecision?: (
    approvalId: string,
    approved: boolean,
    acceptedSteps?: number[],
  ) => Promise<void>;
  /** 实时汇报当前会话的流式、工具执行与等待审批状态，供外层范围与模式栏联动 */
  onActivityChange?: (activity: AiChatActivity) => void;
  /** 新提问创建时取一份上下文，随回合保存，重试沿用，不跟随当前页面变化 */
  captureMeta?: () => unknown;
  /** 断点只传给这次生成。编辑或重新提问时不复用已经消耗掉的进度编号。 */
  pausedContent?: ReactNode;
  /** 当前会话的 id。与历史项同 id 时，从菜单点回原会话不会重开成空会话 */
  chatId?: string;
  /** 输入区底部范围切换插槽（一步切换当前论文 / 全项目） */
  composerScope?: ReactNode;
  /** 输入区顶部轻量状态条插槽（仅在非默认模式或协作核对开启时渲染） */
  composerBanner?: ReactNode;
  /** 斜杠菜单可用命令与项目 Skill 列表 */
  slashItems?: SlashCommandItem[];
  /** 选中斜杠命令或项目 Skill 后的处理，仅修改状态/草稿或打开真实面板，不自动发送 */
  onSlashSelect?: (
    item: SlashCommandItem,
    context: { value: string; trigger: SlashTrigger | null },
  ) => { nextValue: string; nextCaret?: number; keepFocus?: boolean } | void;
  /** 斜杠菜单开关变化回调，便于按需刷新项目 Skill */
  onSlashMenuOpenChange?: (open: boolean) => void;
  /** 注册输入框焦点归还函数，供外层弹窗关闭后安全回到同一输入框 */
  onRegisterComposerFocus?: (focus: (() => void) | null) => void;
  /** 注册 /timeline 快捷打开函数，按本会话最近有效记录打开独立时间线浮窗 */
  onRegisterTimelineOpener?: (opener: (() => boolean) | null) => void;
  /** 从阅读/批注次级入口起草一句话（写入可编辑草稿，绝不自动代发） */
  draftRequest?: { seq: number; text: string } | null;
  /** propose_studio 经 tool_result.ok 证实写入后通知阅读区立即重载图层 */
  onStudioApplied?: (preview: StudioPreview, acceptedSteps?: number[]) => void;
  /** 点击预演步骤里的页码/区域定位回论文位置 */
  onLocatePreview?: (target: {
    fileId: string;
    kind: "notes" | "draft";
    page: number | null;
    box?: NormalizedBox | null;
  }) => void;
  /** 冲突后点击重新载入对应图层 */
  onReloadStudioLayer?: (fileId: string, kind: "notes" | "draft") => void;
  /** 按 fileId 解析展示文件名（供预演卡头部显示） */
  resolveFileName?: (fileId: string) => string | undefined;
  /** 当前是否开启了单轮局部读图授权（开启时不暗中把读图授权转为纯文本追加） */
  hasVisualConsent?: boolean;
  /** 同一选区二次请求局部图但未授权时返回非阻塞授权入口提示 */
  evaluateVisualPrompt?: (draftText: string) => VisualIntentPrompt | null;
  /** 点击授权提示条中的“允许本次读图”时触发单轮读图授权 */
  onAuthorizeVisualOnce?: () => void;
  /** 续接失效或停止未确认时，只读核对并刷新服务端真实持久历史（绝不重发提问） */
  onVerifySession?: (sessionId: string) => Promise<void> | void;
  /** Class on the root. Set `--chat-height` to fit a smaller area and `--chat-column` for the width of the conversation column. */
  className?: string;
}

interface ThreadReply {
  id: string;
  model: string;
  status: ChatReplyStatus;
  text: string;
  shown: number;
  streamDone: boolean;
  /** 停止请求在途标记，等待服务端确认终态 */
  stopping?: boolean;
  /** 服务端确认的运行号与归属会话 */
  runId?: string;
  runSessionId?: string;
  resumable?: boolean;
  /** 实时续流连接状态 */
  connectionState?: "live" | "reconnecting" | "invalid";
  reconnectAttempt?: number;
  /** 续接边界失效或需人工核对的明确说明 */
  verifyNotice?: { reason: string; status: string; message: string; checking?: boolean };
  /** 取消请求与服务端确认状态 */
  cancelState?: "idle" | "cancelling" | "confirmed" | "failed" | "settling" | "unconfirmed";
  cancelMessage?: string;
  stopSavedCheckpoint?: boolean;
  /** 本轮运行中纠偏记录（严格按 runId 与 sequence 隔离） */
  steering: SteeringState;
  /** 本轮事件时间顺序锚点（仅内存单源引用，不重复复制工具/审批/追加状态，绝不拼入正式答案） */
  activity: ActivityEntry[];
  /** 仅当轮获得读图授权且收到 crop_response 时持有的短驻内存局部选区 Blob URL，用完立即释放 */
  cropPreviewUrl?: string;
  tools: ChatTool[];
  assistantId?: string;
  team?: ResearchContext["team"];
  resumed?: boolean;
  trace?: RunDetail;
  /** 公开脱敏工具进展（与审批受限预演严格分离） */
  publicTools: PublicToolCall[];
  /** 本轮产生的人工审批卡片列表（仅留在对话流内供核对操作） */
  approvals: AgentApprovalItem[];
  sources: ChatSource[];
  /** 这条回答引用的原文位置 */
  refs: ChatRef[];
  feedback: "up" | "down" | null;
  error?: string;
  /** Offsets where a reveal chunk starts, so only new text animates in. */
  marks?: number[];
}

interface TurnVersion {
  id: string;
  prompt: string;
  attachments?: ChatAttachment[];
  /** 提问时的上下文，重试与编辑沿用 */
  meta?: unknown;
  reply: ThreadReply;
  next: string | null;
}

interface TurnRecord {
  id: string;
  versions: TurnVersion[];
  active: number;
}

interface Thread {
  root: string | null;
  turns: Record<string, TurnRecord>;
}

interface Chat {
  id: string;
  title: string;
  group: string;
  thread: Thread;
}

interface ActiveStream {
  controller: AbortController;
  chatId: string;
  turnId: string;
  versionId: string;
  started: number;
}

interface ChatActions {
  retry: (turnId: string) => void;
  edit: (turnId: string, prompt: string) => void;
  retryInPlace: (turnId: string, versionId: string) => void;
  select: (turnId: string, index: number) => void;
  feedback: (turnId: string, versionId: string, value: "up" | "down") => void;
  decideApproval: (
    turnId: string,
    versionId: string,
    approvalId: string,
    approved: boolean,
    acceptedSteps?: number[],
  ) => Promise<void>;
  retrySteering: (turnId: string, versionId: string, entry: SteeringEntry) => void;
  refillDraft: (text: string) => void;
  verifyRun: (turnId: string, versionId: string) => void;
  retryStop: () => void;
  copied: (ok: boolean) => void;
}

/* ---------------------------------------------------------------- helpers */

const ENTER = [0.22, 1, 0.36, 1] as const;
const RESIZE = { type: "spring", visualDuration: 0.26, bounce: 0 } as const;

const cx = (...parts: Array<string | false | null | undefined>) => parts.filter(Boolean).join(" ");

const subscribeHydration = () => () => {};
const clientSnapshot = () => true;
const serverSnapshot = () => false;

/** Reduced motion only applies once the page is hydrated, so the first paint matches the server. */
function useReduced(): boolean {
  const hydrated = useSyncExternalStore(subscribeHydration, clientSnapshot, serverSnapshot);
  const prefersReduced = useReducedMotion();
  return Boolean(hydrated && prefersReduced);
}

const sleep = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    if (signal.aborted) return resolve();
    const timer = setTimeout(done, ms);
    function done() {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    }
    signal.addEventListener("abort", done, { once: true });
  });

/** Greedy word-safe chunker, so a paced reveal never cuts a word in half. */
function chunkText(text: string, size: number): string[] {
  const out: string[] = [];
  let index = 0;
  while (index < text.length) {
    let end = Math.min(text.length, index + size);
    const space = text.indexOf(" ", end);
    end = space === -1 || space - end > 12 ? end : space + 1;
    out.push(text.slice(index, end));
    index = end;
  }
  return out;
}

/* ------------------------------------------------------------- primitives */

interface SwapProps {
  swapKey: string;
  children: ReactNode;
  reduced: boolean;
  className?: string;
}

/** Swaps its label with one crossfade while the box follows the measured width on a spring with no bounce. */
function Swap({ swapKey, children, reduced, className }: SwapProps) {
  const ref = useRef<HTMLSpanElement>(null);
  const rest = useRef(0);
  const lastKey = useRef(swapKey);

  useLayoutEffect(() => {
    const node = ref.current;
    if (!node || lastKey.current === swapKey) return;
    lastKey.current = swapKey;
    const from = node.style.width ? node.getBoundingClientRect().width : rest.current;
    node.style.width = "";
    const to = node.getBoundingClientRect().width;
    if (reduced || !from || Math.abs(from - to) < 1) return;
    const controls = animate(
      node,
      { width: [from, to] },
      {
        ...RESIZE,
        onComplete: () => {
          node.style.width = "";
        },
      },
    );
    return () => controls.stop();
  }, [swapKey, reduced]);

  // A width the page sets on its own (a late font, a parent reflow) becomes the next rest width.
  useEffect(() => {
    const node = ref.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (!node.style.width) rest.current = node.getBoundingClientRect().width;
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  return (
    <span ref={ref} className={cx(styles.swap, className)}>
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.span
          key={swapKey}
          className={styles.swapItem}
          initial={reduced ? { opacity: 0 } : { opacity: 0, y: 2 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{
            opacity: 0,
            transition: { duration: reduced ? 0 : 0.1, ease: [...ENTER] },
          }}
          transition={{ duration: reduced ? 0 : 0.16, ease: [...ENTER] }}
        >
          {children}
        </motion.span>
      </AnimatePresence>
    </span>
  );
}

/** Crossfades one icon for another in place, without touching the layout. */
function IconSwap({ swapKey, children, reduced, className }: SwapProps) {
  return (
    <span className={cx(styles.iconCell, className)} aria-hidden="true">
      <AnimatePresence initial={false}>
        <motion.span
          key={swapKey}
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0, transition: { duration: reduced ? 0 : 0.1 } }}
          transition={{ duration: reduced ? 0 : 0.16, ease: [...ENTER] }}
        >
          {children}
        </motion.span>
      </AnimatePresence>
    </span>
  );
}

/** Glides a block to its new height when its key changes, so a new version or the editor never snaps. */
function useHeightFlip(ref: React.RefObject<HTMLElement | null>, key: string, reduced: boolean) {
  const rest = useRef(0);
  const lastKey = useRef(key);

  useEffect(() => {
    const node = ref.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (!node.style.height) rest.current = node.getBoundingClientRect().height;
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [ref]);

  useLayoutEffect(() => {
    const node = ref.current;
    if (!node || lastKey.current === key) return;
    lastKey.current = key;
    const from = node.style.height ? node.getBoundingClientRect().height : rest.current;
    node.style.height = "";
    const to = node.getBoundingClientRect().height;
    if (reduced || !from || Math.abs(from - to) < 2) return;
    node.style.overflow = "clip";
    const controls = animate(
      node,
      { height: [from, to] },
      {
        ...RESIZE,
        onComplete: () => {
          node.style.height = "";
          node.style.overflow = "";
        },
      },
    );
    return () => controls.stop();
  }, [key, reduced, ref]);
}

/* ------------------------------------------------------------------ marks */

function ClaudeMark({ title = "Claude", ...rest }: ChatMarkProps) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" role="img" aria-label={title} {...rest}>
      <path d="m4.7144 15.9555 4.7174-2.6471.079-.2307-.079-.1275h-.2307l-.7893-.0486-2.6956-.0729-2.3375-.0971-2.2646-.1214-.5707-.1215-.5343-.7042.0546-.3522.4797-.3218.686.0608 1.5179.1032 2.2767.1578 1.6514.0972 2.4468.255h.3886l.0546-.1579-.1336-.0971-.1032-.0972L6.973 9.8356l-2.55-1.6879-1.3356-.9714-.7225-.4918-.3643-.4614-.1578-1.0078.6557-.7225.8803.0607.2246.0607.8925.686 1.9064 1.4754 2.4893 1.8336.3643.3035.1457-.1032.0182-.0728-.164-.2733-1.3539-2.4467-1.445-2.4893-.6435-1.032-.17-.6194c-.0607-.255-.1032-.4674-.1032-.7285L6.287.1335 6.6997 0l.9957.1336.419.3642.6192 1.4147 1.0018 2.2282 1.5543 3.0296.4553.8985.2429.8318.091.255h.1579v-.1457l.1275-1.706.2368-2.0947.2307-2.6957.0789-.7589.3764-.9107.7468-.4918.5828.2793.4797.686-.0668.4433-.2853 1.8517-.5586 2.9021-.3643 1.9429h.2125l.2429-.2429.9835-1.3053 1.6514-2.0643.7286-.8196.85-.9046.5464-.4311h1.0321l.759 1.1293-.34 1.1657-1.0625 1.3478-.8804 1.1414-1.2628 1.7-.7893 1.36.0729.1093.1882-.0183 2.8535-.607 1.5421-.2794 1.8396-.3157.8318.3886.091.3946-.3278.8075-1.967.4857-2.3072.4614-3.4364.8136-.0425.0304.0486.0607 1.5482.1457.6618.0364h1.621l3.0175.2247.7892.522.4736.6376-.079.4857-1.2142.6193-1.6393-.3886-3.825-.9107-1.3113-.3279h-.1822v.1093l1.0929 1.0686 2.0035 1.8092 2.5075 2.3314.1275.5768-.3218.4554-.34-.0486-2.2039-1.6575-.85-.7468-1.9246-1.621h-.1275v.17l.4432.6496 2.3436 3.5214.1214 1.0807-.17.3521-.6071.2125-.6679-.1214-1.3721-1.9246L14.38 17.959l-1.1414-1.9428-.1397.079-.674 7.2552-.3156.3703-.7286.2793-.6071-.4614-.3218-.7468.3218-1.4753.3886-1.9246.3157-1.53.2853-1.9004.17-.6314-.0121-.0425-.1397.0182-1.4328 1.9672-2.1796 2.9446-1.7243 1.8456-.4128.164-.7164-.3704.0667-.6618.4008-.5889 2.386-3.0357 1.4389-1.882.929-1.0868-.0062-.1579h-.0546l-6.3385 4.1164-1.1293.1457-.4857-.4554.0608-.7467.2307-.2429 1.9064-1.3114Z" />
    </svg>
  );
}

function OpenAIMark({ title = "OpenAI", ...rest }: ChatMarkProps) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" role="img" aria-label={title} {...rest}>
      <path d="M22.2819 9.8211a5.9847 5.9847 0 0 0-.5157-4.9108 6.0462 6.0462 0 0 0-6.5098-2.9A6.0651 6.0651 0 0 0 4.9807 4.1818a5.9847 5.9847 0 0 0-3.9977 2.9 6.0462 6.0462 0 0 0 .7427 7.0966 5.98 5.98 0 0 0 .511 4.9107 6.051 6.051 0 0 0 6.5146 2.9001A5.9847 5.9847 0 0 0 13.2599 24a6.0557 6.0557 0 0 0 5.7718-4.2058 5.9894 5.9894 0 0 0 3.9977-2.9001 6.0557 6.0557 0 0 0-.7475-7.0729zm-9.022 12.6081a4.4755 4.4755 0 0 1-2.8764-1.0408l.1419-.0804 4.7783-2.7582a.7948.7948 0 0 0 .3927-.6813v-6.7369l2.02 1.1686a.071.071 0 0 1 .038.052v5.5826a4.504 4.504 0 0 1-4.4945 4.4944zm-9.6607-4.1254a4.4708 4.4708 0 0 1-.5346-3.0137l.142.0852 4.783 2.7582a.7712.7712 0 0 0 .7806 0l5.8428-3.3685v2.3324a.0804.0804 0 0 1-.0332.0615L9.74 19.9502a4.4992 4.4992 0 0 1-6.1408-1.6464zM2.3408 7.8956a4.485 4.485 0 0 1 2.3655-1.9728V11.6a.7664.7664 0 0 0 .3879.6765l5.8144 3.3543-2.0201 1.1685a.0757.0757 0 0 1-.071 0l-4.8303-2.7865A4.504 4.504 0 0 1 2.3408 7.872zm16.5963 3.8558L13.1038 8.364 15.1192 7.2a.0757.0757 0 0 1 .071 0l4.8303 2.7913a4.4944 4.4944 0 0 1-.6765 8.1042v-5.6772a.79.79 0 0 0-.407-.667zm2.0107-3.0231l-.142-.0852-4.7735-2.7818a.7759.7759 0 0 0-.7854 0L9.409 9.2297V6.8974a.0662.0662 0 0 1 .0284-.0615l4.8303-2.7866a4.4992 4.4992 0 0 1 6.6802 4.66zM8.3065 12.863l-2.02-1.1638a.0804.0804 0 0 1-.038-.0567V6.0742a4.4992 4.4992 0 0 1 7.3757-3.4537l-.142.0805L8.704 5.459a.7948.7948 0 0 0-.3927.6813zm1.0976-2.3654l2.602-1.4998 2.6069 1.4998v2.9994l-2.5974 1.4997-2.6067-1.4997Z" />
    </svg>
  );
}

function GeminiMark({ title = "Gemini", ...rest }: ChatMarkProps) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  return (
    <svg viewBox="0 0 24 24" role="img" aria-label={title} {...rest}>
      <path
        d="M20.616 10.835a14.147 14.147 0 01-4.45-3.001 14.111 14.111 0 01-3.678-6.452.503.503 0 00-.975 0 14.134 14.134 0 01-3.679 6.452 14.155 14.155 0 01-4.45 3.001c-.65.28-1.318.505-2.002.678a.502.502 0 000 .975c.684.172 1.35.397 2.002.677a14.147 14.147 0 014.45 3.001 14.112 14.112 0 013.679 6.453.502.502 0 00.975 0c.172-.685.397-1.351.677-2.003a14.145 14.145 0 013.001-4.45 14.113 14.113 0 016.453-3.678.503.503 0 000-.975 13.245 13.245 0 01-2.003-.678z"
        fill="#3186FF"
      />
      <path
        d="M20.616 10.835a14.147 14.147 0 01-4.45-3.001 14.111 14.111 0 01-3.678-6.452.503.503 0 00-.975 0 14.134 14.134 0 01-3.679 6.452 14.155 14.155 0 01-4.45 3.001c-.65.28-1.318.505-2.002.678a.502.502 0 000 .975c.684.172 1.35.397 2.002.677a14.147 14.147 0 014.45 3.001 14.112 14.112 0 013.679 6.453.502.502 0 00.975 0c.172-.685.397-1.351.677-2.003a14.145 14.145 0 013.001-4.45 14.113 14.113 0 016.453-3.678.503.503 0 000-.975 13.245 13.245 0 01-2.003-.678z"
        fill={`url(#lobe-icons-gemini-0-${uid})`}
      />
      <path
        d="M20.616 10.835a14.147 14.147 0 01-4.45-3.001 14.111 14.111 0 01-3.678-6.452.503.503 0 00-.975 0 14.134 14.134 0 01-3.679 6.452 14.155 14.155 0 01-4.45 3.001c-.65.28-1.318.505-2.002.678a.502.502 0 000 .975c.684.172 1.35.397 2.002.677a14.147 14.147 0 014.45 3.001 14.112 14.112 0 013.679 6.453.502.502 0 00.975 0c.172-.685.397-1.351.677-2.003a14.145 14.145 0 013.001-4.45 14.113 14.113 0 016.453-3.678.503.503 0 000-.975 13.245 13.245 0 01-2.003-.678z"
        fill={`url(#lobe-icons-gemini-1-${uid})`}
      />
      <path
        d="M20.616 10.835a14.147 14.147 0 01-4.45-3.001 14.111 14.111 0 01-3.678-6.452.503.503 0 00-.975 0 14.134 14.134 0 01-3.679 6.452 14.155 14.155 0 01-4.45 3.001c-.65.28-1.318.505-2.002.678a.502.502 0 000 .975c.684.172 1.35.397 2.002.677a14.147 14.147 0 014.45 3.001 14.112 14.112 0 013.679 6.453.502.502 0 00.975 0c.172-.685.397-1.351.677-2.003a14.145 14.145 0 013.001-4.45 14.113 14.113 0 016.453-3.678.503.503 0 000-.975 13.245 13.245 0 01-2.003-.678z"
        fill={`url(#lobe-icons-gemini-2-${uid})`}
      />
      <defs>
        <linearGradient
          gradientUnits="userSpaceOnUse"
          id={`lobe-icons-gemini-0-${uid}`}
          x1="7"
          x2="11"
          y1="15.5"
          y2="12"
        >
          <stop stopColor="#08B962" />
          <stop offset="1" stopColor="#08B962" stopOpacity="0" />
        </linearGradient>
        <linearGradient
          gradientUnits="userSpaceOnUse"
          id={`lobe-icons-gemini-1-${uid}`}
          x1="8"
          x2="11.5"
          y1="5.5"
          y2="11"
        >
          <stop stopColor="#F94543" />
          <stop offset="1" stopColor="#F94543" stopOpacity="0" />
        </linearGradient>
        <linearGradient
          gradientUnits="userSpaceOnUse"
          id={`lobe-icons-gemini-2-${uid}`}
          x1="3.5"
          x2="17.5"
          y1="13.5"
          y2="12"
        >
          <stop stopColor="#FABC12" />
          <stop offset=".46" stopColor="#FABC12" stopOpacity="0" />
        </linearGradient>
      </defs>
    </svg>
  );
}

function MistralMark({ title = "Mistral AI", ...rest }: ChatMarkProps) {
  return (
    <svg viewBox="0 0 24 24" role="img" aria-label={title} {...rest}>
      <path d="M3.428 3.4h3.429v3.428H3.428V3.4zm13.714 0h3.43v3.428h-3.43V3.4z" fill="gold" />
      <path
        d="M3.428 6.828h6.857v3.429H3.429V6.828zm10.286 0h6.857v3.429h-6.857V6.828z"
        fill="#FFAF00"
      />
      <path d="M3.428 10.258h17.144v3.428H3.428v-3.428z" fill="#FF8205" />
      <path
        d="M3.428 13.686h3.429v3.428H3.428v-3.428zm6.858 0h3.429v3.428h-3.429v-3.428zm6.856 0h3.43v3.428h-3.43v-3.428z"
        fill="#FA500F"
      />
      <path d="M0 17.114h10.286v3.429H0v-3.429zm13.714 0H24v3.429H13.714v-3.429z" fill="#E10500" />
    </svg>
  );
}

function PostgresMark({ title = "PostgreSQL", ...rest }: ChatMarkProps) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" role="img" aria-label={title} {...rest}>
      <path d="M23.5594 14.7228a.5269.5269 0 0 0-.0563-.1191c-.139-.2632-.4768-.3418-1.0074-.2321-1.6533.3411-2.2935.1312-2.5256-.0191 1.342-2.0482 2.445-4.522 3.0411-6.8297.2714-1.0507.7982-3.5237.1222-4.7316a1.5641 1.5641 0 0 0-.1509-.235C21.6931.9086 19.8007.0248 17.5099.0005c-1.4947-.0158-2.7705.3461-3.1161.4794a9.449 9.449 0 0 0-.5159-.0816 8.044 8.044 0 0 0-1.3114-.1278c-1.1822-.0184-2.2038.2642-3.0498.8406-.8573-.3211-4.7888-1.645-7.2219.0788C.9359 2.1526.3086 3.8733.4302 6.3043c.0409.818.5069 3.334 1.2423 5.7436.4598 1.5065.9387 2.7019 1.4334 3.582.553.9942 1.1259 1.5933 1.7143 1.7895.4474.1491 1.1327.1441 1.8581-.7279.8012-.9635 1.5903-1.8258 1.9446-2.2069.4351.2355.9064.3625 1.39.3772a.0569.0569 0 0 0 .0004.0041 11.0312 11.0312 0 0 0-.2472.3054c-.3389.4302-.4094.5197-1.5002.7443-.3102.064-1.1344.2339-1.1464.8115-.0025.1224.0329.2309.0919.3268.2269.4231.9216.6097 1.015.6331 1.3345.3335 2.5044.092 3.3714-.6787-.017 2.231.0775 4.4174.3454 5.0874.2212.5529.7618 1.9045 2.4692 1.9043.2505 0 .5263-.0291.8296-.0941 1.7819-.3821 2.5557-1.1696 2.855-2.9059.1503-.8707.4016-2.8753.5388-4.1012.0169-.0703.0357-.1207.057-.1362.0007-.0005.0697-.0471.4272.0307a.3673.3673 0 0 0 .0443.0068l.2539.0223.0149.001c.8468.0384 1.9114-.1426 2.5312-.4308.6438-.2988 1.8057-1.0323 1.5951-1.6698zM2.371 11.8765c-.7435-2.4358-1.1779-4.8851-1.2123-5.5719-.1086-2.1714.4171-3.6829 1.5623-4.4927 1.8367-1.2986 4.8398-.5408 6.108-.13-.0032.0032-.0066.0061-.0098.0094-2.0238 2.044-1.9758 5.536-1.9708 5.7495-.0002.0823.0066.1989.0162.3593.0348.5873.0996 1.6804-.0735 2.9184-.1609 1.1504.1937 2.2764.9728 3.0892.0806.0841.1648.1631.2518.2374-.3468.3714-1.1004 1.1926-1.9025 2.1576-.5677.6825-.9597.5517-1.0886.5087-.3919-.1307-.813-.5871-1.2381-1.3223-.4796-.839-.9635-2.0317-1.4155-3.5126zm6.0072 5.0871c-.1711-.0428-.3271-.1132-.4322-.1772.0889-.0394.2374-.0902.4833-.1409 1.2833-.2641 1.4815-.4506 1.9143-1.0002.0992-.126.2116-.2687.3673-.4426a.3549.3549 0 0 0 .0737-.1298c.1708-.1513.2724-.1099.4369-.0417.156.0646.3078.26.3695.4752.0291.1016.0619.2945-.0452.4444-.9043 1.2658-2.2216 1.2494-3.1676 1.0128zm2.094-3.988-.0525.141c-.133.3566-.2567.6881-.3334 1.003-.6674-.0021-1.3168-.2872-1.8105-.8024-.6279-.6551-.9131-1.5664-.7825-2.5004.1828-1.3079.1153-2.4468.079-3.0586-.005-.0857-.0095-.1607-.0122-.2199.2957-.2621 1.6659-.9962 2.6429-.7724.4459.1022.7176.4057.8305.928.5846 2.7038.0774 3.8307-.3302 4.7363-.084.1866-.1633.3629-.2311.5454zm7.3637 4.5725c-.0169.1768-.0358.376-.0618.5959l-.146.4383a.3547.3547 0 0 0-.0182.1077c-.0059.4747-.054.6489-.115.8693-.0634.2292-.1353.4891-.1794 1.0575-.11 1.4143-.8782 2.2267-2.4172 2.5565-1.5155.3251-1.7843-.4968-2.0212-1.2217a6.5824 6.5824 0 0 0-.0769-.2266c-.2154-.5858-.1911-1.4119-.1574-2.5551.0165-.5612-.0249-1.9013-.3302-2.6462.0044-.2932.0106-.5909.019-.8918a.3529.3529 0 0 0-.0153-.1126 1.4927 1.4927 0 0 0-.0439-.208c-.1226-.4283-.4213-.7866-.7797-.9351-.1424-.059-.4038-.1672-.7178-.0869.067-.276.1831-.5875.309-.9249l.0529-.142c.0595-.16.134-.3257.213-.5012.4265-.9476 1.0106-2.2453.3766-5.1772-.2374-1.0981-1.0304-1.6343-2.2324-1.5098-.7207.0746-1.3799.3654-1.7088.5321a5.6716 5.6716 0 0 0-.1958.1041c.0918-1.1064.4386-3.1741 1.7357-4.4823a4.0306 4.0306 0 0 1 .3033-.276.3532.3532 0 0 0 .1447-.0644c.7524-.5706 1.6945-.8506 2.802-.8325.4091.0067.8017.0339 1.1742.081 1.939.3544 3.2439 1.4468 4.0359 2.3827.8143.9623 1.2552 1.9315 1.4312 2.4543-1.3232-.1346-2.2234.1268-2.6797.779-.9926 1.4189.543 4.1729 1.2811 5.4964.1353.2426.2522.4522.2889.5413.2403.5825.5515.9713.7787 1.2552.0696.087.1372.1714.1885.245-.4008.1155-1.1208.3825-1.0552 1.717-.0123.1563-.0423.4469-.0834.8148-.0461.2077-.0702.4603-.0994.7662zm.8905-1.6211c-.0405-.8316.2691-.9185.5967-1.0105a2.8566 2.8566 0 0 0 .135-.0406 1.202 1.202 0 0 0 .1342.103c.5703.3765 1.5823.4213 3.0068.1344-.2016.1769-.5189.3994-.9533.6011-.4098.1903-1.0957.333-1.7473.3636-.7197.0336-1.0859-.0807-1.1721-.151zm.5695-9.2712c-.0059.3508-.0542.6692-.1054 1.0017-.055.3576-.112.7274-.1264 1.1762-.0142.4368.0404.8909.0932 1.3301.1066.887.216 1.8003-.2075 2.7014a3.5272 3.5272 0 0 1-.1876-.3856c-.0527-.1276-.1669-.3326-.3251-.6162-.6156-1.1041-2.0574-3.6896-1.3193-4.7446.3795-.5427 1.3408-.5661 2.1781-.463zm.2284 7.0137a12.3762 12.3762 0 0 0-.0853-.1074l-.0355-.0444c.7262-1.1995.5842-2.3862.4578-3.4385-.0519-.4318-.1009-.8396-.0885-1.2226.0129-.4061.0666-.7543.1185-1.0911.0639-.415.1288-.8443.1109-1.3505.0134-.0531.0188-.1158.0118-.1902-.0457-.4855-.5999-1.938-1.7294-3.253-.6076-.7073-1.4896-1.4972-2.6889-2.0395.5251-.1066 1.2328-.2035 2.0244-.1859 2.0515.0456 3.6746.8135 4.8242 2.2824a.908.908 0 0 1 .0667.1002c.7231 1.3556-.2762 6.2751-2.9867 10.5405zm-8.8166-6.1162c-.025.1794-.3089.4225-.6211.4225a.5821.5821 0 0 1-.0809-.0056c-.1873-.026-.3765-.144-.5059-.3156-.0458-.0605-.1203-.178-.1055-.2844.0055-.0401.0261-.0985.0925-.1488.1182-.0894.3518-.1226.6096-.0867.3163.0441.6426.1938.6113.4186zm7.9305-.4114c.0111.0792-.049.201-.1531.3102-.0683.0717-.212.1961-.4079.2232a.5456.5456 0 0 1-.075.0052c-.2935 0-.5414-.2344-.5607-.3717-.024-.1765.2641-.3106.5611-.352.297-.0414.6111.0088.6356.1851z" />
    </svg>
  );
}

function GitHubMark({ title = "GitHub", ...rest }: ChatMarkProps) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" role="img" aria-label={title} {...rest}>
      <path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12" />
    </svg>
  );
}

function UnconfiguredMark({ title = "模型", ...rest }: ChatMarkProps) {
  return (
    <svg viewBox="0 0 24 24" fill="none" role="img" aria-label={title} {...rest}>
      <rect x="3" y="3" width="18" height="18" rx="5" stroke="currentColor" strokeWidth="1.75" />
      <circle cx="12" cy="12" r="2.25" fill="currentColor" />
    </svg>
  );
}

function makeFallbackModel(id: string): ChatModel {
  const trimmed = id.trim();
  return { id: trimmed, name: trimmed || "未配置模型", mark: UnconfiguredMark };
}

function ModelMark({ model, className }: { model: ChatModel; className?: string }) {
  const Mark = model.mark;
  return (
    <Mark
      className={cx(styles.mark, className)}
      style={model.color ? { color: model.color } : undefined}
      aria-hidden="true"
      title=""
    />
  );
}

/* ------------------------------------------------------------------ chips */

function ModelPicker({
  models,
  value,
  onChange,
  reduced,
  effort,
  onEffortPick,
  compact,
}: {
  models: ChatModel[];
  value: ChatModel;
  onChange: (id: string) => void;
  reduced: boolean;
  effort?: ChatEffort;
  onEffortPick?: (effort: ChatEffort) => void;
  compact?: boolean;
}) {
  const label = effort ? `${value.name} · 回答${EFFORT_LABEL[effort]}` : value.name;
  return (
    <DropdownMenu.Root modal={false}>
      <Tooltip content={label}>
        <DropdownMenu.Trigger
          className={styles.modelChip}
          data-compact={compact || undefined}
          aria-label={
            effort ? `模型：${value.name}，回答${EFFORT_LABEL[effort]}` : `模型：${value.name}`
          }
        >
          <Swap swapKey={value.id} reduced={reduced} className={styles.modelSwap}>
            <ModelMark model={value} />
            <span className={styles.modelName}>{value.name}</span>
            {effort ? <span className={styles.chipEffort}>{EFFORT_LABEL[effort]}</span> : null}
          </Swap>
          <ChevronDown
            className={styles.chipChevron}
            size={14}
            strokeWidth={1.75}
            aria-hidden="true"
          />
        </DropdownMenu.Trigger>
      </Tooltip>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          className={styles.menu}
          align="end"
          sideOffset={6}
          collisionPadding={12}
          loop
        >
          {effort && onEffortPick ? (
            <>
              <DropdownMenu.Label className={styles.menuLabel}>回答详略</DropdownMenu.Label>
              <DropdownMenu.RadioGroup
                value={effort}
                onValueChange={(next) => onEffortPick(next as ChatEffort)}
              >
                {(Object.keys(EFFORT_LABEL) as ChatEffort[]).map((key) => (
                  <DropdownMenu.RadioItem key={key} value={key} className={styles.menuItem}>
                    <span className={styles.menuName}>{EFFORT_LABEL[key]}</span>
                    <span className={styles.menuCheck}>
                      <DropdownMenu.ItemIndicator>
                        <Check size={15} strokeWidth={1.75} aria-hidden="true" />
                      </DropdownMenu.ItemIndicator>
                    </span>
                  </DropdownMenu.RadioItem>
                ))}
              </DropdownMenu.RadioGroup>
              <DropdownMenu.Separator className={styles.menuSeparator} />
              <DropdownMenu.Label className={styles.menuLabel}>模型</DropdownMenu.Label>
            </>
          ) : null}
          <DropdownMenu.RadioGroup value={value.id} onValueChange={onChange}>
            {models.map((model) => (
              <DropdownMenu.RadioItem key={model.id} value={model.id} className={styles.menuItem}>
                <ModelMark model={model} />
                <span className={styles.menuName}>{model.name}</span>
                {model.note ? <span className={styles.menuNote}>{model.note}</span> : null}
                <span className={styles.menuCheck}>
                  <DropdownMenu.ItemIndicator>
                    <Check size={15} strokeWidth={1.75} aria-hidden="true" />
                  </DropdownMenu.ItemIndicator>
                </span>
              </DropdownMenu.RadioItem>
            ))}
          </DropdownMenu.RadioGroup>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

function ActionButton({
  label,
  onClick,
  children,
  pressed,
  disabled,
  className,
}: {
  label: string;
  onClick: () => void;
  children: ReactNode;
  pressed?: boolean;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <Tooltip content={label} side="bottom">
      <button
        type="button"
        className={cx(styles.action, className)}
        aria-label={label}
        aria-pressed={pressed}
        disabled={disabled}
        onClick={onClick}
      >
        {children}
      </button>
    </Tooltip>
  );
}

async function copyText(text: string) {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text);
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.append(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (!ok) throw new Error("copy failed");
}

/** Copy action whose icon swaps to a check or a cross for 1.6s, then settles back. */
function CopyAction({
  text,
  label = "复制",
  reduced,
  onCopied,
}: {
  text: string;
  label?: string;
  reduced: boolean;
  onCopied?: (ok: boolean) => void;
}) {
  const [state, setState] = useState<"idle" | "copied" | "error">("idle");
  const timer = useRef(0);

  async function run() {
    let ok = true;
    try {
      await copyText(text);
    } catch {
      ok = false;
    }
    setState(ok ? "copied" : "error");
    onCopied?.(ok);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState("idle"), 1600);
  }

  useEffect(() => () => window.clearTimeout(timer.current), []);

  return (
    <ActionButton label={label} onClick={() => void run()}>
      <IconSwap swapKey={state} reduced={reduced} className={styles.copyIcon}>
        <span data-state={state}>
          {state === "copied" ? (
            <Check size={16} strokeWidth={1.75} />
          ) : state === "error" ? (
            <X size={16} strokeWidth={1.75} />
          ) : (
            <Copy size={16} strokeWidth={1.75} />
          )}
        </span>
      </IconSwap>
    </ActionButton>
  );
}

/* ----------------------------------------------------------- reply header */

function ReplyHeader({
  model,
  waiting,
  reduced,
}: {
  model: ChatModel;
  waiting: boolean;
  reduced: boolean;
}) {
  const label = waiting ? "等待响应" : model.name;

  return (
    <div className={styles.reasoning}>
      <div className={styles.replyHead}>
        <Tooltip content={model.name}>
          <span className={styles.replyMark}>
            <ModelMark model={model} />
          </span>
        </Tooltip>
        <span className={styles.thoughtLabel}>
          <Swap swapKey={waiting ? "waiting" : label} reduced={reduced}>
            {label}
          </Swap>
        </span>
      </div>
    </div>
  );
}

/* --------------------------------------------------------------- versions */

function Versions({
  index,
  total,
  onChange,
  disabled,
}: {
  index: number;
  total: number;
  onChange: (index: number) => void;
  disabled?: boolean;
}) {
  return (
    <div className={styles.versions} role="group" aria-label={`第 ${index + 1} 版，共 ${total} 版`}>
      <button
        type="button"
        className={styles.versionButton}
        aria-label="上一版"
        disabled={disabled || index === 0}
        onClick={() => onChange(index - 1)}
      >
        <ChevronLeft size={15} strokeWidth={1.75} aria-hidden="true" />
      </button>
      <span className={styles.versionCount} aria-hidden="true">
        {index + 1} / {total}
      </span>
      <button
        type="button"
        className={styles.versionButton}
        aria-label="下一版"
        disabled={disabled || index === total - 1}
        onClick={() => onChange(index + 1)}
      >
        <ChevronRight size={15} strokeWidth={1.75} aria-hidden="true" />
      </button>
    </div>
  );
}

/* --------------------------------------------------------------- composer */

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** 发送 / 追加主动作按钮：静止发问、运行中支持追加时继续作为发送键，按压可取消回弹 */
function SendStopButton({
  busy,
  canSteer,
  steeringSending,
  waitingApproval,
  disabled,
  reduced,
}: {
  busy: boolean;
  canSteer: boolean;
  steeringSending?: boolean;
  waitingApproval: boolean;
  disabled: boolean;
  reduced: boolean;
}) {
  const [pressed, setPressed] = useState(false);
  const pressP = useMotionValue(0);
  const showStop = busy && !canSteer;
  const busyP = useMotionValue(showStop ? 1 : 0);

  useEffect(() => {
    const target = pressed && !disabled ? 1 : 0;
    if (reduced) {
      pressP.jump(target);
      return;
    }
    const ctrl = animate(
      pressP,
      target,
      pressed
        ? { type: "spring", stiffness: 640, damping: 34, mass: 0.7 }
        : { type: "spring", stiffness: 460, damping: 28, mass: 0.75 },
    );
    return () => ctrl.stop();
  }, [pressed, disabled, reduced, pressP]);

  useEffect(() => {
    const target = showStop ? 1 : 0;
    if (reduced) {
      busyP.jump(target);
      return;
    }
    const ctrl = animate(busyP, target, { duration: 0.22, ease: [...ENTER] });
    return () => ctrl.stop();
  }, [showStop, reduced, busyP]);

  const scale = useTransform(() => 1 - pressP.get() * 0.065);
  const borderRadius = useTransform(() => 10 - busyP.get() * 2);

  return (
    <motion.button
      type="submit"
      className={styles.send}
      data-busy={showStop || undefined}
      data-steer={(busy && canSteer) || undefined}
      data-approval={showStop && waitingApproval ? true : undefined}
      aria-label={showStop ? "停止生成" : busy ? "追加指令" : "发送消息"}
      aria-busy={steeringSending || undefined}
      disabled={disabled}
      style={disabled ? { borderRadius: 10 } : { scale, borderRadius }}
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
    >
      {showStop && !waitingApproval ? (
        <svg className={styles.sendOrbit} viewBox="0 0 32 32" fill="none" aria-hidden="true">
          <rect
            x="1.5"
            y="1.5"
            width="29"
            height="29"
            rx="7"
            stroke="currentColor"
            strokeOpacity="0.2"
            strokeWidth="1.25"
          />
          <rect
            className={cx(styles.sendOrbitTrace, reduced && styles.sendOrbitStatic)}
            x="1.5"
            y="1.5"
            width="29"
            height="29"
            rx="7"
            pathLength={100}
            stroke="currentColor"
            strokeOpacity="0.88"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeDasharray="26 74"
          />
        </svg>
      ) : null}
      <IconSwap
        swapKey={showStop ? "stop" : steeringSending ? "sending" : "send"}
        reduced={reduced}
      >
        {showStop ? (
          <Square size={11} strokeWidth={0} fill="currentColor" />
        ) : steeringSending ? (
          <RefreshCw size={14} strokeWidth={2} className={reduced ? undefined : styles.spin} />
        ) : (
          <ArrowUp size={16} strokeWidth={2.1} />
        )}
      </IconSwap>
    </motion.button>
  );
}

function Composer({
  sessionKey,
  value,
  onChange,
  onSubmit,
  onSteer,
  onStop,
  busy,
  canSteer,
  cancelling,
  reconnecting,
  steeringSending,
  steeringNotice,
  onDismissSteeringNotice,
  visualPrompt,
  onAuthorizeVisualOnce,
  waitingApproval,
  placeholder,
  attachments,
  onAttach,
  onRemove,
  inputRef,
  reduced,
  models,
  model,
  simulated,
  missingModelNotice,
  onDismissMissingModel,
  onOpenSettings,
  onModelPick,
  effort,
  onEffortPick,
  composerScope,
  composerBanner,
  slashItems,
  onSlashSelect,
  onSlashMenuOpenChange,
  onRegisterComposerFocus,
}: {
  sessionKey: string;
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  onSteer: (context: { hasSlashTrigger: boolean }) => void;
  onStop: () => void;
  busy: boolean;
  canSteer: boolean;
  cancelling: boolean;
  reconnecting: boolean;
  steeringSending: boolean;
  steeringNotice: string | null;
  onDismissSteeringNotice: () => void;
  visualPrompt: VisualIntentPrompt | null;
  onAuthorizeVisualOnce?: () => void;
  waitingApproval: boolean;
  placeholder: string;
  attachments: ChatAttachment[];
  onAttach: (files: File[]) => void;
  onRemove: (id: string) => void;
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  reduced: boolean;
  models: ChatModel[];
  model?: ChatModel;
  simulated: boolean;
  missingModelNotice: boolean;
  onDismissMissingModel: () => void;
  onOpenSettings?: () => void;
  onModelPick: (id: string) => void;
  effort: ChatEffort;
  onEffortPick: (effort: ChatEffort) => void;
  composerScope?: ReactNode;
  composerBanner?: ReactNode;
  slashItems?: SlashCommandItem[];
  onSlashSelect?: (
    item: SlashCommandItem,
    context: { value: string; trigger: SlashTrigger | null },
  ) => { nextValue: string; nextCaret?: number; keepFocus?: boolean } | void;
  onSlashMenuOpenChange?: (open: boolean) => void;
  onRegisterComposerFocus?: (focus: (() => void) | null) => void;
}) {
  const formRef = useRef<HTMLFormElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const mirrorRef = useRef<HTMLDivElement>(null);
  const composingRef = useRef(false);
  const compositionEndedAtRef = useRef(0);
  const pastingRef = useRef(false);
  const listboxId = useId();
  const optionIdPrefix = useId();

  const [fieldHeight, setFieldHeight] = useState(34);
  const [caret, setCaret] = useState<{ start: number; end: number }>({
    start: value.length,
    end: value.length,
  });
  const [manualOpen, setManualOpen] = useState(false);
  const [dismissedToken, setDismissedToken] = useState<string | null>(null);
  const [pasteSuppressedToken, setPasteSuppressedToken] = useState<string | null>(null);
  const [activeIndex, setActiveIndex] = useState(0);
  const [prevSessionKey, setPrevSessionKey] = useState(sessionKey);
  const caretRef = useRef(caret);
  const focusFrameRef = useRef({ id: 0 });

  if (prevSessionKey !== sessionKey) {
    setPrevSessionKey(sessionKey);
    setManualOpen(false);
    setDismissedToken(null);
    setPasteSuppressedToken(null);
    setActiveIndex(0);
    setCaret({ start: value.length, end: value.length });
  }

  useEffect(() => {
    caretRef.current = caret;
  }, [caret]);

  useEffect(() => {
    const frame = focusFrameRef.current;
    return () => window.cancelAnimationFrame(frame.id);
  }, []);

  const restoreFocus = useCallback(() => {
    const apply = () => {
      const area = inputRef.current;
      if (!area || !area.isConnected || area.disabled || area.closest("[hidden]")) return;
      if (
        document.querySelector(
          '[role="dialog"]:not([data-state="closed"]), [role="alertdialog"]:not([data-state="closed"])',
        )
      ) {
        return;
      }
      const active = document.activeElement;
      if (active === area) return;
      const canTakeFocus =
        !active ||
        active === document.body ||
        active === document.documentElement ||
        Boolean(active.closest('[role="dialog"][data-state="closed"]'));
      if (!canTakeFocus) return;
      const max = area.value.length;
      const start = Math.max(0, Math.min(caretRef.current.start, max));
      const end = Math.max(0, Math.min(caretRef.current.end, max));
      area.focus({ preventScroll: true });
      area.setSelectionRange(start, end);
    };
    apply();
    const frame = focusFrameRef.current;
    window.cancelAnimationFrame(frame.id);
    frame.id = window.requestAnimationFrame(() => {
      frame.id = 0;
      apply();
    });
  }, [inputRef]);

  useEffect(() => {
    if (!onRegisterComposerFocus) return;
    onRegisterComposerFocus(restoreFocus);
    return () => onRegisterComposerFocus(null);
  }, [onRegisterComposerFocus, restoreFocus]);

  useLayoutEffect(() => {
    const mirror = mirrorRef.current;
    if (mirror) setFieldHeight(Math.min(Math.max(mirror.offsetHeight, 34), 168));
  }, [value, placeholder]);

  useEffect(() => {
    const mirror = mirrorRef.current;
    if (!mirror || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() =>
      setFieldHeight(Math.min(Math.max(mirror.offsetHeight, 34), 168)),
    );
    observer.observe(mirror);
    return () => observer.disconnect();
  }, []);

  const hasSlashSupport = Boolean(slashItems && slashItems.length > 0 && onSlashSelect);
  const safeStart = Math.min(caret.start, value.length);
  const safeEnd = Math.min(caret.end, value.length);
  const trigger = hasSlashSupport ? parseSlashTrigger(value, safeStart, safeEnd) : null;
  const triggerToken = trigger ? value.slice(0, trigger.tokenEnd) : null;
  const autoOpen = Boolean(
    trigger && triggerToken !== dismissedToken && triggerToken !== pasteSuppressedToken,
  );
  const menuOpen = hasSlashSupport && (manualOpen || autoOpen);
  const query = trigger ? trigger.query : "";
  const filteredItems = useMemo(
    () => (menuOpen && slashItems ? filterAndSortSlashItems(slashItems, query) : []),
    [menuOpen, slashItems, query],
  );
  const clampedIndex =
    filteredItems.length > 0 ? Math.max(0, Math.min(filteredItems.length - 1, activeIndex)) : 0;
  const unknownQuery =
    menuOpen && query.trim().length > 0 && filteredItems.length === 0 ? query.trim() : null;

  useEffect(() => {
    onSlashMenuOpenChange?.(menuOpen);
  }, [menuOpen, onSlashMenuOpenChange]);

  useEffect(() => {
    if (!menuOpen) return;
    function handleOutside(event: PointerEvent) {
      const target = event.target as Node | null;
      if (target && formRef.current?.contains(target)) return;
      setManualOpen(false);
      setDismissedToken(triggerToken);
    }
    document.addEventListener("pointerdown", handleOutside);
    return () => document.removeEventListener("pointerdown", handleOutside);
  }, [menuOpen, triggerToken]);

  const hasContent = Boolean(value.trim()) || attachments.length > 0;
  const firstWs = value.search(/\s/);
  const firstTokenEnd = firstWs === -1 ? value.length : firstWs;
  const hasLeadingSlashCommand = Boolean(
    hasSlashSupport && firstTokenEnd >= 1 && parseSlashTrigger(value, firstTokenEnd, firstTokenEnd),
  );
  const effectivePlaceholder = busy
    ? cancelling
      ? "正在停止本轮…"
      : reconnecting
        ? "正在重连补齐输出…"
        : canSteer
          ? "运行中，输入补充要求（Enter 发送）"
          : placeholder
    : placeholder;

  function submit(event?: { preventDefault: () => void }) {
    event?.preventDefault();
    if (busy) {
      if (canSteer) {
        if (hasContent) onSteer({ hasSlashTrigger: Boolean(trigger) || hasLeadingSlashCommand });
      } else {
        onStop();
      }
    } else if (hasContent) {
      onSubmit();
    }
  }

  function syncCaretFromElement(element: HTMLTextAreaElement) {
    const start = element.selectionStart ?? element.value.length;
    const end = element.selectionEnd ?? start;
    caretRef.current = { start, end };
    setCaret((prev) => (prev.start === start && prev.end === end ? prev : { start, end }));
  }

  function selectSlashItem(item: SlashCommandItem) {
    const result = onSlashSelect?.(item, { value, trigger });
    setManualOpen(false);
    setDismissedToken(null);
    setPasteSuppressedToken(null);
    setActiveIndex(0);
    if (result) {
      if (result.nextValue !== value) {
        onChange(result.nextValue);
      }
      const nextPos = result.nextCaret ?? result.nextValue.length;
      if (result.nextValue !== value || result.nextCaret !== undefined) {
        caretRef.current = { start: nextPos, end: nextPos };
        setCaret({ start: nextPos, end: nextPos });
      }
      if (result.keepFocus !== false) {
        requestAnimationFrame(() => {
          const area = inputRef.current;
          if (!area) return;
          area.focus({ preventScroll: true });
          area.setSelectionRange(nextPos, nextPos);
        });
      }
    } else {
      requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }));
    }
  }

  return (
    <form
      ref={formRef}
      className={styles.composer}
      data-busy={busy || undefined}
      data-approval={waitingApproval || undefined}
      onSubmit={submit}
    >
      {hasSlashSupport ? (
        <SlashMenu
          open={menuOpen}
          listboxId={listboxId}
          optionIdPrefix={optionIdPrefix}
          items={filteredItems}
          activeIndex={clampedIndex}
          unknownQuery={unknownQuery}
          anchorRef={formRef}
          onHoverIndex={setActiveIndex}
          onSelect={selectSlashItem}
        />
      ) : null}

      <AnimatePresence initial={false}>
        {missingModelNotice ? (
          <motion.div
            key="missing-model-banner"
            className={styles.clip}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={
              reduced
                ? { duration: 0 }
                : { height: RESIZE, opacity: { duration: 0.14, ease: [...ENTER] } }
            }
          >
            <div className={styles.missingModelNotice} role="alert">
              <span className={styles.missingModelText}>
                尚未配置可用模型，草稿已保留。请先完成模型配置。
              </span>
              <span className={styles.missingModelActions}>
                {onOpenSettings ? (
                  <button
                    type="button"
                    className={styles.missingModelAction}
                    onClick={onOpenSettings}
                  >
                    前往模型设置
                  </button>
                ) : null}
                <button
                  type="button"
                  className={styles.missingModelDismiss}
                  aria-label="关闭未配置模型提示"
                  onClick={() => {
                    onDismissMissingModel();
                    requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }));
                  }}
                >
                  <X size={13} strokeWidth={1.75} aria-hidden="true" />
                </button>
              </span>
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <AnimatePresence initial={false}>
        {steeringNotice ? (
          <motion.div
            key="steering-notice"
            className={styles.clip}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={
              reduced
                ? { duration: 0 }
                : { height: RESIZE, opacity: { duration: 0.14, ease: [...ENTER] } }
            }
          >
            <div className={styles.steeringNoticeBar} role="status">
              <span className={styles.steeringNoticeText}>{steeringNotice}</span>
              <button
                type="button"
                className={styles.missingModelDismiss}
                aria-label="关闭追加提示"
                onClick={onDismissSteeringNotice}
              >
                <X size={13} strokeWidth={1.75} aria-hidden="true" />
              </button>
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <AnimatePresence initial={false}>
        {waitingApproval ? (
          <motion.div
            key="approval-banner"
            className={styles.clip}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={
              reduced
                ? { duration: 0 }
                : { height: RESIZE, opacity: { duration: 0.14, ease: [...ENTER] } }
            }
          >
            <div className={styles.composerNotice} role="status">
              <span className={styles.composerNoticeDot} aria-hidden="true" />
              <span>等待确认上方工具操作，或按 Esc 停止</span>
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <AnimatePresence initial={false}>
        {visualPrompt ? (
          <motion.div
            key="visual-reconsent-prompt"
            className={styles.clip}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={
              reduced
                ? { duration: 0 }
                : { height: RESIZE, opacity: { duration: 0.14, ease: [...ENTER] } }
            }
          >
            <div className={styles.visualPromptBar} role="status">
              <span className={styles.visualPromptText}>{visualPrompt.message}</span>
              {visualPrompt.canAuthorize && onAuthorizeVisualOnce ? (
                <button
                  type="button"
                  className={styles.visualPromptAction}
                  onClick={onAuthorizeVisualOnce}
                >
                  允许本次读图
                </button>
              ) : visualPrompt.openSettings && onOpenSettings ? (
                <button
                  type="button"
                  className={styles.visualPromptAction}
                  onClick={onOpenSettings}
                >
                  模型设置
                </button>
              ) : null}
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>

      {composerBanner ? <div className={styles.composerBanner}>{composerBanner}</div> : null}

      <AnimatePresence initial={false}>
        {attachments.length > 0 ? (
          <motion.div
            key="files"
            className={styles.clip}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={
              reduced
                ? { duration: 0 }
                : {
                    height: RESIZE,
                    opacity: { duration: 0.16, ease: [...ENTER] },
                  }
            }
          >
            <ul className={styles.attachRow} aria-label="附件">
              {attachments.map((file) => (
                <li key={file.id} className={styles.attachChip}>
                  <FileText size={13} strokeWidth={1.75} aria-hidden="true" />
                  <span className={styles.attachName}>{file.name}</span>
                  <span className={styles.attachSize}>{formatSize(file.size)}</span>
                  <button
                    type="button"
                    className={styles.attachRemove}
                    aria-label={`移除 ${file.name}`}
                    onClick={() => onRemove(file.id)}
                  >
                    <X size={13} strokeWidth={1.75} aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          </motion.div>
        ) : null}
      </AnimatePresence>

      {/* 文本输入独占整行宽度：在 300px 窄栏里把可打字宽度留满 */}
      <div className={styles.composerFieldWrap}>
        <div className={styles.field} style={{ height: fieldHeight }}>
          <div ref={mirrorRef} className={styles.mirror} aria-hidden="true">
            {(value || effectivePlaceholder) + "\u200b"}
          </div>
          <textarea
            ref={inputRef}
            className={styles.input}
            data-scrollable={fieldHeight >= 168 || undefined}
            value={value}
            rows={1}
            placeholder={effectivePlaceholder}
            aria-label={busy && canSteer ? "追加指令内容" : "消息内容"}
            aria-haspopup={hasSlashSupport ? "listbox" : undefined}
            aria-expanded={hasSlashSupport ? menuOpen : undefined}
            aria-controls={menuOpen ? listboxId : undefined}
            aria-activedescendant={
              menuOpen && filteredItems.length > 0 ? `${optionIdPrefix}-${clampedIndex}` : undefined
            }
            aria-autocomplete={hasSlashSupport ? "list" : undefined}
            onCompositionStart={() => {
              composingRef.current = true;
            }}
            onCompositionEnd={() => {
              composingRef.current = false;
              compositionEndedAtRef.current = performance.now();
            }}
            onPaste={() => {
              pastingRef.current = true;
            }}
            onChange={(event) => {
              const nextValue = event.target.value;
              const start = event.target.selectionStart ?? nextValue.length;
              const end = event.target.selectionEnd ?? start;
              const wasPaste = pastingRef.current;
              pastingRef.current = false;
              caretRef.current = { start, end };
              setCaret({ start, end });
              setActiveIndex(0);
              const nextTrigger = hasSlashSupport ? parseSlashTrigger(nextValue, start, end) : null;
              const nextToken = nextTrigger ? nextValue.slice(0, nextTrigger.tokenEnd) : null;
              if (wasPaste) {
                setPasteSuppressedToken(nextToken);
              } else if (nextToken !== pasteSuppressedToken) {
                setPasteSuppressedToken(null);
              }
              if (nextToken !== dismissedToken) {
                setDismissedToken(null);
              }
              if (!nextTrigger && manualOpen) {
                setManualOpen(false);
              }
              onChange(nextValue);
            }}
            onSelect={(event) => syncCaretFromElement(event.currentTarget)}
            onClick={(event) => syncCaretFromElement(event.currentTarget)}
            onKeyUp={(event) => syncCaretFromElement(event.currentTarget)}
            onKeyDown={(event) => {
              // 绝不把 Ctrl+C / Cmd+C 等组合键误判为取消或发送
              if (event.ctrlKey || event.metaKey || event.altKey) return;
              const justEndedComposition = performance.now() - compositionEndedAtRef.current < 40;
              const isComposing =
                event.nativeEvent.isComposing ||
                composingRef.current ||
                event.nativeEvent.keyCode === 229 ||
                (justEndedComposition && (event.key === "Enter" || event.key === "Tab"));
              const action = resolveSlashKeyAction({
                key: event.key,
                shiftKey: event.shiftKey,
                isComposing,
                keyCode: event.nativeEvent.keyCode,
                menuOpen,
                itemCount: filteredItems.length,
                activeIndex: clampedIndex,
                busy,
                allowSteer: busy,
              });
              if (action.type === "ignore" || action.type === "passthrough") return;
              if (action.type === "move") {
                event.preventDefault();
                setActiveIndex(action.nextIndex);
              } else if (action.type === "select") {
                event.preventDefault();
                const chosen = filteredItems[action.index];
                if (chosen) selectSlashItem(chosen);
              } else if (action.type === "dismiss") {
                event.preventDefault();
                event.stopPropagation();
                setManualOpen(false);
                setDismissedToken(triggerToken);
                if (busy && event.key === "Enter" && unknownQuery) {
                  onSteer({ hasSlashTrigger: true });
                }
              } else if (action.type === "submit-plain") {
                event.preventDefault();
                setManualOpen(false);
                setDismissedToken(triggerToken);
                submit();
              } else if (action.type === "steer") {
                event.preventDefault();
                if (hasContent) {
                  onSteer({ hasSlashTrigger: Boolean(trigger) || hasLeadingSlashCommand });
                }
              } else if (action.type === "submit") {
                event.preventDefault();
                submit();
              } else if (action.type === "stop") {
                event.preventDefault();
                onStop();
              }
            }}
          />
        </div>
      </div>

      {/* 底部工具条：命令入口、附件、范围、模型与详略预算沉在底缘，主发送/停止键锚定右下角 */}
      <div className={styles.composerFooter}>
        {hasSlashSupport ? (
          <Tooltip content="命令与项目技能 (/)">
            <button
              type="button"
              className={styles.slashBtn}
              data-active={menuOpen || undefined}
              aria-label="命令与项目技能"
              aria-haspopup="listbox"
              aria-expanded={menuOpen}
              aria-controls={menuOpen ? listboxId : undefined}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => {
                if (menuOpen) {
                  setManualOpen(false);
                  setDismissedToken(triggerToken);
                } else {
                  setDismissedToken(null);
                  setPasteSuppressedToken(null);
                  setActiveIndex(0);
                  setManualOpen(true);
                  inputRef.current?.focus({ preventScroll: true });
                }
              }}
            >
              <span className={styles.slashGlyph} aria-hidden="true">
                /
              </span>
            </button>
          </Tooltip>
        ) : null}

        <Tooltip content="添加附件">
          <button
            type="button"
            className={styles.composerIconBtn}
            aria-label="添加附件"
            onClick={() => fileRef.current?.click()}
          >
            <Paperclip size={15} strokeWidth={1.75} aria-hidden="true" />
          </button>
        </Tooltip>
        <input
          ref={fileRef}
          type="file"
          multiple
          hidden
          tabIndex={-1}
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            if (files.length) onAttach(files);
            event.target.value = "";
          }}
        />

        {composerScope ? <div className={styles.composerScopeSlot}>{composerScope}</div> : null}

        {model ? (
          <ModelPicker
            models={models}
            value={model}
            onChange={onModelPick}
            reduced={reduced}
            effort={effort}
            onEffortPick={onEffortPick}
            compact
          />
        ) : !simulated && onOpenSettings ? (
          <Tooltip content="未配置模型，前往模型设置">
            <button
              type="button"
              className={styles.modelSetupBtn}
              aria-label="未配置模型，前往模型设置"
              onClick={onOpenSettings}
            >
              <Settings2 size={13} strokeWidth={1.75} aria-hidden="true" />
              <span className={styles.modelSetupText}>配置模型</span>
            </button>
          </Tooltip>
        ) : null}

        <div className={styles.composerRightActions}>
          {busy && canSteer ? (
            <Tooltip content={cancelling ? "正在等待服务端停止…" : "停止当前运行 (Esc)"}>
              <button
                type="button"
                className={styles.stopCompactBtn}
                data-cancelling={cancelling || undefined}
                aria-label={cancelling ? "正在停止" : "停止运行"}
                disabled={cancelling}
                onClick={onStop}
              >
                {cancelling ? (
                  <RefreshCw
                    size={12}
                    strokeWidth={2}
                    className={reduced ? undefined : styles.spin}
                    aria-hidden="true"
                  />
                ) : (
                  <Square size={10} strokeWidth={0} fill="currentColor" aria-hidden="true" />
                )}
              </button>
            </Tooltip>
          ) : null}

          <SendStopButton
            busy={busy}
            canSteer={canSteer}
            steeringSending={steeringSending}
            waitingApproval={waitingApproval}
            disabled={
              busy
                ? canSteer
                  ? !hasContent || steeringSending || cancelling
                  : cancelling
                : !hasContent
            }
            reduced={reduced}
          />
        </div>
      </div>
    </form>
  );
}

/* -------------------------------------------------------------- user turn */

function UserRow({
  turnId,
  version,
  busy,
  reduced,
  actions,
}: {
  turnId: string;
  version: TurnVersion;
  busy: boolean;
  reduced: boolean;
  actions: ChatActions;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(version.prompt);
  const ref = useRef<HTMLDivElement>(null);
  useHeightFlip(ref, editing ? "edit" : version.id, reduced);

  function cancel() {
    setEditing(false);
    setDraft(version.prompt);
  }

  function save(event?: { preventDefault: () => void }) {
    event?.preventDefault();
    const next = draft.trim();
    if (!next) return;
    setEditing(false);
    if (next !== version.prompt.trim()) actions.edit(turnId, next);
  }

  return (
    <div ref={ref} className={styles.userRow}>
      {editing ? (
        <form className={cx(styles.editor, styles.fadeIn)} onSubmit={save}>
          <textarea
            className={styles.editorInput}
            value={draft}
            aria-label="编辑消息"
            autoFocus
            rows={Math.min(
              8,
              Math.max(2, draft.split("\n").length + Math.floor(draft.length / 70)),
            )}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                save();
              }
              if (event.key === "Escape") {
                event.preventDefault();
                cancel();
              }
            }}
            onFocus={(event) => {
              const end = event.currentTarget.value.length;
              event.currentTarget.setSelectionRange(end, end);
            }}
          />
          <div className={styles.editorBar}>
            <Button type="button" variant="ghost" size="sm" onClick={cancel}>
              取消
            </Button>
            <Button type="submit" variant="primary" size="sm" disabled={!draft.trim()}>
              发送
            </Button>
          </div>
        </form>
      ) : (
        <div className={styles.userStack}>
          <div className={styles.bubble}>
            {version.attachments && version.attachments.length > 0 ? (
              <ul className={styles.bubbleFiles} aria-label="附件">
                {version.attachments.map((file) => (
                  <li key={file.id}>
                    <FileText size={14} strokeWidth={1.75} aria-hidden="true" />
                    {file.name}
                  </li>
                ))}
              </ul>
            ) : null}
            {version.prompt ? (
              <p className={styles.bubbleText}>
                {version.prompt.split(/(`[^`\n]+`)/g).map((part, index) =>
                  part.startsWith("`") && part.endsWith("`") && part.length > 2 ? (
                    <code key={index} className={styles.inlineCode}>
                      {part.slice(1, -1)}
                    </code>
                  ) : (
                    part
                  ),
                )}
              </p>
            ) : null}
          </div>
          <div className={cx(styles.userActions, styles.hoverable)}>
            <CopyAction text={version.prompt} reduced={reduced} onCopied={actions.copied} />
            <ActionButton
              label="编辑"
              disabled={busy}
              onClick={() => {
                setDraft(version.prompt);
                setEditing(true);
              }}
            >
              <Pencil size={15} strokeWidth={1.75} aria-hidden="true" />
            </ActionButton>
          </div>
        </div>
      )}
    </div>
  );
}

/* ----------------------------------------------------------- assistant turn */

function ReplyView({
  sessionId,
  turn,
  version,
  model,
  busy,
  reduced,
  actions,
  renderRefs,
  onLocatePreview,
  onReloadStudioLayer,
  resolveFileName,
}: {
  sessionId: string;
  turn: TurnRecord;
  version: TurnVersion;
  model: ChatModel;
  busy: boolean;
  reduced: boolean;
  actions: ChatActions;
  renderRefs?: (refs: ChatRef[]) => ReactNode;
  onLocatePreview?: AiChatProps["onLocatePreview"];
  onReloadStudioLayer?: AiChatProps["onReloadStudioLayer"];
  resolveFileName?: AiChatProps["resolveFileName"];
}) {
  const archive = useContext(RunArchive);
  const steeringArchive = useContext(SteeringArchive);
  const reply = version.reply;
  const live = reply.status === "thinking" || reply.status === "streaming";
  const hasActiveTool =
    reply.publicTools.some(
      (call) =>
        call.status === "running" ||
        call.status === "approval" ||
        call.status === "approved_pending",
    ) || reply.approvals.some((item) => item.status === "pending");
  const waitingApproval = reply.approvals.some((item) => item.status === "pending" && !item.frozen);
  const waiting = reply.status === "thinking" && !reply.text && !hasActiveTool && !reply.trace;
  const settled = reply.status === "done" || reply.status === "stopped";
  const visible = reply.text.slice(0, reply.shown);
  const hasVisibleAnswer = visible.trim().length > 0;

  const archivedRun =
    !live && archive
      ? matchArchivedRun(archive.rows, {
          sessionId,
          runId: reply.trace?.run_id,
          assistantId: reply.assistantId ?? reply.id,
        })
      : undefined;
  const archivedSteering =
    archivedRun && archivedRun.mode === "agent"
      ? steeringArchive?.get(archivedRun.run_id)
      : undefined;

  const useInlineStream =
    live ||
    reply.activity.length > 0 ||
    reply.publicTools.length > 0 ||
    reply.approvals.length > 0 ||
    reply.steering.entries.length > 0;

  const stopMessage = deriveStopMessage({
    stopped: reply.status === "stopped",
    stopSavedCheckpoint: reply.stopSavedCheckpoint,
    cancelState: reply.cancelState,
    hasVerifyNotice: Boolean(reply.verifyNotice),
  });

  const renderMarkdown = () =>
    reply.shown > 0 ? (
      <AnswerSources.Provider value={reply.refs}>
        <Markdown
          source={reply.text}
          partial={!reply.streamDone || reply.shown < reply.text.length}
          shown={reply.shown}
          marks={reply.marks}
          sources={reply.sources}
        />
      </AnswerSources.Provider>
    ) : null;

  return (
    <div className={styles.reply} aria-busy={live || undefined} data-pending={live || undefined}>
      <div className={styles.replyTopBar}>
        <ReplyHeader key={reply.id} model={model} waiting={waiting} reduced={reduced} />
        <ResearchTimeline
          key={`timeline-${reply.id}`}
          sessionId={sessionId}
          turnId={turn.id}
          versionId={version.id}
          assistantId={reply.assistantId ?? reply.id}
          trace={reply.trace}
          team={reply.team}
          resumed={reply.resumed}
          calls={reply.publicTools}
          live={live && !reply.streamDone}
          stopped={reply.status === "stopped"}
          stopping={Boolean(reply.stopping)}
          reconnecting={reply.connectionState === "reconnecting"}
          needsVerify={Boolean(reply.verifyNotice)}
          refCount={reply.refs.length}
        />
      </div>
      {reply.connectionState === "reconnecting" && live ? (
        <div className={styles.runBanner} data-tone="warning" role="status">
          <RefreshCw
            size={13}
            strokeWidth={1.9}
            className={reduced ? undefined : styles.spin}
            aria-hidden="true"
          />
          <span>
            连接断开，正在重连补齐输出
            {reply.reconnectAttempt ? `（第 ${reply.reconnectAttempt} 次）` : ""}…
          </span>
        </div>
      ) : null}
      {reply.cancelState === "cancelling" ? (
        <div className={styles.runBanner} data-tone="warning" role="status">
          <RefreshCw
            size={13}
            strokeWidth={1.9}
            className={reduced ? undefined : styles.spin}
            aria-hidden="true"
          />
          <span>正在停止，等待服务端确认…</span>
        </div>
      ) : reply.cancelState === "settling" && reply.cancelMessage ? (
        <div className={styles.runBanner} data-tone="neutral" role="status">
          <span>{reply.cancelMessage}</span>
        </div>
      ) : reply.cancelState === "failed" && reply.cancelMessage ? (
        <div className={styles.runBanner} data-tone="danger" role="alert">
          <AlertCircle size={13} strokeWidth={1.9} aria-hidden="true" />
          <span className={styles.runBannerText}>{reply.cancelMessage}</span>
          <button type="button" className={styles.runBannerBtn} onClick={actions.retryStop}>
            重试停止
          </button>
        </div>
      ) : reply.cancelState === "unconfirmed" && reply.cancelMessage ? (
        <div className={styles.runBanner} data-tone="warning" role="status">
          <AlertCircle size={13} strokeWidth={1.9} aria-hidden="true" />
          <span className={styles.runBannerText}>{reply.cancelMessage}</span>
          <button
            type="button"
            className={styles.runBannerBtn}
            onClick={() => actions.verifyRun(turn.id, version.id)}
          >
            核对状态
          </button>
        </div>
      ) : null}
      {useInlineStream ? (
        <InlineActivityStream
          entries={reply.activity}
          calls={reply.publicTools}
          approvals={reply.approvals}
          steeringEntries={reply.steering.entries}
          cropPreviewUrl={reply.cropPreviewUrl}
          hasAnswerText={reply.shown > 0}
          live={live && !reply.streamDone}
          waitingApproval={waitingApproval}
          reconnecting={reply.connectionState === "reconnecting"}
          reduced={reduced}
          renderAnswer={renderMarkdown}
          onApprove={(approvalId, acceptedSteps) =>
            actions.decideApproval(turn.id, version.id, approvalId, true, acceptedSteps)
          }
          onDeny={(approvalId) => actions.decideApproval(turn.id, version.id, approvalId, false)}
          onLocatePreview={onLocatePreview}
          onReloadStudioLayer={onReloadStudioLayer}
          resolveFileName={resolveFileName}
          onRetrySteering={(entry) => actions.retrySteering(turn.id, version.id, entry)}
          onRefillDraft={actions.refillDraft}
          onCopied={actions.copied}
        />
      ) : (
        <>
          {archivedRun ? <HistoricalToolsStrip run={archivedRun} detail={reply.trace} /> : null}
          {archivedSteering && archivedSteering.entries.length > 0 ? (
            <HistoricalSteeringSection
              entries={archivedSteering.entries}
              onRefill={actions.refillDraft}
              onCopied={actions.copied}
            />
          ) : null}
          {renderMarkdown()}
        </>
      )}
      {/* 引用挂在对应回答下面，换文件或重挂会话都跟着这条消息走；正文显完再出 */}
      {reply.refs.length > 0 && reply.shown >= reply.text.length && renderRefs ? (
        <div className={styles.refSlot}>{renderRefs(reply.refs)}</div>
      ) : null}
      {reply.verifyNotice ? (
        <div className={cx(styles.verifyBox, styles.fadeIn)} role="alert">
          <AlertCircle
            className={styles.verifyIcon}
            size={15}
            strokeWidth={1.85}
            aria-hidden="true"
          />
          <div className={styles.verifyBody}>
            <p className={styles.verifyTitle}>连接边界已失效 · 待核对</p>
            <p className={styles.verifyText}>{reply.verifyNotice.message}</p>
          </div>
          <Button
            variant="secondary"
            size="sm"
            disabled={reply.verifyNotice.checking}
            onClick={() => actions.verifyRun(turn.id, version.id)}
          >
            {reply.verifyNotice.checking ? "核对中…" : "核对状态"}
          </Button>
        </div>
      ) : null}
      {stopMessage ? (
        <p className={cx(styles.statusLine, styles.fadeIn)} role="status">
          <Square size={10} strokeWidth={0} fill="currentColor" aria-hidden="true" />
          <span>{stopMessage}</span>
        </p>
      ) : null}
      {reply.status === "error" ? (
        <div className={cx(styles.error, styles.fadeIn)}>
          <X className={styles.errorIcon} size={16} strokeWidth={1.75} aria-hidden="true" />
          <p className={styles.errorText}>
            <span className={styles.errorTitle}>回答中断。</span> {reply.error}
          </p>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => actions.retryInPlace(turn.id, version.id)}
          >
            重试
          </Button>
        </div>
      ) : null}
      {reply.status !== "error" && (turn.versions.length > 1 || hasVisibleAnswer) ? (
        <div className={styles.actions} data-hidden={!settled || undefined}>
          {turn.versions.length > 1 ? (
            <Versions
              index={turn.active}
              total={turn.versions.length}
              disabled={busy}
              onChange={(index) => actions.select(turn.id, index)}
            />
          ) : null}
          {hasVisibleAnswer ? (
            <div className={cx(styles.actionGroup, styles.hoverable)}>
              <CopyAction
                text={visible
                  .replace(/ ?\[\d{1,2}\]/g, "")
                  .replace(/\*\*/g, "")
                  .replace(/`(?!``)/g, "")
                  .trim()}
                reduced={reduced}
                onCopied={actions.copied}
              />
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

const Turn = memo(function Turn({
  sessionId,
  turn,
  version,
  model,
  last,
  busy,
  reduced,
  actions,
  renderRefs,
  onLocatePreview,
  onReloadStudioLayer,
  resolveFileName,
}: {
  sessionId: string;
  turn: TurnRecord;
  version: TurnVersion;
  model: ChatModel;
  last: boolean;
  busy: boolean;
  reduced: boolean;
  actions: ChatActions;
  renderRefs?: (refs: ChatRef[]) => ReactNode;
  onLocatePreview?: AiChatProps["onLocatePreview"];
  onReloadStudioLayer?: AiChatProps["onReloadStudioLayer"];
  resolveFileName?: AiChatProps["resolveFileName"];
}) {
  const ref = useRef<HTMLElement>(null);
  useHeightFlip(ref, version.id, reduced);

  return (
    <article ref={ref} className={styles.turn} data-last={last || undefined} aria-label="对话回合">
      <div key={version.id} className={cx(styles.turnBody, styles.fadeIn)}>
        <UserRow
          turnId={turn.id}
          version={version}
          busy={busy}
          reduced={reduced}
          actions={actions}
        />
        <ReplyView
          sessionId={sessionId}
          turn={turn}
          version={version}
          model={model}
          busy={busy}
          reduced={reduced}
          actions={actions}
          renderRefs={renderRefs}
          onLocatePreview={onLocatePreview}
          onReloadStudioLayer={onReloadStudioLayer}
          resolveFileName={resolveFileName}
        />
      </div>
    </article>
  );
});

/* --------------------------------------------------------------- markdown */

/** mermaid 图：交给 pele 生成 SVG，颜色取 CSS 变量，跟着主题走 */
const MermaidDiagram = memo(function MermaidDiagram({ chart }: { chart: string }) {
  const [result, setResult] = useState<{ svg: string } | { error: string } | null>(null);

  useEffect(() => {
    let alive = true;
    void import("pele")
      .then(({ render }) => {
        if (!alive) return;
        try {
          // 13px 是按 340px 窄栏定的：再小就认不出字，宽图交给容器横向滚动
          setResult({ svg: render(chart, { fontSize: 13 }).svg });
        } catch (error) {
          setResult({
            error: error instanceof Error ? error.message : "渲染失败",
          });
        }
      })
      .catch(() => {
        if (alive) setResult({ error: "渲染未加载" });
      });
    return () => {
      alive = false;
    };
  }, [chart]);

  if (!result) return <div className={styles.diagram} data-state="loading" aria-busy="true" />;
  if ("error" in result)
    // 解析器给的是多行位置报告，只留第一行；源码原样贴出来，方便照着改
    return (
      <div className={styles.diagramError} role="status">
        <p>图没画出来：{result.error.split("\n")[0]}</p>
        <pre className={styles.diagramSource}>{chart}</pre>
      </div>
    );
  // pele 输出的是它自己生成的 SVG，不是从上游拿来的 HTML。
  // 它给 svg 内联了 max-width:100%;height:auto，会把长图压成一条细线，这里摘掉交给样式表
  const markup = result.svg.replace("max-width:100%;height:auto;", "");
  return <DiagramCanvas svg={markup} label="流程图" />;
});

const AnswerFigure = lazy(() => import("@/studio/AnswerFigure"));
const StreamingAnswer = createContext(false);

/** 代码块：mermaid 走图，其余带语言栏与一键复制，窄栏下可读不撑出 */
function PreBlock({ children }: { children?: ReactNode }) {
  const partial = useContext(StreamingAnswer);
  const [copied, setCopied] = useState(false);
  const timerRef = useRef(0);
  useEffect(() => () => window.clearTimeout(timerRef.current), []);

  const child: ReactNode = Array.isArray(children) ? (children as ReactNode[])[0] : children;
  let language = "";
  let rawCode = "";

  if (isValidElement<{ className?: string; children?: ReactNode }>(child)) {
    const className = child.props.className ?? "";
    const langMatch = /language-([\w-]+)/.exec(className);
    language = langMatch?.[1] ?? "";
    rawCode = textOf(child.props.children).replace(/\n$/, "");

    if (language.toLowerCase() === "openui") {
      const placeholder = (
        <div role="status" aria-busy="true" className={styles.diagram}>
          正在整理图解…
        </div>
      );
      return partial ? (
        placeholder
      ) : (
        <Suspense fallback={placeholder}>
          <AnswerFigure source={rawCode} />
        </Suspense>
      );
    }
    if (language === "mermaid" && rawCode) {
      return <MermaidDiagram chart={rawCode} />;
    }
  }

  async function handleCopy() {
    if (!rawCode) return;
    try {
      await copyText(rawCode);
      setCopied(true);
      window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // 忽略剪贴板权限拒绝，不打断阅读
    }
  }

  return (
    <div className={styles.codeBlock}>
      <div className={styles.codeHead}>
        <span className={styles.codeLang}>{language || "code"}</span>
        {rawCode ? (
          <button
            type="button"
            className={styles.codeCopyBtn}
            aria-label={copied ? "已复制代码" : "复制代码"}
            data-copied={copied || undefined}
            onClick={() => void handleCopy()}
          >
            {copied ? (
              <>
                <Check size={12} strokeWidth={2} aria-hidden="true" />
                <span>已复制</span>
              </>
            ) : (
              <>
                <Copy size={12} strokeWidth={1.75} aria-hidden="true" />
                <span>复制</span>
              </>
            )}
          </button>
        ) : null}
      </div>
      <pre className={styles.codePre}>{children}</pre>
    </div>
  );
}

/** 取一段节点的纯文本，用来判断这一列是不是序号这类短内容 */
function textOf(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return textOf(node.props.children);
  return "";
}

/** 短单元格打上标记：序号列只占必要宽度，剩下的宽度留给正文 */
function markShortCells(node: ReactNode): ReactNode {
  if (!isValidElement<{ children?: ReactNode }>(node)) return node;
  const children = Children.map(node.props.children, markShortCells);
  if (node.type === "td" || node.type === "th") {
    const text = textOf(node).trim();
    const short = text.length > 0 && text.length <= 4;
    return cloneElement(
      node as ReactElement<{ children?: ReactNode; "data-short"?: string }>,
      short ? { "data-short": "" } : {},
      children,
    );
  }
  return cloneElement(node as ReactElement<{ children?: ReactNode }>, {}, children);
}

/** 表格：在气泡内折行，长串与列多时横向滚动，别把侧栏顶出去 */
function TableBlock({ children }: { children?: ReactNode }) {
  return (
    <div className={styles.tableScroll}>
      <table>{Children.map(children, markShortCells)}</table>
    </div>
  );
}

/** 外链一律新窗口打开，不带 referrer */
function Anchor({ href, children }: { href?: string; children?: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer noopener">
      {children}
    </a>
  );
}

type HeadingLevel = 1 | 2 | 3 | 4 | 5 | 6;

/** 小标题：字号分出层级，左侧一条细线把它从正文里拎出来 */
function Heading({ level, children }: { level: HeadingLevel; children?: ReactNode }) {
  const Tag = `h${level}` as const;
  return (
    <Tag className={styles.heading} data-level={level}>
      {children}
    </Tag>
  );
}

/** 行内代码走胶囊，带语言标注的围栏代码原样交给 PreBlock */
function InlineCode({ className, children }: { className?: string; children?: ReactNode }) {
  return <code className={className ?? styles.inlineCode}>{children}</code>;
}

/** 正文的几种块用同族低饱和色区分：标题走冷调、引用走暖调、列表标记走中性偏绿 */
const MARKDOWN_COMPONENTS = {
  img: imageDescription,
  span: EvidenceSpan,
  pre: PreBlock,
  a: Anchor,
  table: TableBlock,
  h1: ({ children }: { children?: ReactNode }) => <Heading level={1}>{children}</Heading>,
  h2: ({ children }: { children?: ReactNode }) => <Heading level={2}>{children}</Heading>,
  h3: ({ children }: { children?: ReactNode }) => <Heading level={3}>{children}</Heading>,
  h4: ({ children }: { children?: ReactNode }) => <Heading level={4}>{children}</Heading>,
  h5: ({ children }: { children?: ReactNode }) => <Heading level={5}>{children}</Heading>,
  h6: ({ children }: { children?: ReactNode }) => <Heading level={6}>{children}</Heading>,
  p: ({ children }: { children?: ReactNode }) => <p className={styles.paragraph}>{children}</p>,
  ul: ({ children }: { children?: ReactNode }) => (
    <ul className={cx(styles.list, styles.listBullet)}>{children}</ul>
  ),
  ol: ({ children }: { children?: ReactNode }) => (
    <ol className={cx(styles.list, styles.listNumber)}>{children}</ol>
  ),
  li: ({ children }: { children?: ReactNode }) => <li className={styles.listItem}>{children}</li>,
  blockquote: ({ children }: { children?: ReactNode }) => (
    <blockquote className={styles.quote}>{children}</blockquote>
  ),
  code: InlineCode,
  strong: ({ children }: { children?: ReactNode }) => (
    <strong className={styles.strong}>{children}</strong>
  ),
  hr: () => <hr className={styles.rule} />,
};

/** 回答正文：GFM 表格、任务列表、代码高亮、mermaid 图，都走真解析器而不是自己切行 */
const Markdown = memo(function Markdown({
  source,
  shown,
  partial = false,
}: {
  source: string;
  partial?: boolean;
  shown?: number;
  marks?: number[];
  sources?: ChatSource[];
}) {
  const text = shown === undefined ? source : source.slice(0, shown);
  return (
    <div className={styles.markdown}>
      <StreamingAnswer.Provider value={partial}>
        <ReactMarkdown
          remarkPlugins={[remarkGfm]}
          rehypePlugins={[citationText, rehypeHighlight]}
          components={MARKDOWN_COMPONENTS}
        >
          {text}
        </ReactMarkdown>
      </StreamingAnswer.Provider>
    </div>
  );
});

/* ------------------------------------------------------------- sample data */

/** Models the sample header menu offers, with the mark each one is drawn with. */
export const sampleModels: ChatModel[] = [
  {
    id: "claude-opus-5-5",
    name: "Claude Opus 5.5",
    note: "Anthropic",
    mark: ClaudeMark,
    color: "#D97757",
  },
  {
    id: "claude-sonnet-5-5",
    name: "Claude Sonnet 5.5",
    note: "Anthropic",
    mark: ClaudeMark,
    color: "#D97757",
  },
  { id: "gpt-6-1-sol", name: "GPT-6.1 Sol", note: "OpenAI", mark: OpenAIMark },
  {
    id: "gemini-4-argon",
    name: "Gemini 4 Argon",
    note: "Google",
    mark: GeminiMark,
  },
  {
    id: "mistral-large-4",
    name: "Mistral Large 4",
    note: "Mistral AI",
    mark: MistralMark,
  },
];

const postgres = { mark: PostgresMark, color: "#4169E1" };

const sourceAlterTable: ChatSource = {
  ...postgres,
  title: "PostgreSQL 17: ALTER TABLE",
  url: "https://www.postgresql.org/docs/17/sql-altertable.html",
  snippet:
    "Validating a constraint takes only a SHARE UPDATE EXCLUSIVE lock, and SET NOT NULL skips the table scan when a valid CHECK constraint already proves no NULL can exist.",
};

const sourceLocking: ChatSource = {
  ...postgres,
  title: "PostgreSQL 17: Explicit locking",
  url: "https://www.postgresql.org/docs/17/explicit-locking.html",
  snippet:
    "SHARE UPDATE EXCLUSIVE protects a table against concurrent schema changes and VACUUM runs. It does not conflict with the ROW EXCLUSIVE lock that writes take.",
};

const sourceClientConfig: ChatSource = {
  ...postgres,
  title: "PostgreSQL 17: Client connection defaults",
  url: "https://www.postgresql.org/docs/17/runtime-config-client.html",
  snippet:
    "lock_timeout aborts any statement that waits longer than the given time while trying to acquire a lock.",
};

const sourceCreateIndex: ChatSource = {
  ...postgres,
  title: "PostgreSQL 17: CREATE INDEX",
  url: "https://www.postgresql.org/docs/17/sql-createindex.html",
  snippet:
    "With CONCURRENTLY, PostgreSQL builds the index without taking any locks that prevent concurrent inserts, updates or deletes on the table.",
};

const sourceStrongMigrations: ChatSource = {
  mark: GitHubMark,
  title: "strong_migrations: Setting NOT NULL on an existing column",
  url: "https://github.com/ankane/strong_migrations",
  snippet:
    "Add a check constraint without validating existing rows, validate it in a separate step, then set NOT NULL.",
};

interface SampleScenario {
  id: string;
  match: RegExp;
  title: string;
  reasoning: string;
  seconds: number;
  tool?: ChatTool;
  sources?: ChatSource[];
  text: string;
  /** First line swapped in when the same prompt is retried. */
  retryLead?: string;
  /** Message the first run fails with, so Retry has something to recover from. */
  failFirst?: string;
}

const sampleEstimate: SampleScenario = {
  id: "estimate",
  match: /how long|estimate|backfill take|per batch|duration/i,
  title: "Backfill estimate",
  reasoning:
    "Use the real row count rather than the planner estimate, then multiply the batch count by a realistic time per batch, including a pause for the replicas.",
  seconds: 2,
  tool: {
    id: "count",
    name: "Queried orders",
    activeName: "Querying orders",
    status: "done",
    summary: "40,213,880 rows",
    icon: "database",
    ...postgres,
    input: ["SELECT count(*) FROM orders;"],
    output: "40,213,880",
  },
  text: `About 23 minutes. The table has 40,213,880 rows, so 5,000 rows per batch makes 8,043 batches.

- **Per batch:** about 120 ms for the update and a 50 ms pause so replicas keep up
- **Total:** 8,043 \xd7 170 ms ≈ 1,367 s, or just under 23 minutes
- **Lag:** if replication lag passes 5 s, double the pause instead of shrinking the batch

Walk the primary key in ranges, so every batch uses the index and never rescans finished rows:

\`\`\`sql
UPDATE orders o
SET region = c.region
FROM customers c
WHERE c.id = o.customer_id
  AND o.id >= $1 AND o.id < $1 + 5000
  AND o.region IS NULL;
\`\`\``,
  retryLead: "Just under 23 minutes, at about 170 ms for each of the 8,043 batches.",
};

const sampleLag: SampleScenario = {
  id: "lag",
  match: /\blag\b|replica/i,
  title: "Replication lag",
  reasoning:
    "Read the replay delay on the replica itself, then compare it with the threshold the backfill should pause at.",
  seconds: 2,
  tool: {
    id: "lag",
    name: "Queried replica-eu-2",
    activeName: "Querying replica-eu-2",
    status: "done",
    summary: "0.4 s behind",
    icon: "database",
    ...postgres,
    input: ["SELECT now() - pg_last_xact_replay_timestamp() AS lag;"],
    output: "00:00:00.412",
  },
  failFirst: "Could not reach replica-eu-2. The connection timed out after 10 seconds.",
  text: `replica-eu-2 is **0.4 seconds** behind the primary, well inside a safe range for a batched backfill.

- **Replay lag:** 0.4 s
- **Received but not replayed:** 2.1 MB of WAL
- **Rule of thumb:** pause the backfill when lag passes 5 s, and resume once it drops under 1 s`,
};

const sampleVerify: SampleScenario = {
  id: "verify",
  match: /$^/,
  title: "",
  reasoning:
    "This preview only knows the orders migration, so answer with the step that usually comes next: checking the backfill before release.",
  seconds: 1,
  text: "In this preview I only know the `orders` migration, so here is the step that usually comes next: check the backfill before you ship.\n\n```sql\nSELECT count(*) FROM orders WHERE region IS NULL;\n\nSELECT conname, convalidated FROM pg_constraint\nWHERE conrelid = 'orders'::regclass;\n```\n\nYou want zero rows without a region, and `convalidated` set to true for the check.",
};

const sampleScenarios: SampleScenario[] = [
  sampleLag,
  {
    id: "rollback",
    match: /roll ?back|undo|revert/i,
    title: "Rollback plan",
    reasoning:
      "Each step is reversible on its own, and the column can stay until the app stops reading it.",
    seconds: 2,
    text: "Each step can be undone on its own, and none of them loses data.\n\n1. **Before `SET NOT NULL`:** drop the check constraint. Writes never noticed it.\n2. **After `SET NOT NULL`:** run `ALTER COLUMN region DROP NOT NULL`, which is instant.\n3. **The column itself:** leave it in place until the app stops reading it, then drop it in a later release.\n\nKeep `region IS NULL` in the backfill's `WHERE` clause, so a rerun after a rollback only touches the rows it missed.",
    retryLead:
      "Every step is reversible, and you can undo them in reverse order without losing data.",
  },
  {
    id: "index",
    match: /index/i,
    title: "Index on region",
    reasoning:
      "A plain CREATE INDEX blocks writes for the whole build. CONCURRENTLY avoids that at the cost of a slower build.",
    seconds: 3,
    tool: {
      id: "search-index",
      name: "Searched the web",
      activeName: "Searching the web",
      status: "done",
      summary: "1 source",
      icon: "search",
      input: ["postgres 17 create index concurrently"],
    },
    sources: [sourceCreateIndex],
    text: "Build it with `CREATE INDEX CONCURRENTLY`, so writes keep flowing while it builds. [1]\n\n```sql\nCREATE INDEX CONCURRENTLY orders_region_idx ON orders (region);\n```\n\nIt takes longer than a normal build and cannot run inside a transaction block. If it fails, it leaves an invalid index behind: drop it and run the build again.",
  },
  sampleEstimate,
  {
    id: "add-column",
    match:
      /not null|non-null|nonnull|add (a |the )?(\w+ )?column|without (blocking|downtime|locking)/i,
    title: "Add region to orders",
    reasoning:
      "A NOT NULL column with no default fails on existing rows, and setting it on a filled column scans 40M rows under an exclusive lock. Safer path: nullable column, batched backfill, a NOT VALID check, validation under a weaker lock, then SET NOT NULL, which can skip the scan. Confirm the lock levels in the docs.",
    seconds: 4,
    tool: {
      id: "search",
      name: "Searched the web",
      activeName: "Searching the web",
      status: "done",
      summary: "4 sources",
      icon: "search",
      input: ["postgres 17 set not null without table scan", "validate constraint lock level"],
    },
    sources: [sourceAlterTable, sourceLocking, sourceStrongMigrations, sourceClientConfig],
    text: "Split it into four short steps, so no single statement holds a heavy lock for long.\n\n1. **Add the column as nullable.** With no default, this only touches the catalog and returns at once.\n2. **Backfill in batches** of about 5,000 rows, committing each batch so transactions stay short and autovacuum keeps up.\n3. **Add a `NOT VALID` check, then validate it.** Validation scans the table under a `SHARE UPDATE EXCLUSIVE` lock, so reads and writes keep flowing. [1][2]\n4. **Set `NOT NULL`.** Postgres sees the validated check and skips the full scan, so this lock lasts milliseconds. [1][3]\n\n```sql\nALTER TABLE orders ADD COLUMN region text;\n\nALTER TABLE orders ADD CONSTRAINT orders_region_not_null\n  CHECK (region IS NOT NULL) NOT VALID;\n\nALTER TABLE orders VALIDATE CONSTRAINT orders_region_not_null;\nALTER TABLE orders ALTER COLUMN region SET NOT NULL;\nALTER TABLE orders DROP CONSTRAINT orders_region_not_null;\n```\n\nRun each `ALTER` with a short `lock_timeout`, such as `2s`, so a statement stuck behind a long query gives up instead of queueing every write behind it. [4]",
    retryLead: "Do it in four steps, each holding a heavy lock for only a moment.",
  },
];

const pickScenario = (prompt: string) =>
  sampleScenarios.find((scenario) => scenario.match.test(prompt)) ?? sampleVerify;

/** Titles the conversation from the question: the matched scenario name, else its first six words. */
function deriveTitle(prompt: string) {
  const titled = pickScenario(prompt).title;
  if (titled) return titled;
  const trimmed = prompt
    .replace(/[`*?.!]+/g, "")
    .trim()
    .split(/\s+/)
    .slice(0, 6)
    .join(" ");
  return trimmed.length > 40 ? `${trimmed.slice(0, 38)}…` : trimmed || "New chat";
}

/** Prompts the empty state offers before the first message. */
export const sampleSuggestions: ChatSuggestion[] = [
  {
    label: "Add a NOT NULL column without downtime",
    prompt: "How do I add a NOT NULL column to a 40M row table without blocking writes?",
    icon: "database",
  },
  {
    label: "Estimate a backfill for 40M rows",
    prompt: "How long will a backfill of 40M rows take at 5,000 rows per batch?",
    icon: "timer",
  },
  { label: "Check replication lag on replica-eu-2", icon: "activity" },
];

/** Conversations the sample title menu lists. */
export const sampleHistory: AiChatHistoryItem[] = [
  {
    id: "partition-events",
    title: "Partition the events table",
    group: "今天",
    messages: [
      {
        role: "user",
        content:
          "Should we partition `events` by month or by week? It grows by about 90M rows a month.",
      },
      {
        role: "assistant",
        model: "claude-opus-5-5",
        thoughtFor: 3,
        reasoning:
          "At 90M rows a month the main costs are vacuum time and retention deletes. Monthly partitions keep both cheap without a large partition count.",
        content:
          "By month. At about 90M rows a month, each partition stays small enough for quick vacuums and index builds, and the partition count stays low.\n\n- **Retention:** dropping a month is one `DETACH PARTITION` and a `DROP TABLE`, with no bulk delete\n- **Queries:** filters on `created_at` prune to one or two partitions\n- **Weekly** partitions only pay off once a single month gets slow to vacuum",
      },
    ],
  },
  {
    id: "status-page",
    title: "Status page incident draft",
    group: "更早",
    messages: [
      {
        role: "user",
        content:
          "Draft a status page update for the checkout slowdown on October 14. It was resolved at 15:40 UTC.",
      },
      {
        role: "assistant",
        model: "claude-sonnet-5-5",
        thoughtFor: 2,
        reasoning:
          "Lead with the impact and the time window, say plainly that no payment was lost, then the cause and the fix.",
        content: `**Resolved: slower checkout**

Between 14:55 and 15:40 UTC on October 14, some customers saw checkout take longer than usual. No payment was lost or charged twice. A database migration held a lock for longer than expected; we stopped it, and checkout recovered at 15:40 UTC.

We are adding lock timeouts to every migration, so a schema change cannot hold up checkout again.`,
      },
    ],
  },
  {
    id: "churn-themes",
    title: "Churn interview themes",
    group: "更早",
    messages: [
      {
        role: "user",
        content: "Summarize the themes from the 12 churn interviews in three bullets.",
      },
      {
        role: "assistant",
        model: "gpt-6-1-sol",
        thoughtFor: 5,
        reasoning:
          "Group the notes by the reason each customer gave first, then count how many interviews mention each.",
        content: `- **Setup took too long:** 7 of 12 never finished connecting their data in the first week
- **Pricing jumped at 10 seats:** 4 left at renewal when the team plan started
- **Exports were missing:** 3 needed CSV exports for finance and moved to a tool that had them`,
      },
    ],
  },
];

const SUGGESTION_ICONS = {
  database: Database,
  timer: Timer,
  activity: Activity,
  search: Search,
} as const;

/* ----------------------------------------------------------- thread helpers */

const EMPTY_THREAD: Thread = { root: null, turns: {} };

function newReply(id: string, model: string): ThreadReply {
  return {
    id,
    model,
    status: "thinking",
    text: "",
    shown: 0,
    streamDone: false,
    steering: EMPTY_STEERING_STATE,
    activity: [],
    tools: [],
    publicTools: [],
    approvals: [],
    sources: [],
    refs: [],
    feedback: null,
  };
}

/** Walks the linked list of turns and returns the active version of each, in order. */
function visibleTurns(thread: Thread) {
  const out: Array<{ turn: TurnRecord; version: TurnVersion }> = [];
  const seen = new Set<string>();
  let cursor = thread.root;
  while (cursor && thread.turns[cursor] && !seen.has(cursor)) {
    seen.add(cursor);
    const turn = thread.turns[cursor];
    const version = turn.versions[turn.active];
    out.push({ turn, version });
    cursor = version.next;
  }
  return out;
}

function replyToMessage(reply: ThreadReply): AiChatMessage {
  return {
    id: reply.id,
    role: "assistant",
    content: reply.text.slice(0, reply.shown),
    model: reply.model,
    tools: reply.tools,
    sources: reply.sources,
    refs: reply.refs,
    status: reply.status === "stopped" ? "stopped" : reply.status === "error" ? "error" : "done",
    error: reply.error,
  };
}

/** Turns a plain message list into the linked turn list the component walks. */
function threadFromMessages(messages: AiChatMessage[], model: string, prefix: string): Thread {
  const turns: Record<string, TurnRecord> = {};
  let root: string | null = null;
  let last: TurnVersion | null = null;
  let index = 0;

  for (const message of messages) {
    if (message.role === "user") {
      const turnId = `${prefix}-t${index}`;
      const version: TurnVersion = {
        id: `${prefix}-v${index}`,
        prompt: message.content,
        attachments: message.attachments,
        meta: message.meta,
        reply: newReply(`${prefix}-r${index}`, model),
        next: null,
      };
      turns[turnId] = { id: turnId, versions: [version], active: 0 };
      if (last) last.next = turnId;
      else root = turnId;
      last = version;
      index += 1;
    } else if (last) {
      last.reply = {
        ...last.reply,
        id: message.id ?? last.reply.id,
        model: message.model ?? model,
        status: message.status ?? "done",
        text: message.content,
        shown: message.content.length,
        streamDone: true,
        team: message.team,
        resumed: message.resumed,
        tools: message.tools ?? [],
        steering: EMPTY_STEERING_STATE,
        activity: [],
        publicTools: [],
        approvals: [],
        sources: message.sources ?? [],
        refs: message.refs ?? [],
        error: message.error,
      };
    }
  }

  return { root, turns };
}

function withTurn(
  thread: Thread,
  turnId: string,
  update: (turn: TurnRecord) => TurnRecord,
): Thread {
  const turn = thread.turns[turnId];
  return turn ? { ...thread, turns: { ...thread.turns, [turnId]: update(turn) } } : thread;
}

function withReply(
  thread: Thread,
  turnId: string,
  versionId: string,
  update: (reply: ThreadReply) => ThreadReply,
): Thread {
  return withTurn(thread, turnId, (turn) => ({
    ...turn,
    versions: turn.versions.map((version) =>
      version.id === versionId ? { ...version, reply: update(version.reply) } : version,
    ),
  }));
}

/** Appends a turn after the last visible one, so the chain stays linear. */
function appendTurn(thread: Thread, turn: TurnRecord): Thread {
  const turns = { ...thread.turns, [turn.id]: turn };
  const visible = visibleTurns(thread);
  const last = visible[visible.length - 1];
  if (!last) return { root: turn.id, turns };
  const previous = turns[last.turn.id];
  turns[previous.id] = {
    ...previous,
    versions: previous.versions.map((version, index) =>
      index === previous.active ? { ...version, next: turn.id } : version,
    ),
  };
  return { root: thread.root, turns };
}

/* -------------------------------------------------------- sample responder */

/** Scripted responder the preview streams when no `respond` prop is given. */
export function createSampleResponder(): ChatRespond {
  const runs = new Map<string, number>();

  return async function* respond(messages, { signal }) {
    const prompt =
      [...messages].reverse().find((message) => message.role === "user")?.content ?? "";
    const scenario = pickScenario(prompt);
    const run = runs.get(scenario.id) ?? 0;
    runs.set(scenario.id, run + 1);

    for (const chunk of chunkText(scenario.reasoning, 34)) {
      await sleep(110, signal);
      if (signal.aborted) return;
      yield { type: "reasoning", delta: chunk };
    }

    yield { type: "reasoning-end", seconds: scenario.seconds };

    if (scenario.tool) {
      yield {
        type: "tool",
        tool: {
          ...scenario.tool,
          status: "running",
          summary: undefined,
          output: undefined,
        },
      };
      await sleep(scenario.failFirst && run === 0 ? 1400 : 850, signal);
      if (signal.aborted) return;

      if (scenario.failFirst && run === 0) {
        yield {
          type: "tool",
          tool: {
            ...scenario.tool,
            status: "error",
            name: scenario.tool.activeName ?? scenario.tool.name,
            summary: "Timed out",
            output: undefined,
          },
        };
        yield { type: "error", message: scenario.failFirst };
        return;
      }

      yield {
        type: "tool",
        tool: { ...scenario.tool, sources: scenario.sources },
      };
    }

    if (scenario.sources) yield { type: "sources", sources: scenario.sources };

    const text =
      run > 0 && scenario.retryLead
        ? scenario.text.replace(/^[^\n]+/, scenario.retryLead)
        : scenario.text;

    await sleep(120, signal);
    for (const chunk of chunkText(text, 42)) {
      if (signal.aborted) return;
      yield { type: "text", delta: chunk };
      await sleep(18, signal);
    }
  };
}

/* ------------------------------------------------------------------- chat */

const DEMO_CHAT = "chat-demo";
let uid = 0;
const nextId = (prefix: string) => `${prefix}-${Date.now().toString(36)}${(uid++).toString(36)}`;

const DEMO_PROMPT =
  "We need a non-null `region` column on our 40M row `orders` table in Postgres 17. How do we add it without blocking writes?";

/** 围栏行，逐字揭示时整行跳过 */
const FENCE_LINE = /^\s*(```|~~~)/;

/** 空白字符，揭示只在词边界停 */
const isSpace = (char: string) => char === " " || char === "\n" || char === "\t";

/** 下一个词的起点：先跳过空白，再走过词尾 */
function nextWord(text: string, from: number) {
  let index = from;
  while (index < text.length && isSpace(text[index])) index += 1;
  while (index < text.length && !isSpace(text[index])) index += 1;
  return index;
}

/** Where the reveal stops next: whole words, never inside a code fence or a bare list marker. */
function revealNext(text: string, shown: number, words: number, streamDone: boolean) {
  let next = shown;
  for (let step = 0; step < words && next < text.length; step += 1) next = nextWord(text, next);

  if (next >= text.length && !streamDone) {
    let end = text.length;
    while (end > shown && !isSpace(text[end - 1])) end -= 1;
    next = end;
  }
  if (next <= shown) return shown;

  for (let attempt = 0; attempt < 4; attempt += 1) {
    const lineStart = text.lastIndexOf("\n", next - 1) + 1;
    const lineEnd = text.indexOf("\n", lineStart);
    const stop = lineEnd === -1 ? text.length : lineEnd;

    if (FENCE_LINE.test(text.slice(lineStart, stop))) {
      if (lineEnd !== -1) return Math.max(next, lineEnd + 1);
      return streamDone ? text.length : Math.max(shown, lineStart);
    }

    if (/^\s*(\d+\.|[-*]|#{1,4})\s*$/.test(text.slice(lineStart, next))) {
      const step = nextWord(text, next);
      if (step >= text.length && !streamDone) return Math.max(shown, lineStart);
      next = step;
      continue;
    }

    break;
  }

  return next;
}

/** The chat itself: header, thread, composer and the status region screen readers follow. */
export function AiChat({
  models = sampleModels,
  respond,
  suggestions = sampleSuggestions,
  greeting = "What are we working on?",
  placeholder = "Ask anything",
  initialMessages,
  title: titleProp,
  history,
  defaultModel,
  selectedModel,
  defaultEffort,
  preferences,
  autoPlay,
  onFeedback,
  onModelChange,
  onNewChat,
  onPrefsChange,
  onOpenSettings,
  onSelectChat,
  renderRefs,
  onApprovalDecision,
  onActivityChange,
  captureMeta,
  pausedContent,
  chatId,
  composerScope,
  composerBanner,
  slashItems,
  onSlashSelect,
  onSlashMenuOpenChange,
  onRegisterComposerFocus,
  onRegisterTimelineOpener,
  draftRequest,
  onStudioApplied,
  onLocatePreview,
  onReloadStudioLayer,
  resolveFileName,
  hasVisualConsent = false,
  evaluateVisualPrompt,
  onAuthorizeVisualOnce,
  onVerifySession,
  className,
}: AiChatProps) {
  const archive = useContext(RunArchive);
  const reduced = useReduced();
  const playing = autoPlay ?? (!respond && !initialMessages?.length);
  const simulated = !respond;
  const responder = useMemo(() => respond ?? createSampleResponder(), [respond]);

  const [localModel, setModelId] = useState(() => defaultModel ?? models[0]?.id ?? "");
  const modelId = selectedModel ?? localModel;
  const [localEffort, setLocalEffort] = useState<ChatEffort>(defaultEffort ?? "balanced");
  const effort = preferences?.effort ?? localEffort;
  function changeEffort(next: ChatEffort) {
    if (!preferences) setLocalEffort(next);
    onPrefsChange?.({ effort: next });
  }
  const model = models.find((item) => item.id === modelId) ?? models[0];
  const hasSendableModel = canSendWithModels({ simulated, models, selectedModelId: modelId });
  const resolveModel = useCallback(
    (id: string) => resolveChatModel(id, models, makeFallbackModel, { simulated, sampleModels }),
    [models, simulated],
  );

  const [seeded, setChats] = useState<Chat[]>(() => {
    const earlier = (history ?? (respond || initialMessages ? [] : sampleHistory)).map((item) => ({
      id: item.id,
      title: item.title,
      group: item.group ?? "更早",
      thread: threadFromMessages(item.messages, defaultModel ?? models[0]?.id ?? "", item.id),
    }));

    const fallbackModel = defaultModel ?? models[0]?.id ?? "";
    let current: Chat;
    if (initialMessages?.length) {
      const firstUser = initialMessages.find((message) => message.role === "user")?.content ?? "";
      current = {
        id: chatId ?? "chat-current",
        title: titleProp ?? deriveTitle(firstUser),
        group: "今天",
        thread: threadFromMessages(initialMessages, fallbackModel, "initial"),
      };
    } else if (playing) {
      current = {
        id: DEMO_CHAT,
        title: titleProp ?? deriveTitle(DEMO_PROMPT),
        group: "今天",
        thread: threadFromMessages([{ role: "user", content: DEMO_PROMPT }], fallbackModel, "demo"),
      };
    } else {
      current = {
        id: chatId ?? "chat-new",
        title: titleProp ?? "",
        group: "今天",
        thread: EMPTY_THREAD,
      };
    }

    // 首次打开时历史可能已就绪，当前会话的线程只保留一次。
    return [current, ...earlier.filter((item) => item.id !== current.id)];
  });

  // 会话列表是异步到的：后到的历史并进列表，只补还没有的 id，已开的会话不被覆盖
  const chats = useMemo(() => {
    if (!history?.length) return seeded;
    const known = new Set(seeded.map((item) => item.id));
    const missing = history.filter((item) => !known.has(item.id));
    if (!missing.length) return seeded;
    const fallback = defaultModel ?? models[0]?.id ?? "";
    return [
      ...seeded,
      ...missing.map((item) => ({
        id: item.id,
        title: item.title,
        group: item.group ?? "更早",
        thread: threadFromMessages(item.messages, fallback, item.id),
      })),
    ];
  }, [seeded, history, defaultModel, models]);

  const [activeId, setActiveId] = useState(() => chats[0].id);
  const chatsRef = useRef(chats);
  // 列表可能在挂载后才变长，引用要跟着更新；用 useLayoutEffect 保证提交后同步生效，
  // 避免 finish() 的 240ms 定时器或紧随其后的交互读到旧 ref 覆盖回退。
  useLayoutEffect(() => {
    chatsRef.current = chats;
  }, [chats]);
  const activeRef = useRef(activeId);
  useLayoutEffect(() => {
    activeRef.current = activeId;
  }, [activeId]);
  // 按会话 ID 隔离未发送草稿与附件，切换会话不串写；切换项目时组件按 projectId 重挂自然清空
  const [drafts, setDrafts] = useState<Record<string, SessionDraft<ChatAttachment>>>({});
  const draftsRef = useRef(drafts);
  useLayoutEffect(() => {
    draftsRef.current = drafts;
  }, [drafts]);
  const currentDraft = drafts[activeId] ?? { text: "", attachments: [] };
  const input = currentDraft.text;
  const attachments = currentDraft.attachments;
  const setInputFor = useCallback((targetId: string, nextText: string) => {
    setDrafts((prev) => {
      const existing = prev[targetId] ?? { text: "", attachments: [] };
      if (existing.text === nextText) return prev;
      if (!nextText && existing.attachments.length === 0) {
        if (!(targetId in prev)) return prev;
        const copy = { ...prev };
        delete copy[targetId];
        return copy;
      }
      return { ...prev, [targetId]: { ...existing, text: nextText } };
    });
  }, []);
  const setInput = useCallback(
    (nextText: string) => setInputFor(activeRef.current, nextText),
    [setInputFor],
  );
  const [steeringSending, setSteeringSending] = useState(false);
  const steeringInFlightRef = useRef(false);
  const [steeringNotice, setSteeringNotice] = useState<string | null>(null);
  const lastFailedSteeringRef = useRef<{
    sessionId: string;
    runId: string;
    clientId: string;
    content: string;
  } | null>(null);
  const setAttachments = useCallback(
    (next: ChatAttachment[] | ((current: ChatAttachment[]) => ChatAttachment[])) => {
      const targetId = activeRef.current;
      setDrafts((prev) => {
        const existing = prev[targetId] ?? { text: "", attachments: [] };
        const resolved = typeof next === "function" ? next(existing.attachments) : next;
        if (!existing.text && resolved.length === 0) {
          if (!(targetId in prev)) return prev;
          const copy = { ...prev };
          delete copy[targetId];
          return copy;
        }
        return { ...prev, [targetId]: { ...existing, attachments: resolved } };
      });
    },
    [],
  );
  const [missingModelRequested, setMissingModelRequested] = useState(false);
  const showMissingModel = missingModelRequested && !hasSendableModel;
  const onStudioAppliedRef = useRef(onStudioApplied);
  useEffect(() => {
    onStudioAppliedRef.current = onStudioApplied;
  }, [onStudioApplied]);

  // 次级入口起草一句话：写入当前会话草稿并聚焦输入框，绝不自动代发
  const handledDraftSeqRef = useRef(0);
  useEffect(() => {
    if (!draftRequest || draftRequest.seq === handledDraftSeqRef.current) return;
    handledDraftSeqRef.current = draftRequest.seq;
    const targetId = activeRef.current;
    let nextCaret = draftRequest.text.length;
    setDrafts((prev) => {
      const existing = prev[targetId] ?? { text: "", attachments: [] };
      const applied = applyDraftPrefix(existing.text, draftRequest.text);
      nextCaret = applied.caret;
      return { ...prev, [targetId]: { ...existing, text: applied.text } };
    });
    requestAnimationFrame(() => {
      const area = inputRef.current;
      if (!area || !area.isConnected || area.disabled) return;
      area.focus({ preventScroll: true });
      const pos = Math.min(nextCaret, area.value.length);
      area.setSelectionRange(pos, pos);
    });
  }, [draftRequest]);
  const [timelineTarget, setTimelineTarget] = useState<TimelineTarget | null>(null);
  const timelineTriggerRef = useRef<HTMLElement | null>(null);
  const [stream, setStream] = useState<ActiveStream | null>(null);
  // The stream identity has to survive a timer closure, so the loop reads the ref, not the render.
  const streamRef = useRef<ActiveStream | null>(null);
  // 仅短驻内存的局部选区 Blob URL 登记表：切轮/重试/卸载立即 revoke，绝不入历史或跨轮泄漏
  const cropBlobUrlsRef = useRef<Map<string, string>>(new Map());
  const pendingCropRef = useRef<{ versionId: string; url: string | null } | null>(null);

  // 同步外部会话切换、标题更新与延迟到达的历史消息，但不销毁重挂载正在进行的对话实例，
  // 避免首轮 done 时把刚跑完的研究轨迹与审批结果卡闪没。
  const syncSignature = `${chatId ?? ""}|${titleProp ?? ""}|${initialMessages?.[0]?.id ?? ""}|${initialMessages?.length ?? 0}|${stream ? "1" : "0"}`;
  const [lastSync, setLastSync] = useState(syncSignature);
  if (syncSignature !== lastSync) {
    setLastSync(syncSignature);
    if (chatId) {
      const currentActive = seeded.find((item) => item.id === activeId);
      const existingExact = seeded.find((item) => item.id === chatId);
      const isLocalDraft =
        currentActive != null &&
        (currentActive.id === "chat-new" || currentActive.id.startsWith("chat-")) &&
        !history?.some((item) => item.id === currentActive.id);
      const streamingDraft = isLocalDraft && stream?.chatId === currentActive.id;
      const shouldPromoteDraft =
        isLocalDraft &&
        (!existingExact || (currentActive.thread.root != null && !existingExact.thread.root));

      if (shouldPromoteDraft) {
        if (streamingDraft) {
          // 揭示时钟仍在跑：先更新标题，等 stream 结束后再把草稿 id 切为正式 session id
          if (titleProp && currentActive.title !== titleProp) {
            setChats((prev) =>
              prev.map((item) =>
                item.id === currentActive.id ? { ...item, title: titleProp } : item,
              ),
            );
          }
        } else {
          setChats((prev) =>
            prev
              .filter((item) => item.id !== chatId || item.id === currentActive.id)
              .map((item) => {
                if (item.id !== currentActive.id) return item;
                const shouldHydrate = !item.thread.root && Boolean(initialMessages?.length);
                return {
                  ...item,
                  id: chatId,
                  title: titleProp || item.title,
                  thread: shouldHydrate
                    ? threadFromMessages(initialMessages ?? [], modelId, chatId)
                    : item.thread,
                };
              }),
          );
          if (currentActive.id !== chatId) {
            setDrafts((prev) => {
              const saved = prev[currentActive.id];
              if (!saved) return prev;
              const copy = { ...prev };
              delete copy[currentActive.id];
              if (!copy[chatId]) copy[chatId] = saved;
              return copy;
            });
            setTimelineTarget((prev) =>
              prev && prev.sessionId === currentActive.id ? { ...prev, sessionId: chatId } : prev,
            );
          }
          setActiveId(chatId);
        }
      } else if (existingExact) {
        setChats((prev) =>
          prev.map((item) => {
            if (item.id !== chatId) return item;
            const shouldHydrate =
              !item.thread.root && stream?.chatId !== item.id && Boolean(initialMessages?.length);
            const nextTitle = titleProp || item.title;
            if (!shouldHydrate && nextTitle === item.title) return item;
            return {
              ...item,
              title: nextTitle,
              thread: shouldHydrate
                ? threadFromMessages(initialMessages ?? [], modelId, chatId)
                : item.thread,
            };
          }),
        );
        if (activeId !== chatId && stream?.chatId !== activeId) setActiveId(chatId);
      } else {
        const nextChat: Chat = {
          id: chatId,
          title: titleProp ?? "",
          group: "今天",
          thread: initialMessages?.length
            ? threadFromMessages(initialMessages, modelId, chatId)
            : EMPTY_THREAD,
        };
        setChats((prev) => [nextChat, ...prev]);
        if (stream?.chatId !== activeId) setActiveId(chatId);
      }
    }
  }
  const [live, setLive] = useState({ text: "", n: 0 });
  const [stuck, setStuck] = useState(false);

  const rootRef = useRef<HTMLElement>(null);
  const scrollerRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const pinned = useRef(true);
  const scrollTo = useRef<() => void>(() => {});
  const scrollMemory = useRef(new Map<string, { top: number; bottom: boolean }>());
  const autoplayStep = useRef(playing ? 0 : -1);
  const autoplayTimer = useRef(0);
  const reducedRef = useRef(reduced);
  const inView = useInView(rootRef, { once: true, amount: 0.2 });

  const chat = chats.find((item) => item.id === activeId) ?? chats[0];
  const timelineSessionId = chatId ?? chat.id;
  const turns = visibleTurns(chat.thread);
  const busy = stream?.chatId === chat.id;
  // 按 stream 指向的真实回合版本读取审批、工具与发问快照，确保重试历史回合或编辑重发时不漂移
  const activeVersion =
    stream && stream.chatId === chat.id
      ? chat.thread.turns[stream.turnId]?.versions.find((item) => item.id === stream.versionId)
      : undefined;
  const activeReply = activeVersion?.reply;
  const waitingApproval = Boolean(
    busy && activeReply?.approvals.some((item) => item.status === "pending" && !item.frozen),
  );
  const reconnecting = Boolean(busy && activeReply?.connectionState === "reconnecting");
  const cancelling = Boolean(busy && activeReply?.cancelState === "cancelling");
  const needsVerify = Boolean(turns.some(({ version }) => Boolean(version.reply.verifyNotice)));
  const activeMode = readTurnMeta(activeVersion?.meta)?.mode ?? null;
  const canSteer = Boolean(
    busy &&
    activeReply?.resumable &&
    activeReply.runId &&
    activeMode !== "rag" &&
    activeReply.connectionState !== "reconnecting" &&
    activeReply.connectionState !== "invalid" &&
    activeReply.cancelState !== "cancelling" &&
    activeReply.cancelState !== "settling" &&
    activeReply.cancelState !== "confirmed" &&
    !activeReply.streamDone,
  );
  const activeTools = busy
    ? (activeReply?.publicTools.filter(
        (call) => call.status === "running" || call.status === "approved_pending",
      ).length ?? 0)
    : 0;
  const activeMeta = busy ? activeVersion?.meta : undefined;
  const archiveRows = archive?.rows;
  const sessionArchiveRows = useMemo(
    () => (archiveRows ?? []).filter((row) => row.session_id === timelineSessionId),
    [archiveRows, timelineSessionId],
  );
  const hasTimeline =
    turns.some(
      ({ version }) =>
        Boolean(version.reply.trace) ||
        version.reply.publicTools.length > 0 ||
        Boolean(
          matchArchivedRun(sessionArchiveRows, {
            sessionId: timelineSessionId,
            runId: version.reply.trace?.run_id,
            assistantId: version.reply.assistantId ?? version.reply.id,
          }),
        ),
    ) || sessionArchiveRows.length > 0;
  const timelineRunning = busy || sessionArchiveRows.some((row) => row.status === "running");

  const activeTimelineTarget =
    timelineTarget &&
    (timelineTarget.sessionId === timelineSessionId || timelineTarget.sessionId === chat.id) &&
    !(timelineTarget.runId && archive?.removed.has(timelineTarget.runId))
      ? timelineTarget
      : null;

  const resolvedTimelineTurn = activeTimelineTarget
    ? turns.find(({ turn, version }) => {
        const reply = version.reply;
        if (activeTimelineTarget.runId && reply.trace?.run_id) {
          return reply.trace.run_id === activeTimelineTarget.runId;
        }
        if (activeTimelineTarget.turnId && activeTimelineTarget.versionId) {
          return (
            turn.id === activeTimelineTarget.turnId && version.id === activeTimelineTarget.versionId
          );
        }
        if (activeTimelineTarget.assistantId) {
          return (reply.assistantId ?? reply.id) === activeTimelineTarget.assistantId;
        }
        return false;
      })
    : undefined;

  const resolvedTimelineArchivedRun = activeTimelineTarget
    ? matchArchivedRun(sessionArchiveRows, {
        sessionId: timelineSessionId,
        runId: resolvedTimelineTurn?.version.reply.trace?.run_id ?? activeTimelineTarget.runId,
        assistantId:
          resolvedTimelineTurn?.version.reply.assistantId ?? activeTimelineTarget.assistantId,
      })
    : undefined;

  const resolvedTimelineTurnData: TimelineTurnData | undefined = resolvedTimelineTurn
    ? {
        turnId: resolvedTimelineTurn.turn.id,
        versionId: resolvedTimelineTurn.version.id,
        assistantId:
          resolvedTimelineTurn.version.reply.assistantId ?? resolvedTimelineTurn.version.reply.id,
        trace: resolvedTimelineTurn.version.reply.trace,
        calls: resolvedTimelineTurn.version.reply.publicTools,
        team: resolvedTimelineTurn.version.reply.team,
        resumed: resolvedTimelineTurn.version.reply.resumed,
        live:
          (resolvedTimelineTurn.version.reply.status === "thinking" ||
            resolvedTimelineTurn.version.reply.status === "streaming") &&
          !resolvedTimelineTurn.version.reply.streamDone,
        stopped: resolvedTimelineTurn.version.reply.status === "stopped",
        stopping: Boolean(resolvedTimelineTurn.version.reply.stopping),
        reconnecting: resolvedTimelineTurn.version.reply.connectionState === "reconnecting",
        needsVerify: Boolean(resolvedTimelineTurn.version.reply.verifyNotice),
        steeringSummary: summarizeSteeringForTimeline(resolvedTimelineTurn.version.reply.steering),
        refCount: resolvedTimelineTurn.version.reply.refs.length,
      }
    : undefined;

  const openTimeline = useCallback((next: TimelineTarget, triggerEl?: HTMLElement | null) => {
    timelineTriggerRef.current = triggerEl ?? null;
    setTimelineTarget((prev) => (isSameTimelineTarget(prev, next) ? prev : next));
  }, []);

  const closeTimeline = useCallback(() => {
    setTimelineTarget(null);
  }, []);

  const returnTimelineFocus = useCallback(() => {
    const trigger = timelineTriggerRef.current;
    timelineTriggerRef.current = null;
    if (trigger && trigger.isConnected && !trigger.closest("[hidden]")) {
      trigger.focus({ preventScroll: true });
      return;
    }
    const area = inputRef.current;
    if (area && area.isConnected && !area.disabled && !area.closest("[hidden]")) {
      area.focus({ preventScroll: true });
    }
  }, []);

  const timelineController = useMemo<TimelineController>(
    () => ({
      activeTarget: activeTimelineTarget,
      activeKey: activeTimelineTarget?.key ?? null,
      open: openTimeline,
      close: closeTimeline,
    }),
    [activeTimelineTarget, openTimeline, closeTimeline],
  );

  const activityCbRef = useRef(onActivityChange);
  useEffect(() => {
    activityCbRef.current = onActivityChange;
  }, [onActivityChange]);
  useEffect(() => {
    activityCbRef.current?.({
      busy,
      waitingApproval,
      activeTools,
      reconnecting,
      cancelling,
      needsVerify,
      activeMeta,
      hasTimeline,
      timelineRunning,
    });
  }, [
    busy,
    waitingApproval,
    activeTools,
    reconnecting,
    cancelling,
    needsVerify,
    activeMeta,
    hasTimeline,
    timelineRunning,
  ]);

  const setChatList = useCallback((update: (current: Chat[]) => Chat[]) => {
    chatsRef.current = update(chatsRef.current);
    setChats(chatsRef.current);
  }, []);

  const updateThread = useCallback(
    (chatId: string, update: (thread: Thread) => Thread) =>
      setChatList((current) =>
        current.map((item) =>
          item.id === chatId ? { ...item, thread: update(item.thread) } : item,
        ),
      ),
    [setChatList],
  );

  const findReply = (active: ActiveStream) =>
    chatsRef.current
      .find((item) => item.id === active.chatId)
      ?.thread.turns[active.turnId]?.versions.find((version) => version.id === active.versionId)
      ?.reply;

  const announce = useCallback(
    (text: string) => setLive((current) => ({ text, n: current.n + 1 })),
    [],
  );
  const suffix = simulated ? " (simulated)" : "";

  function stopAutoplay() {
    autoplayStep.current = -1;
    window.clearTimeout(autoplayTimer.current);
  }

  function finish(active: ActiveStream, status: "done" | "error" | "stopped", message?: string) {
    if (streamRef.current !== active) return;
    streamRef.current = null;
    setStream(null);
    announce(
      status === "done"
        ? `Reply finished${suffix}`
        : status === "error"
          ? `Reply failed: ${message}`
          : "Reply stopped",
    );

    window.setTimeout(() => {
      const targetId =
        chatsRef.current.find((item) => item.id === active.chatId)?.id ??
        chatsRef.current.find((item) => Boolean(item.thread.turns[active.turnId]))?.id;
      if (!targetId) return;
      updateThread(targetId, (thread) =>
        withReply(thread, active.turnId, active.versionId, (reply) =>
          reply.marks ? { ...reply, marks: undefined } : reply,
        ),
      );
    }, 240);

    if (status !== "done" || active.chatId !== DEMO_CHAT) return;
    if (autoplayStep.current === 0) {
      autoplayStep.current = 1;
      autoplayTimer.current = window.setTimeout(() => {
        if (
          autoplayStep.current !== 1 ||
          activeRef.current !== DEMO_CHAT ||
          streamRef.current ||
          inputRef.current?.value
        )
          return;
        autoplayStep.current = 2;
        sendRef.current.send("How long will the backfill take at 5,000 rows per batch?", [], true);
      }, 1500);
    } else if (autoplayStep.current === 2) {
      autoplayStep.current = -1;
    }
  }

  async function beginStream(chatId: string, turnId: string, versionId: string, resumeId?: string) {
    const active: ActiveStream = {
      controller: new AbortController(),
      chatId,
      turnId,
      versionId,
      started: performance.now(),
    };
    const { signal } = active.controller;
    streamRef.current = active;
    setStream(active);

    const reply = findReply(active);
    const currentModel = resolveModel(reply?.model ?? modelId);
    announce(`${currentModel.name} 正在回复${suffix}`);

    const patch = (update: (reply: ThreadReply) => ThreadReply) =>
      updateThread(chatId, (thread) => withReply(thread, turnId, versionId, update));

    // 仅当本轮明确开启一次性读图授权且非续跑时，从已渲染的当页局部选区捕获短驻内存缩略图；
    // 只有真实 crop_response 到达才挂上本轮显示，未收到或出错立即 revoke。
    const turnVersion = chatsRef.current
      .find((item) => item.id === chatId)
      ?.thread.turns[turnId]?.versions.find((item) => item.id === versionId);
    const metaRec = turnVersion?.meta as { readingBinding?: ReaderBinding | null } | undefined;
    const visualBinding =
      !resumeId && metaRec?.readingBinding?.visualAllowOnce && metaRec.readingBinding.selection?.box
        ? metaRec.readingBinding.selection
        : null;
    let cropReceived = false;
    let cropAttached = false;
    let streamFinished = false;
    if (pendingCropRef.current?.url) {
      revokeCropPreview(pendingCropRef.current.url);
    }
    pendingCropRef.current = visualBinding ? { versionId, url: null } : null;
    if (visualBinding) {
      void captureLocalSelectionCrop(visualBinding).then((url) => {
        if (!url) return;
        if (signal.aborted || streamFinished) {
          if (cropReceived && !cropAttached) {
            cropAttached = true;
            const prevUrl = cropBlobUrlsRef.current.get(versionId);
            if (prevUrl) revokeCropPreview(prevUrl);
            cropBlobUrlsRef.current.set(versionId, url);
            patch((current) => ({ ...current, cropPreviewUrl: url }));
            return;
          }
          revokeCropPreview(url);
          return;
        }
        if (cropReceived && !cropAttached) {
          cropAttached = true;
          const prevUrl = cropBlobUrlsRef.current.get(versionId);
          if (prevUrl) revokeCropPreview(prevUrl);
          cropBlobUrlsRef.current.set(versionId, url);
          patch((current) => ({ ...current, cropPreviewUrl: url }));
        } else if (pendingCropRef.current?.versionId === versionId) {
          pendingCropRef.current.url = url;
        } else {
          revokeCropPreview(url);
        }
      });
    }

    try {
      if (!simulated && !currentModel.id) {
        throw new Error("尚未配置可用模型，请先前往模型设置完成配置。");
      }
      const thread = chatsRef.current.find((item) => item.id === chatId)?.thread ?? EMPTY_THREAD;
      const history: AiChatMessage[] = [];
      for (const entry of visibleTurns(thread)) {
        history.push({
          id: entry.version.id,
          role: "user",
          content: entry.version.prompt,
          attachments: entry.version.attachments,
          meta: entry.version.meta,
        });
        if (entry.turn.id === turnId) break;
        history.push(replyToMessage(entry.version.reply));
      }

      const syncSteering = (sid: string, rid: string) => {
        void api
          .listSteering(sid, rid, AbortSignal.timeout(5000))
          .then((items) => {
            patch((current) => {
              if (current.runId && current.runId !== rid) return current;
              const nextSteering = reconcileSteeringHistory(current.steering, items, rid);
              let nextActivity = current.activity;
              for (const item of nextSteering.entries) {
                nextActivity = appendActivityEvent(nextActivity, {
                  type: "steering_entry",
                  entryKey: item.key,
                });
              }
              return {
                ...current,
                steering: nextSteering,
                activity: nextActivity,
              };
            });
          })
          .catch(() => {});
      };

      for await (const event of responder(history, {
        signal,
        model: currentModel,
        resumeId,
      })) {
        if (signal.aborted || streamRef.current !== active) return;

        if (event.type === "run_started") {
          patch((current) => ({
            ...current,
            runId: event.run_id,
            runSessionId: event.session_id,
            resumable: event.resumable,
            connectionState: "live",
          }));
        } else if (event.type === "trace") {
          patch((current) => {
            if (current.runId && event.run.run_id !== current.runId) return current;
            if (current.runSessionId && event.run.session_id !== current.runSessionId) {
              return current;
            }
            return {
              ...current,
              runId: current.runId ?? event.run.run_id,
              runSessionId: current.runSessionId ?? event.run.session_id,
              resumed: !!resumeId,
              trace: mergeTrace(current.trace, event),
            };
          });
        } else if (event.type === "progress") {
          patch((current) => ({
            ...current,
            activity: appendActivityEvent(current.activity, {
              type: "progress",
              call_id: event.call_id,
              message: event.message,
            }),
          }));
        } else if (event.type === "crop_response") {
          cropReceived = true;
          let attachedUrl: string | undefined;
          if (pendingCropRef.current?.versionId === versionId && pendingCropRef.current.url) {
            attachedUrl = pendingCropRef.current.url;
            pendingCropRef.current = null;
            cropAttached = true;
            const prevUrl = cropBlobUrlsRef.current.get(versionId);
            if (prevUrl) revokeCropPreview(prevUrl);
            cropBlobUrlsRef.current.set(versionId, attachedUrl);
          }
          patch((current) => ({
            ...current,
            ...(attachedUrl ? { cropPreviewUrl: attachedUrl } : {}),
            activity: appendActivityEvent(current.activity, {
              type: "crop_response",
              page: visualBinding?.page,
            }),
          }));
        } else if (event.type === "steering") {
          patch((current) => {
            if (current.runId && event.run_id !== current.runId) return current;
            return {
              ...current,
              steering: applySteeringSseEvent(current.steering, event, current.runId),
            };
          });
        } else if (event.type === "stream_disconnected") {
          patch((current) => ({
            ...current,
            connectionState: "reconnecting",
            reconnectAttempt: event.attempt,
            approvals: current.approvals.map((item) =>
              item.status === "pending"
                ? {
                    ...item,
                    frozen: true,
                    frozenMessage: "连接断开，操作已冻结；重连并经服务端核验后方可继续。",
                  }
                : item,
            ),
          }));
          announce("连接断开，正在重连补齐输出");
        } else if (event.type === "stream_reconnected") {
          const latest = findReply(active);
          patch((current) => ({
            ...current,
            connectionState: "live",
            reconnectAttempt: undefined,
          }));
          if (
            latest?.runSessionId &&
            latest.runId &&
            latest.steering.entries.some((e) => e.status !== "applied")
          ) {
            syncSteering(latest.runSessionId, latest.runId);
          }
          announce("连接已恢复");
        } else if (event.type === "approval_reverified") {
          const isStudio = event.tool === "propose_studio";
          const parsedPreview = isStudio ? parseStudioPreview(event.preview) : null;
          patch((current) => {
            const updated: AgentApprovalItem = {
              approvalId: event.approval_id,
              callId: event.call_id,
              tool: event.tool,
              arguments: event.arguments,
              reason: event.reason,
              frozen: false,
              frozenMessage: undefined,
              ...(isStudio
                ? {
                    preview: parsedPreview ?? undefined,
                    previewUnsafe: !parsedPreview,
                  }
                : {}),
              status: "pending",
            };
            const exists = current.approvals.some(
              (entry) => entry.approvalId === event.approval_id,
            );
            return {
              ...current,
              approvals: exists
                ? current.approvals.map((entry) =>
                    entry.approvalId === event.approval_id ? updated : entry,
                  )
                : [...current.approvals, updated],
              publicTools: applyPublicToolEvent(current.publicTools, {
                ...event,
                type: "approval_required",
              }),
              activity: appendActivityEvent(current.activity, {
                type: "approval_reverified",
                approval_id: event.approval_id,
                call_id: event.call_id,
              }),
            };
          });
        } else if (event.type === "stream_invalid") {
          const latest = findReply(active);
          patch((current) => ({
            ...current,
            status: "stopped",
            shown: current.text.length,
            streamDone: true,
            stopping: false,
            connectionState: "invalid",
            reconnectAttempt: undefined,
            verifyNotice: {
              reason: event.reason,
              status: event.status,
              message: event.message,
            },
            publicTools: settlePublicToolCalls(current.publicTools, "stopped"),
            approvals: current.approvals.map((item) =>
              item.status === "pending"
                ? {
                    ...item,
                    frozen: true,
                    frozenMessage:
                      event.reason === "approval_expired"
                        ? "审批已失效或原件已变化，未自动执行，请核对最新状态。"
                        : "连接边界已失效，操作已冻结，请核对最新状态。",
                  }
                : item,
            ),
          }));
          if (latest?.runSessionId && latest.runId && latest.steering.entries.length > 0) {
            syncSteering(latest.runSessionId, latest.runId);
          }
          finish(active, "stopped");
          return;
        } else if (event.type === "run_stopped") {
          const latest = findReply(active);
          patch((current) => ({
            ...current,
            status: "stopped",
            shown: current.text.length,
            streamDone: true,
            stopping: false,
            connectionState: "live",
            reconnectAttempt: undefined,
            cancelState: "confirmed",
            cancelMessage: undefined,
            stopSavedCheckpoint: event.savedCheckpoint,
            steering: settleSteeringOnRunEnd(current.steering),
            publicTools: settlePublicToolCalls(current.publicTools, "stopped"),
            approvals: current.approvals.map((item) =>
              item.status === "pending"
                ? { ...item, status: "cancelled", frozen: false, frozenMessage: undefined }
                : item,
            ),
          }));
          if (latest?.runSessionId && latest.runId && latest.steering.entries.length > 0) {
            syncSteering(latest.runSessionId, latest.runId);
          }
          finish(active, "stopped");
          return;
        } else if (event.type === "run_ended") {
          const latest = findReply(active);
          const endMessage =
            event.status === "paused" && event.reason === "timeout"
              ? "运行超时，已保存研究断点，请核对进度或手动继续。"
              : event.status === "disconnected"
                ? "连接中断，请核对历史与研究进度。"
                : "本轮未正常完成，请核对历史与研究进度。";
          patch((current) => ({
            ...current,
            status: "error",
            error: endMessage,
            streamDone: true,
            stopping: false,
            connectionState: "live",
            reconnectAttempt: undefined,
            steering: settleSteeringOnRunEnd(current.steering),
            publicTools: settlePublicToolCalls(current.publicTools, "error"),
            approvals: current.approvals.map((item) =>
              item.status === "pending"
                ? { ...item, status: "cancelled", frozen: false, frozenMessage: undefined }
                : item,
            ),
          }));
          if (latest?.runSessionId && latest.runId && latest.steering.entries.length > 0) {
            syncSteering(latest.runSessionId, latest.runId);
          }
          finish(active, "error", endMessage);
          return;
        } else if (event.type === "saved") {
          const latest = findReply(active);
          patch((current) => ({
            ...current,
            assistantId: event.assistantId,
            team: event.team,
            resumed: !!resumeId || event.resumed,
            stopping: false,
            cancelState: current.cancelState === "settling" ? "idle" : current.cancelState,
            cancelMessage: undefined,
            steering: settleSteeringOnRunEnd(current.steering),
          }));
          if (latest?.runSessionId && latest.runId && latest.steering.entries.length > 0) {
            syncSteering(latest.runSessionId, latest.runId);
          }
        } else if (event.type === "reasoning" || event.type === "reasoning-end") {
          // 原始 reasoning 与历史旧思考事件一律不进入界面、摘要或诊断状态
        } else if (event.type === "tool") {
          patch((current) => ({
            ...current,
            tools: current.tools.some((tool) => tool.id === event.tool.id)
              ? current.tools.map((tool) =>
                  tool.id === event.tool.id ? { ...tool, ...event.tool } : tool,
                )
              : [...current.tools, event.tool],
          }));
        } else if (event.type === "tool_call") {
          patch((current) => ({
            ...current,
            publicTools: applyPublicToolEvent(current.publicTools, event),
            activity: appendActivityEvent(current.activity, {
              type: "tool_call",
              call_id: event.call_id,
            }),
          }));
        } else if (event.type === "tool_result") {
          let appliedEntry: { preview: StudioPreview; acceptedSteps?: number[] } | undefined;
          if (event.name === "propose_studio" && event.ok) {
            const matched = findReply(active)?.approvals.find(
              (entry) => entry.callId === event.call_id,
            );
            if (matched?.preview) {
              appliedEntry = {
                preview: matched.preview,
                acceptedSteps: matched.acceptedSteps,
              };
            }
          }
          patch((current) => ({
            ...current,
            publicTools: applyPublicToolEvent(current.publicTools, event),
            activity: appendActivityEvent(current.activity, {
              type: "tool_result",
              call_id: event.call_id,
            }),
            approvals: current.approvals.map((entry) =>
              entry.callId === event.call_id
                ? {
                    ...entry,
                    result: {
                      ok: event.ok,
                      error: event.error,
                      summary: event.summary,
                    },
                  }
                : entry,
            ),
          }));
          if (appliedEntry) {
            onStudioAppliedRef.current?.(appliedEntry.preview, appliedEntry.acceptedSteps);
          }
        } else if (event.type === "approval_required") {
          const isStudio = event.tool === "propose_studio";
          const parsedPreview = isStudio ? parseStudioPreview(event.preview) : null;
          patch((current) => {
            // 受限预演内容留在对话内审批卡；公开时间线仅记录脱敏后的待确认状态
            const item: AgentApprovalItem = {
              approvalId: event.approval_id,
              callId: event.call_id,
              tool: event.tool,
              arguments: event.arguments,
              reason: event.reason,
              frozen: false,
              frozenMessage: undefined,
              ...(isStudio
                ? {
                    preview: parsedPreview ?? undefined,
                    previewUnsafe: !parsedPreview,
                  }
                : {}),
              status: "pending",
            };
            const approvalExists = current.approvals.some(
              (entry) => entry.approvalId === event.approval_id,
            );
            return {
              ...current,
              approvals: approvalExists
                ? current.approvals.map((entry) =>
                    entry.approvalId === event.approval_id ? item : entry,
                  )
                : [...current.approvals, item],
              publicTools: applyPublicToolEvent(current.publicTools, event),
              activity: appendActivityEvent(current.activity, {
                type: "approval_required",
                approval_id: event.approval_id,
                call_id: event.call_id,
              }),
            };
          });
        } else if (event.type === "approval_resolved") {
          patch((current) => ({
            ...current,
            approvals: current.approvals.map((entry) => {
              if (entry.approvalId !== event.approval_id) return entry;
              const total = entry.preview?.steps.length ?? 0;
              const receiptSteps =
                event.approved && total > 0
                  ? parseAcceptedStepsReceipt(event.accepted_steps, total)
                  : undefined;
              return {
                ...entry,
                status: event.approved ? "approved" : "rejected",
                frozen: false,
                frozenMessage: undefined,
                ...(receiptSteps ? { acceptedSteps: receiptSteps } : {}),
              };
            }),
            publicTools: applyPublicToolEvent(current.publicTools, event),
          }));
        } else if (event.type === "sources") {
          patch((current) => ({ ...current, sources: event.sources }));
        } else if (event.type === "refs") {
          patch((current) => ({ ...current, refs: event.refs }));
        } else if (event.type === "text") {
          patch((current) => ({
            ...current,
            text: current.text + event.delta,
            status: "streaming",
            activity: appendActivityEvent(current.activity, {
              type: "text",
              delta: event.delta,
            }),
          }));
        } else if (event.type === "error") {
          throw new Error(event.message);
        }
      }

      if (signal.aborted || streamRef.current !== active) return;
      patch((current) => ({
        ...current,
        streamDone: true,
        status: current.text ? "streaming" : "done",
      }));
      if (!findReply(active)?.text) finish(active, "done");
    } catch (error) {
      if (signal.aborted || streamRef.current !== active) return;
      const message = error instanceof Error ? error.message : String(error);
      patch((current) => ({
        ...current,
        status: "error",
        error: message,
        text: current.text.slice(0, current.shown),
        marks: undefined,
        streamDone: true,
        stopping: false,
        connectionState: "live",
        steering: settleSteeringOnRunEnd(current.steering),
        tools: current.tools.map((tool) =>
          tool.status === "running" ? { ...tool, status: "error" } : tool,
        ),
        publicTools: settlePublicToolCalls(current.publicTools, "error"),
        approvals: current.approvals.map((item) =>
          item.status === "pending"
            ? { ...item, status: "cancelled", frozen: false, frozenMessage: undefined }
            : item,
        ),
      }));
      finish(active, "error", message);
    } finally {
      streamFinished = true;
      if (pendingCropRef.current?.versionId === versionId) {
        if (pendingCropRef.current.url) {
          revokeCropPreview(pendingCropRef.current.url);
        }
        pendingCropRef.current = null;
      }
    }
  }

  function detachStream() {
    const active = streamRef.current;
    if (!active) return;
    streamRef.current = null;
    setStream(null);
    active.controller.abort();
  }

  function stopReply() {
    const active = streamRef.current;
    if (!active) return;
    const reply = findReply(active);
    const sid = reply?.runSessionId ?? reply?.trace?.session_id;
    const rid = reply?.runId ?? reply?.trace?.run_id;

    // 可续接研究流：绝不用 Abort 代替取消；保持 SSE 连接等待服务端根运行终态确认
    if (reply?.resumable && sid && rid) {
      if (reply.cancelState === "cancelling" || reply.cancelState === "settling") return;
      setSteeringNotice(null);
      updateThread(active.chatId, (thread) =>
        withReply(thread, active.turnId, active.versionId, (current) => ({
          ...current,
          stopping: true,
          cancelState: "cancelling",
          cancelMessage: undefined,
          approvals: current.approvals.map((item) =>
            item.status === "pending"
              ? { ...item, frozen: true, frozenMessage: "正在停止本轮，已暂停审批操作。" }
              : item,
          ),
        })),
      );
      announce("正在停止，等待服务端确认");

      void api
        .cancelRun(sid, rid, AbortSignal.timeout(8000))
        .then(
          () => ({ ok: true as const }),
          (error: unknown) => ({ ok: false as const, error }),
        )
        .then(async (raw) => {
          const outcome = resolveCancelOutcome(raw);
          if (streamRef.current !== active) return;
          if (outcome.kind === "accepted") {
            return;
          }
          if (outcome.kind === "settling") {
            updateThread(active.chatId, (thread) =>
              withReply(thread, active.turnId, active.versionId, (current) => ({
                ...current,
                stopping: false,
                cancelState: "settling",
                cancelMessage: outcome.message,
              })),
            );
            announce(outcome.message);
            return;
          }
          if (outcome.kind === "already_ended") {
            try {
              const detail = await api.runDetail(sid, rid, AbortSignal.timeout(5000));
              if (streamRef.current !== active) return;
              if (isConfirmedStopStatus(detail.status, detail.reason)) {
                const savedCheckpoint = detail.status === "paused" && detail.reason === "cancelled";
                active.controller.abort();
                updateThread(active.chatId, (thread) =>
                  withReply(thread, active.turnId, active.versionId, (current) => ({
                    ...current,
                    trace: detail,
                    status: "stopped",
                    stopping: false,
                    streamDone: true,
                    cancelState: "confirmed",
                    cancelMessage: undefined,
                    stopSavedCheckpoint: savedCheckpoint,
                    steering: settleSteeringOnRunEnd(current.steering),
                    publicTools: settlePublicToolCalls(current.publicTools, "stopped"),
                    approvals: current.approvals.map((item) =>
                      item.status === "pending"
                        ? { ...item, status: "cancelled", frozen: false, frozenMessage: undefined }
                        : item,
                    ),
                  })),
                );
                finish(active, "stopped");
                return;
              }
              if (detail.status === "completed") {
                updateThread(active.chatId, (thread) =>
                  withReply(thread, active.turnId, active.versionId, (current) => ({
                    ...current,
                    trace: detail,
                    stopping: false,
                    cancelState: "settling",
                    cancelMessage: "该轮已在服务端完成，正在同步结果。",
                  })),
                );
                return;
              }
              updateThread(active.chatId, (thread) =>
                withReply(thread, active.turnId, active.versionId, (current) => ({
                  ...current,
                  trace: detail,
                  stopping: false,
                  cancelState: "unconfirmed",
                  cancelMessage: "该轮已结束，请核对最新状态。",
                })),
              );
            } catch {
              if (streamRef.current !== active) return;
              updateThread(active.chatId, (thread) =>
                withReply(thread, active.turnId, active.versionId, (current) => ({
                  ...current,
                  stopping: false,
                  cancelState: "unconfirmed",
                  cancelMessage: "未能确认停止结果，请核对历史记录。",
                })),
              );
            }
            return;
          }
          updateThread(active.chatId, (thread) =>
            withReply(thread, active.turnId, active.versionId, (current) => ({
              ...current,
              stopping: false,
              cancelState: "failed",
              cancelMessage: outcome.message,
              approvals:
                current.connectionState === "reconnecting" || current.connectionState === "invalid"
                  ? current.approvals
                  : current.approvals.map((item) =>
                      item.status === "pending"
                        ? { ...item, frozen: false, frozenMessage: undefined }
                        : item,
                    ),
            })),
          );
          announce(outcome.message);
        });
      return;
    }

    // 非续接流（旧模式 / 普通问答 / 演示）：保留兼容行为
    const trace = reply?.trace;
    const awaitingCancel = trace?.status === "running";
    if (awaitingCancel && trace) {
      const disconnect = () => {
        active.controller.abort();
        const targetId =
          chatsRef.current.find((item) => item.id === active.chatId)?.id ??
          chatsRef.current.find((item) => Boolean(item.thread.turns[active.turnId]))?.id;
        if (!targetId) return;
        updateThread(targetId, (thread) =>
          withReply(thread, active.turnId, active.versionId, (current) =>
            current.stopping ? { ...current, stopping: false } : current,
          ),
        );
      };
      void api
        .cancelRun(trace.session_id, trace.run_id, AbortSignal.timeout(600))
        .then(disconnect, disconnect);
    } else {
      active.controller.abort();
    }
    updateThread(active.chatId, (thread) =>
      withReply(thread, active.turnId, active.versionId, (current) => ({
        ...current,
        status: "stopped",
        stopping: awaitingCancel,
        cancelState: awaitingCancel ? "cancelling" : simulated ? "confirmed" : "unconfirmed",
        text: current.text.slice(0, current.shown),
        streamDone: true,
        steering: settleSteeringOnRunEnd(current.steering),
        tools: current.tools.map((tool) =>
          tool.status === "running"
            ? {
                ...tool,
                status: "error",
                name: tool.activeName ?? tool.name,
                summary: "已停止",
              }
            : tool,
        ),
        publicTools: settlePublicToolCalls(current.publicTools, "stopped"),
        approvals: current.approvals.map((item) =>
          item.status === "pending"
            ? { ...item, status: "cancelled", frozen: false, frozenMessage: undefined }
            : item,
        ),
      })),
    );
    finish(active, "stopped");
  }

  function submitSteering(options: {
    text?: string;
    hasSlashTrigger: boolean;
    retryEntry?: SteeringEntry;
    targetTurnId?: string;
    targetVersionId?: string;
  }) {
    const active = streamRef.current;
    const currentChatId = activeRef.current;
    if (!active || active.chatId !== currentChatId) {
      setSteeringNotice("当前会话没有进行中的研究轮次，文字已保留。");
      return;
    }
    if (
      (options.targetTurnId && active.turnId !== options.targetTurnId) ||
      (options.targetVersionId && active.versionId !== options.targetVersionId)
    ) {
      setSteeringNotice("该轮已不是当前活跃轮次，文字已保留。");
      return;
    }
    const turn = chatsRef.current.find((item) => item.id === active.chatId)?.thread.turns[
      active.turnId
    ];
    const version = turn?.versions.find((item) => item.id === active.versionId);
    const reply = version?.reply;
    if (!reply) return;

    const draftForChat = draftsRef.current[currentChatId] ?? { text: "", attachments: [] };
    const rawContent = options.retryEntry
      ? options.retryEntry.content
      : (options.text ?? draftForChat.text);
    const sid = reply.runSessionId ?? reply.trace?.session_id ?? null;
    const rid = reply.runId ?? reply.trace?.run_id ?? null;
    const turnMode = readTurnMeta(version?.meta)?.mode ?? null;

    const check = validateSteeringSubmit({
      sessionId: sid,
      runId: rid,
      mode: turnMode,
      resumable: Boolean(reply.resumable),
      connectionState: reply.connectionState ?? "live",
      cancelState: reply.cancelState ?? "idle",
      streamDone: reply.streamDone,
      inFlight: steeringInFlightRef.current,
      content: rawContent,
      hasAttachments: options.retryEntry ? false : draftForChat.attachments.length > 0,
      hasSlashTrigger: options.retryEntry ? false : options.hasSlashTrigger,
      hasVisualConsent: options.retryEntry ? false : hasVisualConsent,
      existingCount: reply.steering.entries.filter(
        (e) => e.status === "received" || e.status === "applied" || e.status === "unapplied",
      ).length,
    });

    if (!check.ok) {
      setSteeringNotice(check.message);
      announce(check.message);
      return;
    }

    const originChatId = active.chatId;
    const originTurnId = active.turnId;
    const originVersionId = active.versionId;
    const clientId =
      options.retryEntry?.clientId && options.retryEntry.content === check.content
        ? options.retryEntry.clientId
        : resolveSteeringClientId({
            sessionId: sid!,
            runId: rid!,
            content: check.content,
            previous: lastFailedSteeringRef.current,
          });

    steeringInFlightRef.current = true;
    setSteeringSending(true);
    setSteeringNotice(null);

    updateThread(originChatId, (thread) =>
      withReply(thread, originTurnId, originVersionId, (current) => ({
        ...current,
        steering: beginSteeringSend(current.steering, clientId, check.content),
        activity: appendActivityEvent(current.activity, {
          type: "steering_entry",
          entryKey: `cid:${clientId}`,
        }),
      })),
    );

    if (!options.retryEntry) {
      setInputFor(originChatId, "");
    }

    void api
      .steerRun(
        sid!,
        rid!,
        { client_id: clientId, content: check.content },
        AbortSignal.timeout(10000),
      )
      .then((receipt) => {
        if (receipt.run_id !== rid) return;
        if (lastFailedSteeringRef.current?.clientId === clientId) {
          lastFailedSteeringRef.current = null;
        }
        const targetChatId =
          chatsRef.current.find((item) => item.id === originChatId)?.id ??
          chatsRef.current.find((item) => Boolean(item.thread.turns[originTurnId]))?.id;
        if (!targetChatId) return;
        updateThread(targetChatId, (thread) =>
          withReply(thread, originTurnId, originVersionId, (current) => ({
            ...current,
            steering: applySteeringPostReceipt(current.steering, clientId, check.content, receipt),
          })),
        );
        announce(
          receipt.status === "applied"
            ? receipt.step != null
              ? `追加指令已在第 ${receipt.step} 步采用`
              : "追加指令已采用"
            : "追加指令已接收，待下一步生效",
        );
      })
      .catch((error: unknown) => {
        const failure = error instanceof ApiFailure ? error : null;
        const status = failure?.status ?? 0;
        const retryable = status === 0 || status === 408 || status === 429 || status >= 500;
        const message =
          failure?.message ||
          (error instanceof Error && error.message
            ? error.message
            : "追加指令未送达，请重试或稍后发送。");

        if (retryable) {
          lastFailedSteeringRef.current = {
            sessionId: sid!,
            runId: rid!,
            clientId,
            content: check.content,
          };
        } else if (lastFailedSteeringRef.current?.clientId === clientId) {
          lastFailedSteeringRef.current = null;
        }

        const targetChatId =
          chatsRef.current.find((item) => item.id === originChatId)?.id ??
          chatsRef.current.find((item) => Boolean(item.thread.turns[originTurnId]))?.id;
        if (targetChatId) {
          updateThread(targetChatId, (thread) =>
            withReply(thread, originTurnId, originVersionId, (current) => ({
              ...current,
              steering: applySteeringPostFailure(current.steering, clientId, message, retryable),
            })),
          );
        }

        // 慢响应失败绝不覆盖用户已经开始输入的新草稿；仅当输入框仍为空且同会话时自动保留回填
        const currentDraftNow = draftsRef.current[originChatId]?.text ?? "";
        if (
          !options.retryEntry &&
          shouldRestoreDraftOnFailure({
            activeSessionId: activeRef.current,
            originSessionId: originChatId,
            currentDraft: currentDraftNow,
          })
        ) {
          setInputFor(originChatId, check.content);
        }
        if (activeRef.current === originChatId) {
          setSteeringNotice(message);
        }
        announce(message);

        // 疑似响应丢失时尝试只读对账 GET /steer，确认服务端是否已落库
        if (retryable && sid && rid) {
          void api
            .listSteering(sid, rid, AbortSignal.timeout(5000))
            .then((items) => {
              const matched = items.find(
                (item) => item.run_id === rid && item.client_id === clientId,
              );
              if (matched) {
                if (lastFailedSteeringRef.current?.clientId === clientId) {
                  lastFailedSteeringRef.current = null;
                }
                if ((draftsRef.current[originChatId]?.text ?? "") === check.content) {
                  setInputFor(originChatId, "");
                }
                if (activeRef.current === originChatId) {
                  setSteeringNotice(null);
                }
              }
              const targetId =
                chatsRef.current.find((item) => item.id === originChatId)?.id ??
                chatsRef.current.find((item) => Boolean(item.thread.turns[originTurnId]))?.id;
              if (!targetId) return;
              updateThread(targetId, (thread) =>
                withReply(thread, originTurnId, originVersionId, (current) => ({
                  ...current,
                  steering: reconcileSteeringHistory(current.steering, items, rid),
                })),
              );
            })
            .catch(() => {});
        }
      })
      .finally(() => {
        steeringInFlightRef.current = false;
        setSteeringSending(false);
      });
  }

  async function verifyTurnState(turnId: string, versionId: string) {
    const targetChatId = activeRef.current;
    const reply = chatsRef.current
      .find((item) => item.id === targetChatId)
      ?.thread.turns[turnId]?.versions.find((item) => item.id === versionId)?.reply;
    const sid = reply?.runSessionId ?? reply?.trace?.session_id ?? chatId;
    const rid = reply?.runId ?? reply?.trace?.run_id;
    if (!sid) return;

    updateThread(targetChatId, (thread) =>
      withReply(thread, turnId, versionId, (current) => ({
        ...current,
        verifyNotice: current.verifyNotice
          ? { ...current.verifyNotice, checking: true }
          : undefined,
      })),
    );

    try {
      await onVerifySession?.(sid);
      archive?.retry();
      if (rid) {
        const [detailRes, steerRes] = await Promise.allSettled([
          api.runDetail(sid, rid, AbortSignal.timeout(6000)),
          api.listSteering(sid, rid, AbortSignal.timeout(6000)),
        ]);
        const detail = detailRes.status === "fulfilled" ? detailRes.value : null;
        const steerItems = steerRes.status === "fulfilled" ? steerRes.value : null;

        let persistedAssistant: { id: string; content: string } | null = null;
        if (detail?.assistant_id) {
          try {
            const rows = await api.listMessages(sid, AbortSignal.timeout(6000));
            const hit = rows.find(
              (row) => row.role === "assistant" && row.id === detail.assistant_id,
            );
            if (hit) persistedAssistant = { id: hit.id, content: hit.content };
          } catch {
            // 忽略读取失败，保留已有核对信息
          }
        }

        updateThread(targetChatId, (thread) =>
          withReply(thread, turnId, versionId, (current) => {
            const nextSteering = steerItems
              ? reconcileSteeringHistory(current.steering, steerItems, rid)
              : current.steering;
            if (!detail) {
              return {
                ...current,
                steering: nextSteering,
                verifyNotice: current.verifyNotice
                  ? {
                      ...current.verifyNotice,
                      checking: false,
                      message: "暂未查到该轮记录，请确认会话历史。",
                    }
                  : undefined,
              };
            }
            if (detail.status === "completed" && persistedAssistant) {
              return {
                ...current,
                trace: detail,
                assistantId: persistedAssistant.id,
                text: persistedAssistant.content,
                shown: persistedAssistant.content.length,
                status: "done",
                streamDone: true,
                stopping: false,
                connectionState: "live",
                verifyNotice: undefined,
                cancelState: "idle",
                cancelMessage: undefined,
                steering: settleSteeringOnRunEnd(nextSteering),
              };
            }
            if (isConfirmedStopStatus(detail.status, detail.reason)) {
              return {
                ...current,
                trace: detail,
                status: "stopped",
                streamDone: true,
                stopping: false,
                connectionState: "live",
                verifyNotice: undefined,
                cancelState: "confirmed",
                cancelMessage: undefined,
                stopSavedCheckpoint: detail.status === "paused" && detail.reason === "cancelled",
                steering: settleSteeringOnRunEnd(nextSteering),
                publicTools: settlePublicToolCalls(current.publicTools, "stopped"),
                approvals: current.approvals.map((item) =>
                  item.status === "pending"
                    ? { ...item, status: "cancelled", frozen: false, frozenMessage: undefined }
                    : item,
                ),
              };
            }
            const statusText =
              detail.status === "running"
                ? "服务端该轮仍在运行，尚未落库；请稍后再次核对或刷新。"
                : detail.reason === "restart"
                  ? "服务端已重启，该轮未继续；已完成步骤与断点已保留。"
                  : `服务端记录状态：${detail.status}，已同步最新快照。`;
            return {
              ...current,
              trace: detail,
              steering:
                detail.status === "running" ? nextSteering : settleSteeringOnRunEnd(nextSteering),
              cancelState: current.cancelState === "unconfirmed" ? "idle" : current.cancelState,
              cancelMessage: undefined,
              verifyNotice: {
                reason: current.verifyNotice?.reason ?? detail.reason ?? "verified",
                status: detail.status,
                message: statusText,
                checking: false,
              },
            };
          }),
        );
      }
      announce("已向服务端核对当前轮状态");
    } catch {
      updateThread(targetChatId, (thread) =>
        withReply(thread, turnId, versionId, (current) => ({
          ...current,
          verifyNotice: current.verifyNotice
            ? {
                ...current.verifyNotice,
                checking: false,
                message: "核对失败，请检查网络连接后重试。",
              }
            : undefined,
        })),
      );
      announce("核对状态失败，请重试");
    }
  }

  function scrollToBottom() {
    pinned.current = true;
    setStuck(false);
    scrollTo.current();
  }

  function send(
    text: string,
    files: ChatAttachment[] = attachments,
    silent = false,
    paused?: { meta: unknown; id: string },
  ) {
    const prompt = text.trim();
    if (!prompt && !files.length) return;
    if (!hasSendableModel) {
      if (!silent) {
        if (!input.trim() && prompt) setInput(prompt);
        setMissingModelRequested(true);
        announce("尚未配置可用模型，草稿已保留。请先前往模型设置完成配置。");
      }
      return;
    }
    if (missingModelRequested) setMissingModelRequested(false);
    setSteeringNotice(null);
    if (!silent) stopAutoplay();
    if (stream) {
      // 切到别的会话发起新轮时仅断开旧读流释放连接，绝不误取消其他会话的后台任务
      if (stream.chatId !== activeRef.current) detachStream();
      else stopReply();
    }

    const chatId = activeRef.current;
    const turnId = nextId("turn");
    const versionId = nextId("version");
    const effectiveModelId = model?.id ?? modelId;

    updateThread(chatId, (thread) =>
      appendTurn(thread, {
        id: turnId,
        versions: [
          {
            id: versionId,
            prompt,
            attachments: files.length ? files : undefined,
            meta: paused?.meta ?? captureMeta?.(),
            reply: newReply(nextId("reply"), effectiveModelId),
            next: null,
          },
        ],
        active: 0,
      }),
    );

    setChatList((current) =>
      current.map((item) =>
        item.id !== chatId || item.title
          ? item
          : { ...item, title: deriveTitle(prompt || files[0].name) },
      ),
    );

    if (!silent) {
      setDrafts((prev) => {
        if (!(chatId in prev)) return prev;
        const copy = { ...prev };
        delete copy[chatId];
        return copy;
      });
    }
    scrollToBottom();
    void beginStream(chatId, turnId, versionId, paused?.id);
  }

  function retryVersion(turnId: string, prompt?: string, paused?: { meta: unknown; id: string }) {
    if (!hasSendableModel) {
      setMissingModelRequested(true);
      announce("尚未配置可用模型，请先前往模型设置完成配置。");
      return;
    }
    stopAutoplay();
    if (stream) {
      if (stream.chatId !== activeRef.current) detachStream();
      else stopReply();
    }
    const chatId = activeRef.current;
    const turn = chatsRef.current.find((item) => item.id === chatId)?.thread.turns[turnId];
    if (!turn) return;
    const current = turn.versions[turn.active];
    const versionId = nextId("version");
    const effectiveModelId = model?.id ?? modelId;

    updateThread(chatId, (thread) =>
      withTurn(thread, turnId, (record) => ({
        ...record,
        active: record.versions.length,
        versions: [
          ...record.versions,
          {
            id: versionId,
            prompt: prompt ?? current.prompt,
            attachments: current.attachments,
            // 重试或编辑旧回合绝不复用一次性局部读图授权
            meta: paused?.meta ?? stripVisualFromMeta(current.meta),
            reply: newReply(nextId("reply"), effectiveModelId),
            next: null,
          },
        ],
      })),
    );

    scrollToBottom();
    void beginStream(chatId, turnId, versionId, paused?.id);
  }

  function resumeStudy(prompt: string, meta: unknown, id: string) {
    if (streamRef.current) return;
    const last = turns.at(-1);
    if (
      last?.version.prompt === prompt &&
      ["stopped", "error"].includes(last.version.reply.status)
    ) {
      retryVersion(last.turn.id, prompt, { meta, id });
    } else {
      send(prompt, [], true, { meta, id });
    }
  }

  const actions: ChatActions = {
    retry: (turnId) => retryVersion(turnId),
    edit: (turnId, prompt) => retryVersion(turnId, prompt),
    retryInPlace: (turnId, versionId) => {
      if (!hasSendableModel) {
        setMissingModelRequested(true);
        announce("尚未配置可用模型，请先前往模型设置完成配置。");
        return;
      }
      stopAutoplay();
      if (stream) stopReply();
      const chatId = activeRef.current;
      const effectiveModelId = model?.id ?? modelId;
      const staleUrl = cropBlobUrlsRef.current.get(versionId);
      if (staleUrl) {
        revokeCropPreview(staleUrl);
        cropBlobUrlsRef.current.delete(versionId);
      }
      updateThread(chatId, (thread) =>
        withTurn(thread, turnId, (turn) => ({
          ...turn,
          versions: turn.versions.map((version) =>
            version.id === versionId
              ? {
                  ...version,
                  meta: stripVisualFromMeta(version.meta),
                  reply: newReply(nextId("reply"), effectiveModelId),
                }
              : version,
          ),
        })),
      );
      scrollToBottom();
      void beginStream(chatId, turnId, versionId);
    },
    select: (turnId, index) => {
      updateThread(activeRef.current, (thread) =>
        withTurn(thread, turnId, (turn) => ({
          ...turn,
          active: Math.max(0, Math.min(turn.versions.length - 1, index)),
        })),
      );
      const turn = chatsRef.current.find((item) => item.id === activeRef.current)?.thread.turns[
        turnId
      ];
      if (turn) announce(`Version ${turn.active + 1} of ${turn.versions.length}`);
    },
    feedback: (turnId, versionId, value) => {
      const reply = findReply({
        chatId: activeRef.current,
        turnId,
        versionId,
      } as ActiveStream);
      if (!reply) return;
      const next = reply.feedback === value ? null : value;
      updateThread(activeRef.current, (thread) =>
        withReply(thread, turnId, versionId, (current) => ({
          ...current,
          feedback: next,
        })),
      );
      onFeedback?.(replyToMessage(reply), next);
      announce(
        next
          ? `Feedback sent: ${next === "up" ? "good" : "bad"} response${onFeedback ? "" : " (simulated)"}`
          : "Feedback removed",
      );
    },
    decideApproval: async (turnId, versionId, approvalId, approved, acceptedSteps) => {
      const targetChatId = activeRef.current;
      const normalizedSteps = approved ? acceptedSteps : undefined;
      await onApprovalDecision?.(approvalId, approved, normalizedSteps);
      updateThread(targetChatId, (thread) =>
        withReply(thread, turnId, versionId, (reply) => {
          const matched = reply.approvals.find((item) => item.approvalId === approvalId);
          return {
            ...reply,
            approvals: reply.approvals.map((item) =>
              item.approvalId === approvalId && item.status === "pending"
                ? {
                    ...item,
                    status: approved ? "approved" : "rejected",
                    ...(normalizedSteps ? { acceptedSteps: normalizedSteps } : {}),
                  }
                : item,
            ),
            publicTools: matched
              ? applyPublicToolEvent(reply.publicTools, {
                  type: "approval_resolved",
                  approval_id: approvalId,
                  call_id: matched.callId,
                  tool: matched.tool,
                  approved,
                  ...(normalizedSteps ? { accepted_steps: normalizedSteps } : {}),
                })
              : reply.publicTools,
          };
        }),
      );
      announce(approved ? "已确认审批，等待工具执行结果" : "已拒绝工具执行");
    },
    retrySteering: (turnId, versionId, entry) => {
      submitSteering({
        hasSlashTrigger: false,
        retryEntry: entry,
        targetTurnId: turnId,
        targetVersionId: versionId,
      });
    },
    refillDraft: (text) => {
      const targetId = activeRef.current;
      const existing = draftsRef.current[targetId]?.text ?? "";
      const next = appendToDraftWithoutOverwrite(existing, text);
      setInputFor(targetId, next);
      setSteeringNotice(null);
      requestAnimationFrame(() => {
        const area = inputRef.current;
        if (!area || !area.isConnected || area.disabled) return;
        area.focus({ preventScroll: true });
        area.setSelectionRange(area.value.length, area.value.length);
      });
      announce("已回填到输入框");
    },
    verifyRun: (turnId, versionId) => {
      void verifyTurnState(turnId, versionId);
    },
    retryStop: () => stopReply(),
    copied: (ok) => announce(ok ? "Copied to clipboard" : "Could not copy"),
  };
  const actionsRef = useRef(actions);
  useLayoutEffect(() => {
    actionsRef.current = actions;
  });
  const stableActions = useMemo<ChatActions>(
    () => ({
      retry: (...args) => actionsRef.current.retry(...args),
      edit: (...args) => actionsRef.current.edit(...args),
      retryInPlace: (...args) => actionsRef.current.retryInPlace(...args),
      select: (...args) => actionsRef.current.select(...args),
      feedback: (...args) => actionsRef.current.feedback(...args),
      decideApproval: (...args) => actionsRef.current.decideApproval(...args),
      retrySteering: (...args) => actionsRef.current.retrySteering(...args),
      refillDraft: (...args) => actionsRef.current.refillDraft(...args),
      verifyRun: (...args) => actionsRef.current.verifyRun(...args),
      retryStop: () => actionsRef.current.retryStop(),
      copied: (...args) => actionsRef.current.copied(...args),
    }),
    [],
  );

  const sendRef = useRef({ send });
  const resumeRef = useRef<typeof resumeStudy | null>(null);
  const openLatestTimelineRef = useRef<() => boolean>(() => false);
  useLayoutEffect(() => {
    sendRef.current = { send };
    resumeRef.current = resumeStudy;
    openLatestTimelineRef.current = () => {
      const next = resolveLatestTimelineTarget({
        sessionId: timelineSessionId,
        turns: turns.map(({ turn, version }) => {
          const reply = version.reply;
          const isTurnLive =
            (reply.status === "thinking" || reply.status === "streaming") && !reply.streamDone;
          return {
            turnId: turn.id,
            versionId: version.id,
            assistantId: reply.assistantId ?? reply.id,
            runId: reply.trace?.run_id,
            live: isTurnLive,
            hasData: Boolean(reply.trace) || reply.publicTools.length > 0,
          };
        }),
        archiveRows: sessionArchiveRows,
      });
      if (!next) {
        announce("当前会话暂无可查看的任务时间线");
        return false;
      }
      openTimeline(next, null);
      return true;
    };
  });

  useEffect(() => {
    if (!onRegisterTimelineOpener) return;
    onRegisterTimelineOpener(() => openLatestTimelineRef.current());
    return () => onRegisterTimelineOpener(null);
  }, [onRegisterTimelineOpener]);

  const resumeFrom = useCallback(
    (prompt: string, meta: unknown, id: string) => resumeRef.current?.(prompt, meta, id),
    [],
  );

  function saveScroll() {
    const scroller = scrollerRef.current;
    if (scroller)
      scrollMemory.current.set(activeRef.current, {
        top: scroller.scrollTop,
        bottom: pinned.current,
      });
  }

  function openChat(id: string) {
    if (id === activeRef.current) return;
    stopAutoplay();
    setMissingModelRequested(false);
    setSteeringNotice(null);
    saveScroll();
    activeRef.current = id;
    setActiveId(id);
    const next = chatsRef.current.find((item) => item.id === id);
    // 只把真实会话 id 交给外面；组件内部造的 chat-N 不是后端的会话
    if (history?.some((item) => item.id === id)) onSelectChat?.(id);
    announce(`打开 ${next?.title || "未命名会话"}`);
  }

  function newChat() {
    stopAutoplay();
    setMissingModelRequested(false);
    setSteeringNotice(null);
    const empty = chatsRef.current.find((item) => !item.thread.root && !item.title);
    if (empty) {
      openChat(empty.id);
    } else {
      const id = nextId("chat");
      saveScroll();
      setChatList((current) => [
        { id, title: "", group: "今天", thread: EMPTY_THREAD },
        ...current,
      ]);
      activeRef.current = id;
      setActiveId(id);
      announce("New chat");
    }
    onNewChat?.();
    requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }));
  }

  useEffect(() => {
    reducedRef.current = reduced;
  }, [reduced]);

  // Reveal clock: advances `shown` in whole words so each new piece can fade in on its own.
  useEffect(() => {
    if (!stream) return;
    let frame = 0;
    let last = 0;

    const tick = (now: number) => {
      frame = requestAnimationFrame(tick);
      if (now - last < 34) return;
      last = now;

      const reply = findReply(stream);
      if (!reply || reply.status !== "streaming") return;

      if (reply.shown >= reply.text.length) {
        if (reply.streamDone) {
          updateThread(stream.chatId, (thread) =>
            withReply(thread, stream.turnId, stream.versionId, (current) => ({
              ...current,
              status: "done",
            })),
          );
          finish(stream, "done");
        }
        return;
      }

      const next = revealNext(
        reply.text,
        reply.shown,
        reply.text.length - reply.shown > 600 ? 4 : 3,
        reply.streamDone,
      );

      if (next > reply.shown) {
        updateThread(stream.chatId, (thread) =>
          withReply(thread, stream.turnId, stream.versionId, (current) => ({
            ...current,
            shown: next,
            marks: [...(current.marks ?? []), current.shown],
          })),
        );
      }
    };

    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [stream, updateThread]);

  // Scroll anchoring: stay pinned to the latest message on a soft lerp until the reader scrolls up.
  useEffect(() => {
    const scroller = scrollerRef.current;
    const content = contentRef.current;
    if (!scroller || !content || typeof ResizeObserver === "undefined") return;

    let frame = 0;
    let touchY = 0;

    const run = () => {
      frame = 0;
      if (!pinned.current) return;
      const diff = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
      if (diff <= 0.5) return;
      scroller.scrollTop += reducedRef.current ? diff : Math.max(1, 0.22 * diff);
      frame = requestAnimationFrame(run);
    };

    scrollTo.current = () => {
      if (!frame) frame = requestAnimationFrame(run);
    };

    const observer = new ResizeObserver(() => scrollTo.current());
    observer.observe(content);
    observer.observe(scroller);

    const unpin = () => {
      pinned.current = false;
    };
    const onWheel = (event: WheelEvent) => {
      if (event.deltaY < 0) unpin();
    };
    const onTouchStart = (event: TouchEvent) => {
      touchY = event.touches[0]?.clientY ?? 0;
    };
    const onTouchMove = (event: TouchEvent) => {
      if ((event.touches[0]?.clientY ?? 0) > touchY + 4) unpin();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (["ArrowUp", "PageUp", "Home"].includes(event.key)) unpin();
    };
    const onPointerDown = (event: PointerEvent) => {
      if (event.target === scroller) unpin();
    };
    const onScroll = () => {
      const atBottom = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop < 8;
      if (atBottom) pinned.current = true;
      setStuck(!atBottom && !pinned.current);
    };

    scroller.addEventListener("wheel", onWheel, { passive: true });
    scroller.addEventListener("touchstart", onTouchStart, { passive: true });
    scroller.addEventListener("touchmove", onTouchMove, { passive: true });
    scroller.addEventListener("keydown", onKeyDown);
    scroller.addEventListener("pointerdown", onPointerDown);
    scroller.addEventListener("scroll", onScroll, { passive: true });

    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      scroller.removeEventListener("wheel", onWheel);
      scroller.removeEventListener("touchstart", onTouchStart);
      scroller.removeEventListener("touchmove", onTouchMove);
      scroller.removeEventListener("keydown", onKeyDown);
      scroller.removeEventListener("pointerdown", onPointerDown);
      scroller.removeEventListener("scroll", onScroll);
    };
  }, []);

  // The scripted conversation only starts once the card is actually on screen.
  useEffect(() => {
    if (!inView || stream) return;
    const chat = chatsRef.current.find((item) => item.id === activeRef.current);
    const last = chat ? visibleTurns(chat.thread).at(-1) : undefined;
    if (!chat || !last || last.version.reply.status !== "thinking") return;

    const timer = window.setTimeout(
      () => {
        if (!stream) void beginStream(chat.id, last.turn.id, last.version.id);
      },
      450 * (autoplayStep.current === 0 ? 1 : 0),
    );
    return () => window.clearTimeout(timer);
  }, [inView]);

  useEffect(() => {
    const cropBlobs = cropBlobUrlsRef.current;
    return () => {
      window.clearTimeout(autoplayTimer.current);
      streamRef.current?.controller.abort();
      if (pendingCropRef.current?.url) {
        revokeCropPreview(pendingCropRef.current.url);
        pendingCropRef.current = null;
      }
      for (const url of cropBlobs.values()) {
        revokeCropPreview(url);
      }
      cropBlobs.clear();
    };
  }, []);

  const groups = useMemo(() => {
    const order: string[] = [];
    const grouped = new Map<string, Chat[]>();
    for (const item of chats) {
      if (!grouped.has(item.group)) {
        grouped.set(item.group, []);
        order.push(item.group);
      }
      grouped.get(item.group)!.push(item);
    }
    return order.map((name) => ({ name, chats: grouped.get(name)! }));
  }, [chats]);

  const title = chat.title || "新对话";

  return (
    <TimelineContext.Provider value={timelineController}>
      <section ref={rootRef} className={cx(styles.root, className)} aria-label="对话">
        <header className={styles.header}>
          <DropdownMenu.Root modal={false}>
            <DropdownMenu.Trigger
              className={styles.titleButton}
              title={title}
              aria-label={`会话列表，当前：${title}`}
            >
              <Swap swapKey={`${chat.id}:${title}`} reduced={reduced} className={styles.titleSwap}>
                <span className={styles.titleText}>{title}</span>
              </Swap>
              <ChevronDown
                className={styles.chipChevron}
                size={14}
                strokeWidth={1.75}
                aria-hidden="true"
              />
            </DropdownMenu.Trigger>
            <DropdownMenu.Portal>
              <DropdownMenu.Content
                className={cx(styles.menu, styles.chatMenu)}
                align="start"
                sideOffset={6}
                collisionPadding={12}
                loop
              >
                <DropdownMenu.Item className={styles.menuItem} onSelect={newChat}>
                  <SquarePen size={15} strokeWidth={1.75} aria-hidden="true" />
                  <span className={styles.menuName}>新对话</span>
                </DropdownMenu.Item>
                <DropdownMenu.Separator className={styles.menuSeparator} />
                {groups.map((group) => (
                  <DropdownMenu.RadioGroup
                    key={group.name}
                    value={chat.id}
                    onValueChange={openChat}
                  >
                    <DropdownMenu.Label className={styles.menuLabel}>
                      {group.name}
                    </DropdownMenu.Label>
                    {group.chats.map((item) => (
                      <DropdownMenu.RadioItem
                        key={item.id}
                        value={item.id}
                        className={styles.menuItem}
                      >
                        <span className={styles.menuName}>{item.title || "未命名对话"}</span>
                        <span className={styles.menuCheck}>
                          <DropdownMenu.ItemIndicator>
                            <Check size={15} strokeWidth={1.75} aria-hidden="true" />
                          </DropdownMenu.ItemIndicator>
                        </span>
                      </DropdownMenu.RadioItem>
                    ))}
                  </DropdownMenu.RadioGroup>
                ))}
              </DropdownMenu.Content>
            </DropdownMenu.Portal>
          </DropdownMenu.Root>

          <span className={styles.spacer} />

          {/* 模型选择放在输入区那一行，标题栏只留会话名与两个动作 */}
          <Tooltip content="新对话" side="bottom">
            <button
              type="button"
              className={styles.iconButton}
              aria-label="新对话"
              onClick={newChat}
            >
              <SquarePen size={18} strokeWidth={1.75} aria-hidden="true" />
            </button>
          </Tooltip>

          {onOpenSettings ? (
            <Tooltip content="模型设置" side="bottom">
              <button
                type="button"
                className={styles.iconButton}
                aria-label="模型设置"
                onClick={onOpenSettings}
              >
                <Settings2 size={18} strokeWidth={1.75} aria-hidden="true" />
              </button>
            </Tooltip>
          ) : null}
        </header>

        <div className={styles.body}>
          <div ref={scrollerRef} className={styles.scroller}>
            <div ref={contentRef} className={styles.content}>
              <AnimatePresence mode="wait" initial={false}>
                <ChatPane
                  key={chat.id}
                  id={chat.id}
                  reduced={reduced}
                  onShow={(id) => {
                    const scroller = scrollerRef.current;
                    if (!scroller) return;
                    const memory = scrollMemory.current.get(id);
                    if (!memory || memory.bottom) {
                      scroller.scrollTop = scroller.scrollHeight;
                      pinned.current = true;
                      setStuck(false);
                    } else {
                      scroller.scrollTop = memory.top;
                      pinned.current = false;
                      setStuck(scroller.scrollHeight - scroller.clientHeight - memory.top > 8);
                    }
                  }}
                >
                  <UnansweredRuns
                    attached={turns.map(({ version }) => version.reply.trace?.run_id)}
                    onRefillDraft={stableActions.refillDraft}
                    onCopied={stableActions.copied}
                  />
                  {turns.length ? (
                    <div className={styles.thread}>
                      {turns.map(({ turn, version }, index) => (
                        <Turn
                          key={turn.id}
                          sessionId={timelineSessionId}
                          turn={turn}
                          version={version}
                          model={resolveModel(version.reply.model)}
                          last={index === turns.length - 1}
                          busy={busy}
                          reduced={reduced}
                          actions={stableActions}
                          renderRefs={renderRefs}
                          onLocatePreview={onLocatePreview}
                          onReloadStudioLayer={onReloadStudioLayer}
                          resolveFileName={resolveFileName}
                        />
                      ))}
                    </div>
                  ) : (
                    <div className={styles.empty}>
                      {greeting ? <h2 className={styles.greeting}>{greeting}</h2> : null}
                      <ul className={styles.suggestions} aria-label="快捷提问">
                        {suggestions.map((suggestion) => {
                          const Icon = SUGGESTION_ICONS[suggestion.icon ?? "search"];
                          return (
                            <li key={suggestion.label}>
                              <button
                                type="button"
                                className={styles.suggestion}
                                onClick={() => send(suggestion.prompt ?? suggestion.label, [])}
                              >
                                <Icon size={15} strokeWidth={1.75} aria-hidden="true" />
                                <span className={styles.suggestionText}>{suggestion.label}</span>
                                <ChevronRight
                                  size={14}
                                  strokeWidth={1.75}
                                  className={styles.suggestionArrow}
                                  aria-hidden="true"
                                />
                              </button>
                            </li>
                          );
                        })}
                      </ul>
                    </div>
                  )}
                </ChatPane>
              </AnimatePresence>
            </div>
          </div>

          <AnimatePresence>
            {stuck ? (
              <motion.button
                key="jump"
                type="button"
                className={styles.jump}
                aria-label="回到最新"
                initial={{ opacity: 0, y: 4 * (reduced ? 0 : 1) }}
                animate={{ opacity: 1, y: 0 }}
                exit={{
                  opacity: 0,
                  y: 4 * (reduced ? 0 : 1),
                  transition: { duration: 0.1 },
                }}
                transition={{ duration: 0.16, ease: [...ENTER] }}
                onClick={() => {
                  pinned.current = true;
                  setStuck(false);
                  scrollerRef.current?.scrollTo({
                    top: scrollerRef.current.scrollHeight,
                    behavior: reduced ? "auto" : "smooth",
                  });
                }}
              >
                <ArrowDown size={16} strokeWidth={1.75} aria-hidden="true" />
              </motion.button>
            ) : null}
          </AnimatePresence>
        </div>

        <div className={styles.composerDock}>
          {!stream && pausedContent && (
            <ResumeChat.Provider value={resumeFrom}>{pausedContent}</ResumeChat.Provider>
          )}
          <Composer
            sessionKey={chat.id}
            value={input}
            busy={busy}
            canSteer={canSteer}
            cancelling={cancelling}
            reconnecting={reconnecting}
            steeringSending={steeringSending}
            steeringNotice={steeringNotice}
            onDismissSteeringNotice={() => setSteeringNotice(null)}
            visualPrompt={!busy && evaluateVisualPrompt ? evaluateVisualPrompt(input) : null}
            onAuthorizeVisualOnce={onAuthorizeVisualOnce}
            waitingApproval={waitingApproval}
            placeholder={placeholder}
            attachments={attachments}
            inputRef={inputRef}
            reduced={reduced}
            models={models}
            model={model}
            simulated={simulated}
            missingModelNotice={showMissingModel}
            onDismissMissingModel={() => setMissingModelRequested(false)}
            onOpenSettings={onOpenSettings}
            onModelPick={(id) => {
              const next = models.find((item) => item.id === id);
              if (!next || next.id === modelId) return;
              setModelId(next.id);
              onModelChange?.(next);
              announce(`${next.name} selected. New replies use it.`);
            }}
            effort={effort}
            onEffortPick={changeEffort}
            composerScope={composerScope}
            composerBanner={composerBanner}
            slashItems={slashItems}
            onSlashSelect={onSlashSelect}
            onSlashMenuOpenChange={onSlashMenuOpenChange}
            onRegisterComposerFocus={onRegisterComposerFocus}
            onChange={(value) => {
              stopAutoplay();
              if (steeringNotice) setSteeringNotice(null);
              setInput(value);
            }}
            onSubmit={() => send(input)}
            onSteer={({ hasSlashTrigger }) => submitSteering({ text: input, hasSlashTrigger })}
            onStop={stopReply}
            onAttach={(files) => {
              stopAutoplay();
              setAttachments((current) =>
                [
                  ...current,
                  ...files.map((file) => ({
                    id: nextId("file"),
                    name: file.name,
                    size: file.size,
                    type: file.type,
                  })),
                ].slice(0, 4),
              );
              announce(`${files.length === 1 ? files[0].name : `${files.length} files`} attached`);
            }}
            onRemove={(id) => setAttachments((current) => current.filter((file) => file.id !== id))}
          />
        </div>

        <p className={styles.srOnly} role="status" aria-live="polite">
          {live.text}
          {live.n % 2 ? "\u00a0" : ""}
        </p>
        <TimelineFloat
          target={activeTimelineTarget}
          turnData={resolvedTimelineTurnData}
          archivedRun={resolvedTimelineArchivedRun}
          onClose={closeTimeline}
          onReturnFocus={returnTimelineFocus}
        />
      </section>
    </TimelineContext.Provider>
  );
}

function ChatPane({
  id,
  reduced,
  onShow,
  children,
}: {
  id: string;
  reduced: boolean;
  onShow: (id: string) => void;
  children: ReactNode;
}) {
  const show = useRef(onShow);

  useLayoutEffect(() => {
    show.current(id);
  }, [id]);

  return (
    <motion.div
      className={styles.pane}
      initial={{ opacity: 0, y: 4 * (reduced ? 0 : 1) }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, transition: { duration: 0.1 * (reduced ? 0 : 1) } }}
      transition={{ duration: 0.16 * (reduced ? 0 : 1), ease: [...ENTER] }}
    >
      {children}
    </motion.div>
  );
}

export default AiChat;
