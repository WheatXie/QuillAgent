import { useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import type { MemorySettings, Message, Session } from "@/api";
import { Button } from "@/components/arc/button/button";
import { Dialog, DialogContent, DialogTrigger } from "@/components/arc/dialog/dialog";
import styles from "./ResearchMemory.module.css";

interface Props {
  session: Session | null;
  messages: Message[];
  onSave: (settings: MemorySettings) => Promise<void>;
}

const EMPTY: MemorySettings = { enabled: true, brief: "" };
const LIMIT = 400;

function LastRun({ messages }: { messages: Message[] }) {
  const receipt = messages.findLast((row) => row.research_context)?.research_context;
  if (!receipt) return null;
  const questions = [...receipt.recalled_ids, ...receipt.recent_ids];
  const stats = [
    receipt.used_brief && "已用研究约定",
    `记忆 ${receipt.history_chars.toLocaleString()} 字符`,
    receipt.compressed_count > 0 && `压缩工具结果 ${receipt.compressed_count} 次`,
    receipt.total_tokens && `全程 ${receipt.total_tokens.toLocaleString()}\u00a0tokens`,
  ].filter(Boolean);

  return (
    <section className={styles.receipt} aria-label="上次研究">
      <strong>上次研究</strong>
      {questions.length ? (
        <ul>
          {questions.map((id) => {
            const text = messages.find((row) => row.id === id)?.content;
            return (
              <li key={id}>
                <span>{receipt.recalled_ids.includes(id) ? "找回提问" : "近期问答"}</span>
                <span title={text}>{text || "原消息已不可用"}</span>
              </li>
            );
          })}
        </ul>
      ) : (
        <p>{receipt.enabled ? "没有带入历史问答" : "当时已暂停记忆"}</p>
      )}
      <small>{stats.join(" · ")}</small>
    </section>
  );
}

export function ResearchMemory({ session, messages, onSave }: Props) {
  const saved = session?.memory ?? EMPTY;
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(saved);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const reduced = useReducedMotion();
  const changed = draft.enabled !== saved.enabled || draft.brief.trim() !== saved.brief;

  function changeOpen(next: boolean) {
    if (busy) return;
    if (next) {
      setDraft(saved);
      setError("");
    }
    setOpen(next);
  }

  async function save() {
    if (busy || !changed) return;
    setBusy(true);
    setError("");
    try {
      await onSave({ enabled: draft.enabled, brief: draft.brief.trim() });
      setOpen(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败，请重试");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogTrigger asChild>
        <motion.button
          className={styles.trigger}
          type="button"
          whileTap={reduced ? undefined : { scale: 0.95 }}
          data-active={(saved.enabled && !!saved.brief) || undefined}
          aria-label={saved.enabled ? "会话记忆" : "会话记忆已暂停"}
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path
              d="M4 2.4h7.2a2 2 0 0 1 2 2v9.2H4.6a2 2 0 0 1-2-2V4.4a2 2 0 0 1 2-2Z M2.6 11.8c0-1.2.7-1.9 2-1.9h8.5"
              stroke="currentColor"
              strokeWidth="1.35"
              strokeLinejoin="round"
            />
            <motion.path
              d="M7 2.4v5l1.7-1.2 1.7 1.2v-5"
              fill="currentColor"
              initial={false}
              animate={{ scaleY: saved.enabled ? 1 : 0, opacity: saved.enabled ? 1 : 0 }}
              style={{ originY: 0 }}
              transition={
                reduced ? { duration: 0 } : { type: "spring", stiffness: 450, damping: 22 }
              }
            />
          </svg>
          {saved.enabled ? "会话记忆" : "记忆已暂停"}
        </motion.button>
      </DialogTrigger>
      <DialogContent
        title="会话记忆"
        description="研究 Agent 只回顾相同范围的对话。换一篇论文后各自记，切回去还能接着问。"
      >
        <form
          className={styles.body}
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <button
            type="button"
            role="switch"
            aria-label="使用会话记忆"
            aria-checked={draft.enabled}
            className={styles.toggle}
            disabled={busy}
            onClick={() => setDraft({ ...draft, enabled: !draft.enabled })}
          >
            <span>{draft.enabled ? "使用会话记忆" : "已暂停，下轮只看当前问题"}</span>
            <span className={styles.track} aria-hidden="true">
              <motion.span
                initial={false}
                animate={{ x: draft.enabled ? 15 : 0 }}
                transition={
                  reduced ? { duration: 0 } : { type: "spring", stiffness: 480, damping: 26 }
                }
              />
            </span>
          </button>
          <label className={styles.brief}>
            <span>
              研究约定{" "}
              <small>
                {draft.brief.length} / {LIMIT}
              </small>
            </span>
            <textarea
              aria-label="研究约定"
              maxLength={LIMIT}
              placeholder="例如，比较实验时，先核对数据集和训练轮数，再讲准确率。"
              rows={3}
              value={draft.brief}
              readOnly={busy}
              onChange={(e) => setDraft({ ...draft, brief: e.target.value })}
            />
          </label>
          <small>
            {draft.enabled
              ? "这条约定在本会话的单篇和全项目研究中共用。清空后保存即可移除。"
              : "暂停会保留约定。暂停期间的研究对话不会被后续研究引用。"}
          </small>
          <LastRun messages={messages} />
          {error && <div role="alert">{error}</div>}
          <div className={styles.actions}>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => changeOpen(false)}
              disabled={busy}
            >
              关闭
            </Button>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              loading={busy}
              disabled={!changed || busy}
            >
              保存
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
