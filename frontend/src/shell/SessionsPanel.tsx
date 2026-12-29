/** 会话栏：单一 Work 输入中枢。顶部仅保留紧凑上下文与运行态，范围切换、斜杠命令、技能与记忆统一收拢进输入区 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  FileText,
  FolderOpen,
  MessagesSquare,
  Scan,
  ScanEye,
  UsersRound,
  X,
  Zap,
} from "lucide-react";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import { RunArchive, useRunArchive } from "./useRunArchive";
import { SteeringArchive, useArchivedSteering } from "./useArchivedSteering";
import {
  send,
  teamReceipt,
  type ChatMode,
  type ChatScope,
  type FileNode,
  type MemorySettings,
  type Message,
  type NormalizedBox,
  type Session,
  type StudioPreview,
} from "@/api";
import { inkColor, type Ink } from "@/studio/ink";
import { isMarkdown } from "./markdownSource";
import {
  detectVisualIntentWithoutConsent,
  evaluateVisualConsentGuard,
  type AttachedMark,
  type AttachedSelection,
  type ReaderBinding,
  type StudioPreviewTarget,
} from "./readingContext";
import {
  AiChat,
  type AiChatActivity,
  type AiChatHistoryItem,
  type AiChatMessage,
  type ChatEffort,
  type ChatRespond,
} from "@/components/arc/ai-chat/ai-chat";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import { ChatContextBar } from "./ChatContextBar";
import { ContinueResearch } from "./ContinueResearch";
import { McpDialog } from "./McpDialog";
import { ResearchMemory } from "./ResearchMemory";
import {
  applyDraftPrefix,
  buildSlashItems,
  createTurnSnapshot,
  insertSkillMention,
  inspectTurnSnapshotDiff,
  readTurnMeta,
  stripLeadingSlashToken,
  type ProjectSkillsStatus,
  type SlashCommandItem,
  type SlashTrigger,
} from "./chatHubLogic";
import type { Library, Skill } from "./skillFile";
import { refChips, type RefTarget } from "./refs";
import { JumpToSource } from "./sourceContext";
import { SOURCE_ACCEPT } from "./markdownSource";
import { toChatModels } from "./modelMarks";
import styles from "./SessionsPanel.module.css";

export interface SessionsPanelProps {
  hasProject: boolean;
  importBusy: boolean;
  onImportSources: (files: File[]) => void;
  projectId: string | null;
  sessions: Session[];
  session: Session | null;
  messages: Message[];
  /** 项目内的文件，用来认引用指向哪一篇；已删除的文件查不到 */
  files: FileNode[];
  /** 当前阅读器打开的文献（单篇模式下锁定此篇，全项目模式下作为活动文件保留快照） */
  paper: FileNode | null;
  /** 问答检索范围：单篇或全项目 */
  chatScope: ChatScope;
  onChatScopeChange: (scope: ChatScope) => void;
  /** 对话模式：默认研究 Agent（agent），折叠支持快速问答（rag） */
  chatMode: ChatMode;
  onChatModeChange: (mode: ChatMode) => void;
  onSaveMemory: (settings: MemorySettings) => Promise<void>;
  modelIds: string[];
  modelId: string;
  respond: ChatRespond;
  onApprovalDecision: (
    approvalId: string,
    approved: boolean,
    acceptedSteps?: number[],
  ) => Promise<void>;
  onSelect: (id: string) => void;
  onCreate: () => void;
  onModel: (id: string) => void;
  preferences: { effort: ChatEffort };
  onPrefs: (prefs: { effort: ChatEffort }) => void;
  onPapers: (trigger: Element | null) => void;
  onOpenSettings: () => void;
  /** 设置弹窗关闭后递增，触发当前项目 Skill 列表同步 */
  skillsRefreshKey?: number;
  /** 点引用条目，交给外层核对文件与位置再跳 */
  onRefSelect: (target: RefTarget) => void;
  /** 阅读区当前页码（PDF） */
  readerPage?: number;
  /** 当前打开 PDF 的 notes 图层元数据（source_hash + version） */
  notesMeta?: { fileId: string; sourceHash: string; version: number } | null;
  /** 当前 PDF 临时选区（单框或引句） */
  attachedSelection?: AttachedSelection | null;
  /** 当前 PDF 已选中的多处批注标记（上限 8） */
  attachedMarks?: readonly AttachedMark[];
  /** 单框单轮局部读图授权（默认 false，发问/换文件/换会话/换模型/改选区即刻复位） */
  visualConsent?: boolean;
  /** 当前保存与选中的模型是否声明 supports_vision */
  modelSupportsVision?: boolean;
  onVisualConsentChange?: (next: boolean) => void;
  onRemoveSelection?: () => void;
  onRemoveMark?: (markId: string) => void;
  onClearReadingContext?: () => void;
  onLocateSelection?: (target: { page: number; box?: NormalizedBox | null }) => void;
  onLocatePreview?: (target: StudioPreviewTarget) => void;
  onStudioApplied?: (preview: StudioPreview, acceptedSteps?: number[]) => void;
  onReloadStudioLayer?: (fileId: string, kind: "notes" | "draft") => void;
  draftRequest?: { seq: number; text: string } | null;
  onTurnDispatched?: () => void;
  onVerifySession?: (sessionId: string) => Promise<Message[] | undefined>;
}

