/** 会话栏：左卡里的对话。顶部整合检索范围与研究 Agent 模式栏，历史进 ai-chat 的菜单，回答走后端流式 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, MessagesSquare, UsersRound } from "lucide-react";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import { RunArchive, useRunArchive } from "./useRunArchive";
import type { ChatMode, ChatScope, FileNode, MemorySettings, Message, Session } from "@/api";
import {
  AiChat,
  type AiChatActivity,
  type AiChatHistoryItem,
  type AiChatMessage,
  type ChatEffort,
  type ChatRef,
  type ChatRespond,
} from "@/components/arc/ai-chat/ai-chat";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import { ChatContextBar } from "./ChatContextBar";
import { ContinueResearch } from "./ContinueResearch";
import { ResearchMemory } from "./ResearchMemory";
import { refChips, type RefTarget } from "./refs";
import { RefList } from "./RefList";
import { JumpToSource } from "./sourceContext";
import { toChatModels } from "./modelMarks";
import styles from "./SessionsPanel.module.css";

export interface SessionsPanelProps {
  hasProject: boolean;
  projectId: string | null;
  sessions: Session[];
  session: Session | null;
  messages: Message[];
  /** 项目内的文件，用来认引用指向哪一篇；已删除的文件查不到 */
  files: FileNode[];
  /** 当前阅读器打开的文献（单篇模式下锁定此篇） */
  paper: FileNode | null;
  /** 问答检索范围：单篇或全项目 */
  chatScope: ChatScope;
  onChatScopeChange: (scope: ChatScope) => void;
  /** 对话模式：研究 Agent（agent）或快速单轮检索（rag） */
  chatMode: ChatMode;
  onChatModeChange: (mode: ChatMode) => void;
  onSaveMemory: (settings: MemorySettings) => Promise<void>;
  modelIds: string[];
  modelId: string;
  respond: ChatRespond;
  onApprovalDecision: (approvalId: string, approved: boolean) => Promise<void>;
  onSelect: (id: string) => void;
  onCreate: () => void;
  onModel: (id: string) => void;
  preferences: { effort: ChatEffort; thinking: boolean };
  onPrefs: (prefs: { effort: ChatEffort; thinking: boolean }) => void;
  onOpenSettings: () => void;
  /** 点引用条目，交给外层核对文件与位置再跳 */
  onRefSelect: (target: RefTarget) => void;
}

/**
 * 落库的消息转成初始线程。
 * 用户那条带上发问时的文件，助手那条带上可点的引用；页码与条目都来自落库的 refs。
 */
