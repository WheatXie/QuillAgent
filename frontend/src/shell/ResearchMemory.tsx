import { useState } from "react";
import type { MemorySettings, Message } from "@/api";
import { Button } from "@/components/arc/button/button";
import { Dialog, DialogContent } from "@/components/arc/dialog/dialog";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import { MemorySwitch, ProjectReview, type ReviewContext } from "./ProjectReview";
import styles from "./ResearchMemory.module.css";

interface Props extends ReviewContext {
  onSave: (settings: MemorySettings) => Promise<void>;
  open: boolean;
  onClose: () => void;
  onReturnFocus: () => void;
}

const sections = [
  { value: "session", label: "会话记忆" },
  { value: "project", label: "项目约定" },
  { value: "steps", label: "经验步骤" },
];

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
    receipt.agreement_ids?.length && `已用 ${receipt.agreement_ids.length} 条项目约定`,
    receipt.candidate_id && "曾提取项目约定，可到项目约定查看",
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

export function ResearchMemory({ open, onClose, onReturnFocus, onSave, ...context }: Props) {
  const { session, messages } = context;
  const saved = session?.memory ?? EMPTY;
  const [section, setSection] = useState("session");
  const [draft, setDraft] = useState(saved);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [prevOpen, setPrevOpen] = useState(open);
  if (prevOpen !== open) {
    setPrevOpen(open);
    if (open) {
      setDraft(saved);
      setSection("session");
      setError("");
    }
  }
  const changed =
    draft.enabled !== saved.enabled ||
    draft.brief.trim() !== saved.brief ||
    (draft.strategy ?? "local") !== (saved.strategy ?? "local");

  async function save() {
    if (busy || !changed) return;
    setBusy(true);
    setError("");
    try {
      await onSave({ ...draft, brief: draft.brief.trim() });
      onClose();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败，请重试");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !busy) onClose();
      }}
    >
      <DialogContent
        title="研究记忆"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          onReturnFocus();
        }}
      >
        <fieldset className={styles.strategy} disabled={busy}>
          <SegmentedControl
            label="记忆范围"
            options={sections}
            value={section}
            onValueChange={setSection}
          />
        </fieldset>
        {section === "session" ? (
          <form
            className={styles.body}
            onSubmit={(event) => {
              event.preventDefault();
              void save();
            }}
          >
            <MemorySwitch
              label="使用会话记忆"
              enabled={draft.enabled}
              disabled={busy}
              onToggle={() => setDraft({ ...draft, enabled: !draft.enabled })}
            />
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
                ? "本会话按研究范围回顾历史，单篇与全项目共用这条约定。"
                : "约定会保留。暂停期间的研究不会被后续引用，中断后需要重新提问。"}
            </small>
            <ResearchHistory messages={messages} />
            {error && <div role="alert">{error}</div>}
            <div className={styles.actions}>
              <Button type="button" variant="ghost" size="sm" onClick={onClose} disabled={busy}>
                关闭
              </Button>
              <Button
                type="submit"
                variant="primary"
                size="sm"
                loading={busy}
                disabled={!changed || busy}
              >
                {saved.brief && !draft.brief.trim() ? "确认清空并保存" : "保存"}
              </Button>
            </div>
          </form>
        ) : section === "steps" && !session ? (
          <small>先开始一次对话，再启用项目经验步骤。</small>
        ) : (
          <ProjectReview
            key={section}
            {...context}
            steps={section === "steps"}
            busy={busy}
            setBusy={setBusy}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}