/**
 * 落库的消息转成初始线程。
 * 用户那条带上发问时的文件，助手那条带上可点的引用；页码与条目都来自落库的 refs。
 */
function seedOf(rows: Message[], files: FileNode[]): AiChatMessage[] {
  let paperId: string | null = null;
  return rows.map((row) => {
    if (row.role === "user") {
      const fileRef = row.refs.find((ref) => ref.kind === "file" && ref.file_id);
      paperId = fileRef?.file_id ?? null;
      return { id: row.id, role: "user" as const, content: row.content, meta: { fileId: paperId } };
    }
    // 引用按这条回答所属的文件判断要不要补文件名，与此刻打开哪一篇无关
    return {
      id: row.id,
      role: "assistant" as const,
      content: row.content,
      model: row.model_id ?? undefined,
      responseOrigin: row.research_context?.response_origin,
      team: teamReceipt(row),
      resumed: row.research_context?.resumed_steps !== undefined,
      refs: refChips(row.refs, files, paperId),
    };
  });
}

/** 空态就三条和读论文有关的问题，别拿组件自带的数据库示例 */
const SUGGESTIONS = [
  { label: "核心贡献", prompt: "这篇论文的核心贡献是什么？" },
  { label: "方法拆解", prompt: "把它的方法拆成几步讲清楚。" },
  { label: "局限", prompt: "它有哪些局限和失败模式？" },
];

const IDLE_ACTIVITY: AiChatActivity = {
  busy: false,
  waitingApproval: false,
  activeTools: 0,
  reconnecting: false,
  cancelling: false,
  needsVerify: false,
  activeMeta: undefined,
  hasTimeline: false,
  timelineRunning: false,
};

const EMPTY_SKILLS: readonly Skill[] = [];

