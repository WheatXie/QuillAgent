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
  /** 外部受控打开状态：供统一命令中枢的 /memory 复用真实弹窗 */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** 无独立触发按钮时，关闭弹窗后交由外层将焦点安全归还到同一输入框 */
  onReturnFocus?: () => void;
  /** 收进斜杠菜单后不单独在顶栏渲染独立按钮 */
  hideTrigger?: boolean;
}

const EMPTY: MemorySettings = { enabled: true, brief: "" };
const LIMIT = 400;

function ResearchHistory({ messages }: { messages: Message[] }) {
  const [selected, setSelected] = useState("");
  const runs = messages.flatMap((row, index) => {
    if (!row.research_context) return [];
    const previous = messages[index - 1];
    const title = previous?.role === "user" ? previous.content.trim() : "研究问答";
    return [{ row, title }];
  });
  const current = runs.find(({ row }) => row.id === selected) ?? runs.at(-1);
  const receipt = current?.row.research_context;
  if (!current || !receipt) return null;
  const refs = current.row.refs.filter((ref) => ref.kind === "evidence");
  const missing = refs.filter((ref) => ref.locatable === false).length;
  const used = new Set(refs.flatMap((ref) => ref.evidence_ids ?? [])).size;
  const questions = [...receipt.recalled_ids, ...receipt.recent_ids];
  const stats = [
    receipt.resumed_steps !== undefined &&
      (receipt.resumed_steps ? `接续了 ${receipt.resumed_steps} 轮工具结果` : "从原问题恢复"),
    receipt.used_brief && "已用研究约定",
    receipt.skills?.length && "已用 Skill · " + receipt.skills.join("、"),
    receipt.skipped_skills?.length && "超出本轮预算，跳过 " + receipt.skipped_skills.join("、"),
    receipt.selection &&
      `${receipt.selection === "model" ? "模型筛选" : "已回到本地筛选"} ${((receipt.selection_ms ?? 0) / 1000).toFixed(1)} 秒${receipt.selection_tokens != null ? ` · ${receipt.selection_tokens} tokens` : ""}`,
    `记忆 ${receipt.history_chars.toLocaleString()} 字符`,
    receipt.compressed_count > 0 && `压缩工具结果 ${receipt.compressed_count} 次`,
    receipt.total_tokens != null &&
      `回执累计 ${receipt.total_tokens.toLocaleString("zh-CN")}\u00a0tokens`,
  ].filter(Boolean);

  return (
    <section className={styles.receipt} aria-label="研究记录">
      <div className={styles.runHead}>
        <strong>{current === runs.at(-1) ? "上次研究" : "研究记录"}</strong>
        {runs.length > 1 && (
          <select
            value={current.row.id}
            aria-label="查看其他研究回合"
            onChange={(event) => setSelected(event.target.value)}
          >
            {runs
              .map(({ row, title }, i) => (
                <option key={row.id} value={row.id}>
                  第 {i + 1} 次 · {title.slice(0, 26)}
                </option>
              ))
              .reverse()}
          </select>
        )}
      </div>
      <div aria-live="polite" className={styles.runStats}>
        <span title={current.title}>{current.title}</span>
        {receipt.registered != null && (
          <small>
            搜索 {receipt.searches} 次 · 精读 {receipt.reads} 次 · 登记 {receipt.registered} 条证据
            · 引用 {used} 条
          </small>
        )}
        {!!receipt.tool_errors && <small>有 {receipt.tool_errors} 次工具调用失败</small>}
        {!!missing && <small>有 {missing} 个编号无法定位，请核对原文。</small>}
      </div>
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

export function ResearchMemory({
  session,
  messages,
  onSave,
  open: openProp,
  onOpenChange,
  onReturnFocus,
  hideTrigger = false,
}: Props) {
  const saved = session?.memory ?? EMPTY;
  const [localOpen, setLocalOpen] = useState(false);
  const open = openProp ?? localOpen;
  const [prevOpen, setPrevOpen] = useState(open);
  const [draft, setDraft] = useState(saved);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const reduced = useReducedMotion();
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setDraft(saved);
      setError("");
    }
  }
  const changed =
    draft.enabled !== saved.enabled ||
    draft.brief.trim() !== saved.brief ||
    (draft.strategy ?? "local") !== (saved.strategy ?? "local");

  function changeOpen(next: boolean) {
    if (busy) return;
    if (next) {
      setDraft(saved);
      setError("");
    }
    if (openProp === undefined) setLocalOpen(next);
    onOpenChange?.(next);
    if (!next && open) {
      onReturnFocus?.();
    }
  }

  async function save() {
    if (busy || !changed) return;
    setBusy(true);
    setError("");
    try {
      await onSave({ ...draft, brief: draft.brief.trim() });
      if (openProp === undefined) setLocalOpen(false);
      onOpenChange?.(false);
      onReturnFocus?.();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败，请重试");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      {!hideTrigger ? (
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
      ) : null}
      <DialogContent
        title="会话记忆"
        description="研究 Agent 只回顾相同范围的对话。换一篇论文后各自记，切回去还能接着问。"
        onCloseAutoFocus={(event) => {
          if (!onReturnFocus) return;
          event.preventDefault();
          onReturnFocus();
        }}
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
          {draft.enabled && (
            <fieldset className={styles.strategy} disabled={busy}>
              <legend>如何找回较早的提问</legend>
              <div className={styles.options}>
                {(["local", "model"] as const).map((strategy) => (
                  <label key={strategy}>
                    <input
                      type="radio"
                      name="memory-strategy"
                      value={strategy}
                      checked={(draft.strategy ?? "local") === strategy}
                      onChange={() => setDraft({ ...draft, strategy })}
                    />
                    {strategy === "local" ? "本地匹配" : "模型筛选"}
                  </label>
                ))}
              </div>
              <small>
                {draft.strategy === "model"
                  ? "额外发给当前模型本轮问题和最多 12 条旧提问片段，不含旧答案。最多等 10 秒，失败时改用本地匹配。"
                  : "按关键词和数值找回最多两条相关提问，无需额外请求。"}
              </small>
            </fieldset>
          )}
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
              : "约定会保留。暂停期间的研究不会被后续引用，中断后需要重新提问。"}
          </small>
          <ResearchHistory messages={messages} />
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