function seedOf(rows: Message[], modelId: string, files: FileNode[]): AiChatMessage[] {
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
      model: modelId,
      team: row.research_context?.team,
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

interface TurnSnapshotMeta {
  fileId?: string | null;
  scope?: ChatScope;
  mode?: ChatMode;
}

function readTurnMeta(meta: unknown): TurnSnapshotMeta | null {
  if (!meta || typeof meta !== "object") return null;
  const record = meta as Record<string, unknown>;
  const parsed: TurnSnapshotMeta = {};
  if ("fileId" in record) {
    parsed.fileId = typeof record.fileId === "string" ? record.fileId : null;
  }
  if (record.scope === "file" || record.scope === "project") {
    parsed.scope = record.scope;
  }
  if (record.mode === "agent" || record.mode === "rag") {
    parsed.mode = record.mode;
  }
  return parsed;
}

const TEAM_HINT = "本次提问会并行调用两位只读助手，额外消耗模型用量。";

const IDLE_ACTIVITY: AiChatActivity = {
  busy: false,
  waitingApproval: false,
  activeTools: 0,
  activeMeta: undefined,
};

export function SessionsPanel({
  hasProject,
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
  onRefSelect,
}: SessionsPanelProps) {
  const currentFileId = paper?.id ?? null;
  const models = useMemo(
    () => toChatModels(modelIds.length ? modelIds : modelId ? [modelId] : []),
    [modelIds, modelId],
  );
  const seed = useMemo(() => seedOf(messages, modelId, files), [messages, modelId, files]);
  const sources = useMemo(() => ({ files, jump: onRefSelect }), [files, onRefSelect]);
  const [activity, setActivity] = useState<AiChatActivity>(IDLE_ACTIVITY);
  const archive = useRunArchive(session?.id, activity.busy);
  const scopeKey = session?.id ?? projectId;
  const [teamFor, setTeamFor] = useState<string | null>(null);
  const team = teamFor !== null && teamFor === scopeKey && chatMode === "agent";
  if (teamFor && !team) setTeamFor(null);

  // 发问那一刻的文件、范围与模式随这一轮定格：中途切换不污染正在执行的回合
  const snapshotRef = useRef<{ fileId: string | null; scope: ChatScope; mode: ChatMode }>({
    fileId: currentFileId,
    scope: chatScope,
    mode: chatMode,
  });
  useEffect(() => {
    snapshotRef.current = {
      fileId: currentFileId,
      scope: chatScope,
      mode: chatMode,
    };
  }, [currentFileId, chatScope, chatMode]);

  const handleActivityChange = useCallback((next: AiChatActivity) => {
    setActivity((prev) =>
      prev.busy === next.busy &&
      prev.waitingApproval === next.waitingApproval &&
      prev.activeTools === next.activeTools &&
      Object.is(prev.activeMeta, next.activeMeta)
        ? prev
        : next,
    );
  }, []);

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
  const activeSnap = activity.busy ? readTurnMeta(activity.activeMeta) : null;
  const activeTurnMode: ChatMode | null = activeSnap?.mode ?? null;
  const lockedScope: ChatScope | null = activeSnap?.scope ?? (activeSnap?.fileId ? "file" : null);
  const snapshotDiffers = Boolean(
    activeSnap &&
    ((lockedScope !== null && lockedScope !== chatScope) ||
      (activeSnap.mode !== undefined && activeSnap.mode !== chatMode) ||
      (lockedScope === "file" &&
        "fileId" in activeSnap &&
        (activeSnap.fileId ?? null) !== currentFileId)),
  );

  return (
    <section className={`shelfMain ${styles.sessionsBody}`} aria-label="会话">
      <ChatContextBar
        scope={chatScope}
        onScopeChange={onChatScopeChange}
        mode={chatMode}
        onModeChange={onChatModeChange}
        paperName={paper?.name ?? null}
        fileCount={files.length}
        activity={activity}
        activeTurnMode={activeTurnMode}
        snapshotDiffers={snapshotDiffers}
        memory={
          <>
            <Tooltip content={TEAM_HINT} side="bottom">
              <button
                type="button"
                className={styles.team}
                role="switch"
                aria-checked={team}
                onClick={() => setTeamFor(team ? null : scopeKey)}
              >
                {team ? <Check size={14} aria-hidden /> : <UsersRound size={14} aria-hidden />}
                协作核对
              </button>
            </Tooltip>
            <ResearchMemory
              key={session?.id ?? projectId}
              session={session}
              messages={messages}
              onSave={onSaveMemory}
            />
          </>
        }
      />

      {team && !activity.busy && (
        <p role="status" className={styles.teamNote}>
          {TEAM_HINT}
        </p>
      )}

      <RunArchive.Provider value={archive}>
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
                ? "围绕全项目文献提问"
                : paper
                  ? "围绕当前文献提问"
                  : "输入问题"
            }
            suggestions={SUGGESTIONS}
            captureMeta={() => {
              if (team) setTeamFor(null);
              return {
                fileId: snapshotRef.current.scope === "project" ? null : snapshotRef.current.fileId,
                scope: snapshotRef.current.scope,
                mode: snapshotRef.current.mode,
                team,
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
            renderRefs={(refs: ChatRef[]) => <RefList chips={refs} onSelect={onRefSelect} />}
            onModelChange={(next) => onModel(next.id)}
            preferences={preferences}
            onPrefsChange={onPrefs}
            onNewChat={onCreate}
            onSelectChat={onSelect}
            onOpenSettings={onOpenSettings}
          />
        </JumpToSource.Provider>
      </RunArchive.Provider>
    </section>
  );
}
