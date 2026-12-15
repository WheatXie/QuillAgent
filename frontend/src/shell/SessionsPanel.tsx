/** 会话栏：左卡里的对话。顶部整合检索范围与研究 Agent 模式栏，历史进 ai-chat 的菜单，回答走后端流式 */
import { useEffect, useMemo, useRef } from "react";
import { Compass, FileText, FolderOpen, MessagesSquare } from "lucide-react";
import type { ChatMode, ChatScope, FileNode, Message, Session } from "@/api";
import {
  AiChat,
  type AiChatHistoryItem,
  type AiChatMessage,
  type ChatEffort,
  type ChatModel,
  type ChatRef,
  type ChatRespond,
} from "@/components/arc/ai-chat/ai-chat";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import { ShelfRail } from "./ActivityRail";
import type { Shelf } from "./model";
import { refChips, type RefTarget } from "./refs";
import { RefList } from "./RefList";

export interface SessionsPanelProps {
  shelf: Shelf;
  onShelfChange: (shelf: Shelf) => void;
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
  models: ChatModel[];
  modelId: string;
  respond: ChatRespond;
  onApprovalDecision: (approvalId: string, approved: boolean) => Promise<void>;
  onSelect: (id: string) => void;
  onCreate: () => void;
  onModel: (id: string) => void;
  onPrefs: (prefs: { effort: ChatEffort; thinking: boolean }) => void;
  onOpenSettings: () => void;
  /** 点引用条目，交给外层核对文件与位置再跳 */
  onRefSelect: (target: RefTarget) => void;
}

const SCOPE_OPTIONS = [
  { value: "file", label: "单篇" },
  { value: "project", label: "全项目" },
];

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

export function SessionsPanel({
  shelf,
  onShelfChange,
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
  models,
  modelId,
  respond,
  onApprovalDecision,
  onSelect,
  onCreate,
  onModel,
  onPrefs,
  onOpenSettings,
  onRefSelect,
}: SessionsPanelProps) {
  const currentFileId = paper?.id ?? null;
  const seed = useMemo(() => seedOf(messages, modelId, files), [messages, modelId, files]);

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
      <aside className="card shelfCard" aria-label="会话">
        <ShelfRail
          shelf={shelf}
          onChange={onShelfChange}
          settingsOpen={false}
          onOpenSettings={onOpenSettings}
        />
        <div className="shelfMain">
          <div className="cardBody cardBodyCentered">
            <EmptyState title="未选择项目" icon={<MessagesSquare size={20} strokeWidth={1.75} />} />
          </div>
        </div>
      </aside>
    );
  }

  const agentActive = chatMode === "agent";

  return (
    <aside className="card shelfCard" aria-label="会话">
      <ShelfRail
        shelf={shelf}
        onChange={onShelfChange}
        settingsOpen={false}
        onOpenSettings={onOpenSettings}
      />
      <div className="shelfMain sessionsBody">
        <div className="chatContextBar" role="region" aria-label="检索范围与对话模式">
          <div className="chatContextRow">
            <SegmentedControl
              label="检索范围"
              options={SCOPE_OPTIONS}
              value={chatScope}
              className="chatScopeControl"
              onValueChange={(next) => {
                if (next === "file" || next === "project") onChatScopeChange(next);
              }}
            />
            <button
              type="button"
              className="agentModePill"
              data-active={agentActive || undefined}
              aria-pressed={agentActive}
              aria-label={`研究 Agent 模式：${agentActive ? "已开启" : "已关闭"}`}
              title={
                agentActive
                  ? "研究 Agent 已开启：可自主检索、精读、运行 Python 与写笔记"
                  : "快速单轮检索模式：直接基于检索片段作答"
              }
              onClick={() => onChatModeChange(agentActive ? "rag" : "agent")}
            >
              <Compass size={13} strokeWidth={1.75} aria-hidden="true" />
              <span>研究 Agent</span>
            </button>
          </div>
          <div
            className="chatContextMeta"
            title={
              chatScope === "project"
                ? `全项目共 ${files.length} 篇文献`
                : (paper?.name ?? "未打开文献")
            }
          >
            {chatScope === "project" ? (
              <>
                <FolderOpen size={12} strokeWidth={1.75} aria-hidden="true" />
                <span className="chatContextText chatContextCount">全项目 · {files.length} 篇</span>
              </>
            ) : (
              <>
                <FileText size={12} strokeWidth={1.75} aria-hidden="true" />
                <span className="chatContextText">{paper ? paper.name : "未打开文献"}</span>
              </>
            )}
          </div>
        </div>

        <AiChat
          /* 仅在切换项目时重挂；首轮创建会话或历史消息到达时由内部平滑同步，保留实时工具轨迹与审批结果 */
          key={projectId ?? "none"}
          chatId={session?.id}
          className="chatSurface"
          models={models}
          defaultModel={modelId}
          respond={respond}
          onApprovalDecision={onApprovalDecision}
          initialMessages={seed}
          history={history}
          title={session?.title || "新对话"}
          greeting=""
          placeholder="输入问题"
          suggestions={SUGGESTIONS}
          captureMeta={() => ({
            fileId: snapshotRef.current.scope === "project" ? null : snapshotRef.current.fileId,
            scope: snapshotRef.current.scope,
            mode: snapshotRef.current.mode,
          })}
          renderRefs={(refs: ChatRef[]) => <RefList chips={refs} onSelect={onRefSelect} />}
          onModelChange={(next) => onModel(next.id)}
          onPrefsChange={onPrefs}
          onNewChat={onCreate}
          onSelectChat={onSelect}
          onOpenSettings={onOpenSettings}
        />
      </div>
    </aside>
  );
}
