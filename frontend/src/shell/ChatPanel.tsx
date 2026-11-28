/** 会话面板：中间卡里的正式对话，消息、等待、失败重试都交给 Arc 的 chat-thread */
import { useMemo } from "react";
import { MessagesSquare } from "lucide-react";
import type { Message, Session } from "@/api";
import {
  ChatThread,
  type ChatMessage,
  type ChatThreadLabels,
} from "@/components/arc/chat-thread/chat-thread";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import type { TurnAttempt } from "./useSessions";

export interface ChatPanelProps {
  hasProject: boolean;
  session: Session | null;
  messages: Message[];
  attempt: TurnAttempt | null;
  loading: boolean;
  sending: boolean;
  onSend: (content: string) => void;
  onRetry: () => void;
}

/** 两个人：用户与助手。名字只在气泡上方出现一次，头像只给助手 */
const PEOPLE = [
  { id: "user", name: "你" },
  { id: "assistant", name: "Folio" },
];

const LABELS: ChatThreadLabels = {
  send: "发送",
  attach: "附件",
  attachments: "待发送的文件",
  removeFile: (name) => `移除 ${name}`,
  sending: "发送中",
  sent: "已发送",
  failed: "没发出去",
  retry: "重试",
  today: "今天",
  yesterday: "昨天",
  jumpToLatest: "回到最新",
  newMessages: (count) => `${count} 条新消息`,
};

/** 会话本体。没选会话时给下一步，加载时只说一句在读 */
export function ChatPanel({
  hasProject,
  session,
  messages,
  attempt,
  loading,
  sending,
  onSend,
  onRetry,
}: ChatPanelProps) {
  // 失败的那一轮还没落库，作为一条本地消息挂在最后，重试成功后由服务端两条替换
  const thread = useMemo<ChatMessage[]>(() => {
    const rows: ChatMessage[] = messages.map((message) => ({
      id: message.id,
      authorId: message.role === "user" ? "user" : "assistant",
      text: message.content,
      createdAt: message.created_at,
    }));
    if (attempt) {
      rows.push({
        id: `attempt-${session?.id ?? "none"}`,
        authorId: "user",
        text: attempt.content,
        createdAt: attempt.at,
        status: attempt.status,
      });
    }
    return rows;
  }, [messages, attempt, session?.id]);

  return (
    <main className="card chatCard" aria-label="对话">
      <header className="cardHead">
        <span className="cardTitle chatTitle" title={session?.title}>
          {session?.title ?? "会话"}
        </span>
      </header>

      {!session ? (
        <div className="stageBody emptyStage">
          <EmptyState
            title={hasProject ? "还没有选中会话" : "还没有项目"}
            description={
              hasProject
                ? "左侧新建一个会话，提问会随第一轮对话自动命名"
                : "先在文件页新建一个项目，再回来说话"
            }
            icon={<MessagesSquare size={20} strokeWidth={1.7} />}
          />
        </div>
      ) : loading ? (
        <div className="stageBody emptyStage">
          <p className="chatLoading">正在读取会话…</p>
        </div>
      ) : (
        <div className="chatBody">
          <ChatThread
            className="chatThread"
            participants={PEOPLE}
            currentUserId="user"
            messages={thread}
            typing={sending ? ["assistant"] : []}
            onSend={(draft) => onSend(draft.text)}
            onRetry={onRetry}
            reactions={[]}
            allowAttachments={false}
            composerDisabled={sending}
            placeholder="就这个项目提问，Enter 发送"
            locale="zh-CN"
            labels={LABELS}
            label="会话消息"
          />
        </div>
      )}
    </main>
  );
}
