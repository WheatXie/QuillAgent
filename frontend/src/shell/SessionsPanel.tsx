/** 会话栏：左卡里的对话。历史进 ai-chat 的菜单，回答走后端流式 */
import { useEffect, useMemo, useRef } from "react";
import { FileText, MessagesSquare } from "lucide-react";
import type { FileNode, Message, Session } from "@/api";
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
import { ShelfRail } from "./ActivityRail";
import type { Shelf } from "./model";
import { refChips, type RefTarget } from "./refs";
import { RefList } from "./RefList";

export interface SessionsPanelProps {
  shelf: Shelf;
  onShelfChange: (shelf: Shelf) => void;
  hasProject: boolean;
  sessions: Session[];
  session: Session | null;
  messages: Message[];
  /** 项目内的文件，用来认引用指向哪一篇；已删除的文件查不到 */
  files: FileNode[];
  /** 当前打开、这条对话正在问的论文 */
  paper: FileNode | null;
  models: ChatModel[];
  modelId: string;
  respond: ChatRespond;
  onSelect: (id: string) => void;
  onCreate: () => void;
  onModel: (id: string) => void;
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
  sessions,
  session,
  messages,
  files,
  paper,
  models,
  modelId,
  respond,
  onSelect,
  onCreate,
  onModel,
  onPrefs,
  onOpenSettings,
  onRefSelect,
}: SessionsPanelProps) {
  const currentFileId = paper?.id ?? null;
  const seed = useMemo(() => seedOf(messages, modelId, files), [messages, modelId, files]);

  // 发问时的文件在按发送那一刻定格：之后换文件不改写已经在跑或失败重试的那一轮
  const paperRef = useRef(currentFileId);
  useEffect(() => {
    paperRef.current = currentFileId;
  }, [currentFileId]);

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

  return (
    <aside className="card shelfCard" aria-label="会话">
      <ShelfRail
        shelf={shelf}
        onChange={onShelfChange}
        settingsOpen={false}
        onOpenSettings={onOpenSettings}
      />
      <div className="shelfMain sessionsBody">
        {paper && (
          <div className="chatPaper" title={paper.name}>
            <FileText size={13} strokeWidth={1.75} aria-hidden="true" />
            <span className="chatPaperName">{paper.name}</span>
          </div>
        )}
        <AiChat
          /* 消息是后到的：从空变成有货时重挂一次，否则 ai-chat 的初始消息只在挂载时读一次 */
          key={`${session?.id ?? "new"}:${seed[0]?.id ?? "empty"}`}
          chatId={session?.id}
          className="chatSurface"
          models={models}
          defaultModel={modelId}
          respond={respond}
          initialMessages={seed}
          history={history}
          title={session?.title || "新对话"}
          greeting=""
          placeholder="输入问题"
          suggestions={SUGGESTIONS}
          captureMeta={() => ({ fileId: paperRef.current })}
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