export function SessionsPanel({
  hasProject,
  importBusy,
  onImportSources,
  projectId,
  sessions,
  session,
  messages,
  files,
  paper,
  chatScope,
  onChatScopeChange,
  chatMode,
  onChatModeChange,
  onSaveMemory,
  modelIds,
  modelId,
  respond,
  onApprovalDecision,
  onSelect,
  onCreate,
  onModel,
  preferences,
  onPrefs,
  onOpenSettings,
  onPapers,
  skillsRefreshKey = 0,
  onRefSelect,
  readerPage = 1,
  notesMeta = null,
  attachedSelection = null,
  attachedMarks = [],
  visualConsent = false,
  modelSupportsVision = false,
  onVisualConsentChange,
  onRemoveSelection,
  onRemoveMark,
  onClearReadingContext,
  onLocateSelection,
  onLocatePreview,
  onStudioApplied,
  onReloadStudioLayer,
  draftRequest = null,
  onTurnDispatched,
  onVerifySession,
}: SessionsPanelProps) {
  const currentFileId = paper?.id ?? null;
  const currentFileName = paper?.name ?? null;
  const models = useMemo(
    () => toChatModels(modelIds.length ? modelIds : modelId ? [modelId] : []),
    [modelIds, modelId],
  );
  const seed = useMemo(() => seedOf(messages, files), [messages, files]);
  const sources = useMemo(() => ({ files, jump: onRefSelect }), [files, onRefSelect]);
  const [activity, setActivity] = useState<AiChatActivity>(IDLE_ACTIVITY);
  const archive = useRunArchive(session?.id, activity.busy);
  const steeringArchive = useArchivedSteering(session?.id, archive.rows, activity.busy);
  // 记录曾授权读图的选区指纹：同一选区二次发问时提示授权已复位
  const [visualResetForSelection, setVisualResetForSelection] = useState<string | null>(null);

  // 协作核对与记忆弹窗均绑定到当前会话/项目，切换时自然隔离，不跨项目残留
  const scopeKey =
    projectId && (!session || session.project_id === projectId)
      ? projectId + "/" + (session?.id ?? "")
      : null;
  const [teamFor, setTeamFor] = useState<string | null>(null);
  const team = teamFor !== null && teamFor === scopeKey && chatMode === "agent";
  const [dialog, setDialog] = useState<{
    scope: string;
    kind: "open-memory" | "open-mcp";
  } | null>(null);
  if (dialog && dialog.scope !== scopeKey) setDialog(null);
  const memoryOpen = dialog?.kind === "open-memory" && dialog.scope === scopeKey;
  const closeDialog = () => setDialog((current) => (current === dialog ? null : current));
  if (teamFor && teamFor !== scopeKey) setTeamFor(null);

  // 按项目隔离拉取真实 ProjectSkill，切项目后旧项目技能立即失效
  const [skillsState, setSkillsState] = useState<{
    projectId: string;
    status: ProjectSkillsStatus;
    items: Skill[];
  }>({ projectId: "", status: "idle", items: [] });
  const [skillRetry, setSkillRetry] = useState(0);

  useEffect(() => {
    if (!projectId) return;
    const controller = new AbortController();
    send<Library>("GET", "/api/projects/" + projectId + "/skills", undefined, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) {
          setSkillsState({ projectId, status: "ready", items: data.items });
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setSkillsState({ projectId, status: "error", items: [] });
        }
      });
    return () => controller.abort();
  }, [projectId, skillsRefreshKey, skillRetry]);

  const { projectId: skillsProjectId, status: skillsLoadStatus, items: skillsItems } = skillsState;
  const projectSkills = useMemo(
    () => (skillsProjectId === projectId ? skillsItems : EMPTY_SKILLS),
    [skillsProjectId, skillsItems, projectId],
  );
  const projectSkillsStatus: ProjectSkillsStatus = !projectId
    ? "idle"
    : skillsProjectId === projectId
      ? skillsLoadStatus
      : "loading";

  const restoreComposerFocusRef = useRef<(() => void) | null>(null);
  const registerComposerFocus = useCallback((focus: (() => void) | null) => {
    restoreComposerFocusRef.current = focus;
  }, []);
  const restoreComposerFocus = useCallback(() => {
    restoreComposerFocusRef.current?.();
  }, []);
  const openTimelineRef = useRef<(() => boolean) | null>(null);
  const registerTimelineOpener = useCallback((opener: (() => boolean) | null) => {
    openTimelineRef.current = opener;
  }, []);

  const isPdfPaper = Boolean(paper && !isMarkdown(paper.name));
  const activeNotesMeta = notesMeta && paper && notesMeta.fileId === paper.id ? notesMeta : null;
  const currentBinding: ReaderBinding | null = useMemo(
    () =>
      paper && isPdfPaper
        ? {
            fileId: paper.id,
            fileName: paper.name,
            isPdf: true,
            page: readerPage,
            sourceHash: activeNotesMeta?.sourceHash ?? null,
            notesVersion: activeNotesMeta?.version ?? null,
            selection: attachedSelection,
            selectedMarks: attachedMarks,
            visualAllowOnce: visualConsent,
          }
        : null,
    [
      paper,
      isPdfPaper,
      readerPage,
      activeNotesMeta?.sourceHash,
      activeNotesMeta?.version,
      attachedSelection,
      attachedMarks,
      visualConsent,
    ],
  );
  const visualGuard = useMemo(
    () =>
      evaluateVisualConsentGuard({
        binding: currentBinding,
        modelSupportsVision,
        chatMode,
      }),
    [currentBinding, modelSupportsVision, chatMode],
  );
  const selectionIdentity = useMemo(
    () =>
      attachedSelection?.box
        ? JSON.stringify([currentFileId, attachedSelection.page, attachedSelection.box])
        : null,
    [currentFileId, attachedSelection],
  );
  const wasVisualResetOnSameSelection = Boolean(
    selectionIdentity && visualResetForSelection === selectionIdentity && !visualConsent,
  );
  const evaluateVisualPrompt = useCallback(
    (draftText: string) =>
      detectVisualIntentWithoutConsent({
        text: draftText,
        binding: currentBinding,
        visualConsent,
        guard: visualGuard,
        wasResetOnSameSelection: wasVisualResetOnSameSelection,
      }),
    [currentBinding, visualConsent, visualGuard, wasVisualResetOnSameSelection],
  );

  // 发问那一刻的活动文件、范围、模式、阅读绑定与协作意图随本轮定格：中途切换不污染正在执行的回合
  const snapshotRef = useRef({
    activeFileId: currentFileId,
    activeFileName: currentFileName,
    scope: chatScope,
    mode: chatMode,
    team,
    readingBinding: currentBinding,
  });
  useEffect(() => {
    snapshotRef.current = {
      activeFileId: currentFileId,
      activeFileName: currentFileName,
      scope: chatScope,
      mode: chatMode,
      team,
      readingBinding: currentBinding,
    };
  }, [currentFileId, currentFileName, chatScope, chatMode, team, currentBinding]);

  const handleActivityChange = useCallback((next: AiChatActivity) => {
    setActivity((prev) =>
      prev.busy === next.busy &&
      prev.waitingApproval === next.waitingApproval &&
      prev.activeTools === next.activeTools &&
      prev.reconnecting === next.reconnecting &&
      prev.cancelling === next.cancelling &&
      prev.needsVerify === next.needsVerify &&
      prev.hasTimeline === next.hasTimeline &&
      prev.timelineRunning === next.timelineRunning &&
      Object.is(prev.activeMeta, next.activeMeta)
        ? prev
        : next,
    );
  }, []);

  const handleSlashMenuOpenChange = useCallback(
    (open: boolean) => {
      if (open && projectId && projectSkillsStatus === "error") {
        setSkillRetry((count) => count + 1);
      }
    },
    [projectId, projectSkillsStatus],
  );

  // 菜单里只放标题与 id，切过去由外层重新拉消息
  const history = useMemo<AiChatHistoryItem[]>(
    () =>
      sessions.map((row) => ({
        id: row.id,
        title: row.title || "新对话",
        group: "最近",
        messages: [],
      })),
    [sessions],
  );

  const memoryEnabled = session?.memory?.enabled ?? true;
  const memoryHasBrief = Boolean(session?.memory?.brief);

  const hasTimeline = Boolean(activity.hasTimeline || archive.rows.length > 0);
  const timelineRunning = Boolean(
    activity.timelineRunning || archive.rows.some((row) => row.status === "running"),
  );

  const slashItems = useMemo(
    () =>
      buildSlashItems({
        scope: chatScope,
        mode: chatMode,
        paperName: currentFileName,
        fileCount: files.length,
        team,
        memoryEnabled,
        memoryHasBrief,
        hasTimeline,
        timelineRunning,
        skills: projectSkills,
        skillsStatus: projectSkillsStatus,
      }),
    [
      chatScope,
      chatMode,
      currentFileName,
      files.length,
      team,
      memoryEnabled,
      memoryHasBrief,
      hasTimeline,
      timelineRunning,
      projectSkills,
      projectSkillsStatus,
    ],
  );

  const handleSlashSelect = useCallback(
    (item: SlashCommandItem, context: { value: string; trigger: SlashTrigger | null }) => {
      const stripped = stripLeadingSlashToken(context.value, context.trigger);
      const action = item.action;
      let keepFocus = true;
      switch (action.kind) {
        case "mode":
          onChatModeChange(action.mode);
          if (action.mode === "rag") setTeamFor(null);
          break;
        case "scope":
          onChatScopeChange(action.scope);
          break;
        case "toggle-team":
          if (chatMode === "rag") onChatModeChange("agent");
          setTeamFor(team ? null : scopeKey);
          break;
        case "open-memory":
        case "open-mcp":
          if (scopeKey) setDialog({ scope: scopeKey, kind: action.kind });
          keepFocus = !scopeKey;
          break;
        case "open-papers":
          onPapers(document.activeElement);
          keepFocus = false;
          break;
        case "open-timeline":
          keepFocus = !openTimelineRef.current?.();
          break;
        case "open-skill-settings":
          onOpenSettings();
          keepFocus = false;
          break;
        case "insert-skill":
        case "prefill": {
          if (chatMode === "rag") onChatModeChange("agent");
          const draft =
            action.kind === "insert-skill"
              ? insertSkillMention(stripped.text, action.name)
              : applyDraftPrefix(stripped.text, action.prefix);
          return { nextValue: draft.text, nextCaret: draft.caret };
        }
      }
      if (keepFocus && !context.trigger) return;
      return {
        nextValue: stripped.text,
        nextCaret: context.trigger ? stripped.caret : undefined,
        keepFocus,
      };
    },
    [chatMode, onChatModeChange, onChatScopeChange, onOpenSettings, onPapers, scopeKey, team],
  );

  if (!hasProject) {
    return (
      <section className="shelfMain" aria-label="会话">
        <div className="cardBody cardBodyCentered">
          <EmptyState title="未选择项目" icon={<MessagesSquare size={20} strokeWidth={1.75} />} />
        </div>
      </section>
    );
  }

  // 直接对比 AiChat 正在执行回合的真实 version.meta，重试/编辑/切栏审批都不需要额外镜像
  const rawActiveSnap = activity.busy ? readTurnMeta(activity.activeMeta) : null;
  const activeSnap =
    rawActiveSnap && rawActiveSnap.activeFileName === undefined
      ? {
          ...rawActiveSnap,
          activeFileName:
            (rawActiveSnap.activeFileId ?? rawActiveSnap.fileId)
              ? (files.find(
                  (item) => item.id === (rawActiveSnap.activeFileId ?? rawActiveSnap.fileId),
                )?.name ?? null)
              : null,
        }
      : rawActiveSnap;

  const snapshotDiff = inspectTurnSnapshotDiff({
    activeSnap,
    nextScope: chatScope,
    nextMode: chatMode,
    nextFileId: currentFileId,
    nextFileName: currentFileName,
  });

  const composerScope = (
    <Tooltip
      content={
        chatScope === "file"
          ? "当前范围：当前论文（点击切换到全项目）"
          : `当前范围：全项目 · ${files.length} 篇（点击切换到当前论文）`
      }
    >
      <button
        type="button"
        className={styles.scopeToggle}
        data-scope={chatScope}
        aria-label={
          chatScope === "file"
            ? "问答范围：当前论文，点击切换到全项目"
            : "问答范围：全项目，点击切换到当前论文"
        }
        onClick={() => onChatScopeChange(chatScope === "file" ? "project" : "file")}
      >
        {chatScope === "project" ? (
          <FolderOpen size={13} strokeWidth={1.75} aria-hidden="true" />
        ) : (
          <FileText size={13} strokeWidth={1.75} aria-hidden="true" />
        )}
        <span className={styles.scopeTextFull}>
          {chatScope === "project" ? "全项目" : "当前论文"}
        </span>
        <span className={styles.scopeTextShort} aria-hidden="true">
          {chatScope === "project" ? "全项目" : "单篇"}
        </span>
      </button>
    </Tooltip>
  );

  const attachedCount = (attachedSelection ? 1 : 0) + attachedMarks.length;
  const showVisualConsentControl = Boolean(
    isPdfPaper && attachedSelection?.box && attachedMarks.length <= 1 && chatMode === "agent",
  );

  const composerBanner =
    chatMode === "rag" || team || attachedCount > 0 ? (
      <>
        {chatMode === "rag" ? (
          <span className={styles.modeTag}>
            <Zap size={11} strokeWidth={1.9} aria-hidden="true" />
            <span>快速问答</span>
            <button
              type="button"
              className={styles.tagDismiss}
              aria-label="切回默认研究模式"
              title="切回默认研究模式"
              onClick={() => onChatModeChange("agent")}
            >
              <X size={11} strokeWidth={2} aria-hidden="true" />
            </button>
          </span>
        ) : null}
        {team ? (
          <span className={styles.teamTag} role="status">
            <UsersRound size={11} strokeWidth={1.9} aria-hidden="true" />
            <span>协作核对 · 下轮按需分工</span>
            <button
              type="button"
              className={styles.tagDismiss}
              aria-label="关闭协作核对"
              title="关闭协作核对"
              onClick={() => setTeamFor(null)}
            >
              <X size={11} strokeWidth={2} aria-hidden="true" />
            </button>
          </span>
        ) : null}
        {attachedSelection ? (
          <span className={styles.contextTag}>
            <button
              type="button"
              className={styles.contextLocate}
              title={`定位到第 ${attachedSelection.page} 页选区`}
              onClick={() =>
                onLocateSelection?.({
                  page: attachedSelection.page,
                  box: attachedSelection.box,
                })
              }
            >
              <Scan size={11} strokeWidth={1.85} aria-hidden="true" />
              <span className={styles.contextText}>
                第 {attachedSelection.page} 页 ·{" "}
                {attachedSelection.box
                  ? "框选区域"
                  : attachedSelection.quote
                    ? attachedSelection.quote.slice(0, 16)
                    : "选区"}
              </span>
            </button>
            <button
              type="button"
              className={styles.tagDismiss}
              aria-label="移除选区"
              title="移除选区"
              onClick={() => onRemoveSelection?.()}
            >
              <X size={11} strokeWidth={2} aria-hidden="true" />
            </button>
          </span>
        ) : null}
        {attachedMarks.map((mark) => (
          <span key={mark.id} className={styles.contextTag}>
            <button
              type="button"
              className={styles.contextLocate}
              title={`定位到第 ${mark.page} 页标注：${mark.label}`}
              onClick={() =>
                onLocateSelection?.({
                  page: mark.page,
                  box: mark.box,
                })
              }
            >
              <span
                className={styles.markDot}
                style={{ background: inkColor(mark.ink as Ink) }}
                aria-hidden="true"
              />
              <span className={styles.contextText}>
                P{mark.page} · {mark.label}
              </span>
            </button>
            <button
              type="button"
              className={styles.tagDismiss}
              aria-label={`移除第 ${mark.page} 页标注`}
              title="移除此标注"
              onClick={() => onRemoveMark?.(mark.id)}
            >
              <X size={11} strokeWidth={2} aria-hidden="true" />
            </button>
          </span>
        ))}
        {showVisualConsentControl ? (
          <Tooltip
            content={
              visualGuard.allowed
                ? visualConsent
                  ? "仅本轮发送此单个选框截图，发送或改动选区后自动失效"
                  : "默认不发送图像；点击仅允许本轮发送此单个选框供视觉模型查看"
                : (visualGuard.message ?? "当前无法开启局部读图")
            }
          >
            <button
              type="button"
              className={styles.visionToggle}
              aria-pressed={visualConsent && visualGuard.allowed}
              disabled={!visualGuard.allowed}
              onClick={() => onVisualConsentChange?.(!visualConsent)}
            >
              <ScanEye size={12} strokeWidth={1.85} aria-hidden="true" />
              <span>
                {visualConsent && visualGuard.allowed
                  ? "本次允许读图"
                  : !modelSupportsVision
                    ? "未声明视觉"
                    : wasVisualResetOnSameSelection
                      ? "授权已复位 · 允许读图"
                      : "允许本次读图"}
              </span>
            </button>
          </Tooltip>
        ) : null}
        {attachedCount >= 2 ? (
          <button
            type="button"
            className={styles.clearContextBtn}
            onClick={() => onClearReadingContext?.()}
          >
            全部清空
          </button>
        ) : null}
      </>
    ) : null;

  return (
    <section className={`shelfMain ${styles.sessionsBody}`} aria-label="会话">
      <ChatContextBar
        scope={chatScope}
        mode={chatMode}
        paperName={currentFileName}
        fileCount={files.length}
        activity={activity}
        snapshotDiff={snapshotDiff}
        team={team}
        memoryEnabled={memoryEnabled}
      />

      {projectId && dialog?.kind === "open-mcp" && dialog.scope === scopeKey && (
        <McpDialog
          projectId={projectId}
          sessionId={session?.id}
          onClose={closeDialog}
          onReturnFocus={restoreComposerFocus}
        />
      )}

      {projectId && scopeKey && (
        <ResearchMemory
          key={scopeKey}
          projectId={projectId}
          session={session}
          files={files}
          messages={memoryOpen ? messages.filter((row) => row.session_id === session?.id) : []}
          onSave={onSaveMemory}
          open={memoryOpen}
          onClose={closeDialog}
          onReturnFocus={restoreComposerFocus}
          onLocate={(target) => {
            setDialog(null);
            onRefSelect(target);
          }}
        />
      )}

      <RunArchive.Provider value={archive}>
        <SteeringArchive.Provider value={steeringArchive}>
          <JumpToSource.Provider value={sources}>
            <AiChat
              /* 仅在切换项目时重挂；首轮创建会话或历史消息到达时由内部平滑同步，保留实时工具轨迹与审批结果 */
              key={projectId ?? "none"}
              chatId={session?.id}
              className={styles.chatSurface}
              models={models}
              defaultModel={modelId}
              selectedModel={modelId}
              respond={respond}
              onApprovalDecision={onApprovalDecision}
              onActivityChange={handleActivityChange}
              initialMessages={seed}
              history={history}
              title={session?.title || "新对话"}
              greeting=""
              placeholder={
                chatScope === "project"
                  ? "问全项目，/ 命令与技能"
                  : paper
                    ? "问论文，/ 命令与技能"
                    : "输入问题，/ 命令与技能"
              }
              suggestions={SUGGESTIONS}
              sourceImport={{
                accept: SOURCE_ACCEPT,
                disabled: !projectId || importBusy,
                onImport: onImportSources,
              }}
              composerScope={composerScope}
              composerBanner={composerBanner}
              sendBlockReason={
                chatMode === "agent" && chatScope === "file" && !currentFileId
                  ? "打开一篇论文，或切换到全项目后再发送。"
                  : undefined
              }
              slashItems={slashItems}
              onSlashSelect={handleSlashSelect}
              onSlashMenuOpenChange={handleSlashMenuOpenChange}
              onRegisterComposerFocus={registerComposerFocus}
              onRegisterTimelineOpener={registerTimelineOpener}
              draftRequest={draftRequest}
              onStudioApplied={onStudioApplied}
              onLocatePreview={onLocatePreview}
              onReloadStudioLayer={onReloadStudioLayer}
              resolveFileName={(fileId) => files.find((item) => item.id === fileId)?.name}
              hasVisualConsent={visualConsent && visualGuard.allowed}
              evaluateVisualPrompt={evaluateVisualPrompt}
              onAuthorizeVisualOnce={() => {
                setVisualResetForSelection(null);
                onVisualConsentChange?.(true);
              }}
              onVerifySession={async (sid) => seedOf((await onVerifySession?.(sid)) ?? [], files)}
              captureMeta={() => {
                const snap = snapshotRef.current;
                if (snap.team) setTeamFor(null);
                if (snap.readingBinding?.visualAllowOnce && selectionIdentity) {
                  setVisualResetForSelection(selectionIdentity);
                }
                onTurnDispatched?.();
                return {
                  ...createTurnSnapshot(snap),
                  ...(snap.readingBinding ? { readingBinding: snap.readingBinding } : {}),
                };
              }}
              pausedContent={
                session &&
                chatMode === "agent" && (
                  <ContinueResearch
                    key={session.id + JSON.stringify(session.memory)}
                    sessionId={session.id}
                    files={files}
                  />
                )
              }
              onModelChange={(next) => onModel(next.id)}
              preferences={preferences}
              onPrefsChange={onPrefs}
              onNewChat={onCreate}
              onSelectChat={onSelect}
              onOpenSettings={onOpenSettings}
            />
          </JumpToSource.Provider>
        </SteeringArchive.Provider>
      </RunArchive.Provider>
    </section>
  );
}
