/** 会话栏：左卡里的对话。历史进 ai-chat 的菜单，回答走后端流式 */
import { useMemo } from "react";
import { MessagesSquare } from "lucide-react";
import type { Message, Session } from "@/api";
import {
  AiChat,
  type AiChatHistoryItem,
  type AiChatMessage,
  type ChatEffort,
  type ChatModel,
  type ChatRespond,
} from "@/components/arc/ai-chat/ai-chat";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import { ShelfRail } from "./ActivityRail";
import type { Shelf } from "./model";

export interface SessionsPanelProps {
  shelf: Shelf;
  onShelfChange: (shelf: Shelf) => void;
  hasProject: boolean;
  sessions: Session[];
  session: Session | null;
  messages: Message[];
  models: ChatModel[];
  modelId: string;
  respond: ChatRespond;
  onSelect: (id: string) => void;
  onCreate: () => void;
  onModel: (id: string) => void;
  onPrefs: (prefs: { effort: ChatEffort; thinking: boolean }) => void;
  onOpenSettings: () => void;
}

/** 落库的消息转成初始线程。助手那条的模型名用当前选中的补 */
function seedOf(rows: Message[], modelId: string): AiChatMessage[] {
  return rows.map((row) =>
    row.role === "assistant"
      ? {
          id: row.id,
          role: "assistant" as const,
          content: row.content,
          model: modelId,
        }
      : { id: row.id, role: "user" as const, content: row.content },
  );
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
  models,
  modelId,
  respond,
  onSelect,
  onCreate,
  onModel,
  onPrefs,
  onOpenSettings,
}: SessionsPanelProps) {
  const seed = useMemo(() => seedOf(messages, modelId), [messages, modelId]);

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
        <AiChat
          /* 消息是后到的：从空变成有货时重挂一次，否则 ai-chat 的初始消息只在挂载时读一次 */
          key={`${session?.id ?? "new"}:${seed[0]?.id ?? "empty"}`}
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
