import { useEffect, useMemo, useState, type FormEvent } from "react";
import { motion, useReducedMotion } from "motion/react";
import { ApiFailure, type FileNode, type Message, type Session } from "@/api";
import { Button } from "@/components/arc/button/button";
import { refChips, type RefTarget } from "./refs";
import {
  behaviors,
  feedbackAnswers,
  memoryReview,
  preferences,
  procedureActions,
  signals,
  type Agreements,
  type Procedures,
  type Review,
} from "./memoryReview";
import s from "./ResearchMemory.module.css";

export interface ReviewContext {
  projectId: string;
  session: Session | null;
  messages: Message[];
  files: FileNode[];
  onLocate: (target: RefTarget) => void;
}

interface Props extends ReviewContext {
  steps: boolean;
  busy: boolean;
  setBusy: (value: boolean) => void;
}

const status = {
  pending: "待审阅",
  confirmed: "已确认",
  stale: "来源失效",
  conflict: "冲突，已停用",
  observing: "观察中",
  approved: "已批准",
  rejected: "已拒绝",
  revoked: "已撤销",
};

type Change = (suffix: string, body?: object) => void;

interface SwitchProps {
  label: string;
  enabled: boolean;
  disabled?: boolean;
  warning?: string;
  onToggle: () => void;
}

export function MemorySwitch({ label, enabled, disabled, warning, onToggle }: SwitchProps) {
  const reduced = useReducedMotion();
  const [asking, setAsking] = useState(false);
  if (asking)
    return (
      <div className={s.fields}>
        <small role="alert">{warning}</small>
        <Button size="sm" variant="ghost" onClick={() => setAsking(false)}>
          取消
        </Button>
        <Button
          size="sm"
          variant="danger"
          onClick={() => {
            setAsking(false);
            onToggle();
          }}
        >
          确认关闭
        </Button>
      </div>
    );
  return (
    <button
      type="button"
      role="switch"
      aria-checked={enabled}
      className={s.toggle}
      disabled={disabled}
      onClick={() => {
        if (enabled && warning) setAsking(true);
        else onToggle();
      }}
    >
      {label}
      <span className={s.track} aria-hidden="true">
        <motion.span
          initial={false}
          animate={{ x: enabled ? 15 : 0 }}
          transition={reduced ? { duration: 0 } : { type: "spring", stiffness: 480, damping: 26 }}
        />
      </span>
    </button>
  );
}

function options(entries: string[][]) {
  return entries.map(([value, label]) => (
    <option key={value} value={value}>
      {label}
    </option>
  ));
}

export function ProjectReview({ steps, busy, setBusy, ...context }: Props) {
  const { projectId, session } = context;
  const sessionId = steps ? session?.id : undefined;
  const api = useMemo(() => memoryReview(projectId, sessionId), [projectId, sessionId]);
  const [view, setView] = useState<Review>();
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    api.read(controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setView(data);
      },
      (reason: unknown) => {
        if (!controller.signal.aborted)
          setError(reason instanceof Error ? reason.message : "读取失败");
      },
    );
    return () => controller.abort();
  }, [api, reload]);

  async function save(result: Promise<Review>) {
    setBusy(true);
    setError("");
    try {
      setView(await result);
    } catch (reason) {
      const failure = reason instanceof ApiFailure ? reason : null;
      const detail = failure?.detail;
      if (!failure || failure.status === 409) {
        setView(undefined);
        setError(
          detail ||
            (steps && failure?.code === 40948
              ? "步骤或来源已变化，请重新读取。仅限启用后的只读研究回答。"
              : failure?.message || "未能获取最新状态，请重新读取"),
        );
      } else setError(detail || (reason instanceof Error ? reason.message : "未能保存"));
    } finally {
      setBusy(false);
    }
  }

  if (!view)
    return error ? (
      <div className={s.body}>
        <span role="alert">{error}</span>
        <Button
          size="sm"
          onClick={() => {
            setError("");
            setReload(reload + 1);
          }}
        >
          重新读取
        </Button>
      </div>
    ) : (
      <small role="status">读取中…</small>
    );

  const change: Change = (suffix, body) => void save(api.change(view, suffix, body));
  const enabled = view.enabled;
  return (
    <fieldset className={`${s.body} ${s.strategy}`} disabled={busy} aria-busy={busy}>
      {"gate" in view && (
        <MemorySwitch
          label="全局记忆"
          enabled={view.gate.enabled}
          warning="关闭后将暂停所有项目的记忆，旧步骤依据及审批会失效。继续吗？"
          onToggle={() => void save(api.global(view.gate))}
        />
      )}
      <MemorySwitch
        label={steps ? "本项目经验步骤" : "本项目记忆"}
        enabled={enabled}
        disabled={steps && session?.memory?.enabled === false}
        warning={
          steps
            ? "关闭后会清空本项目的步骤、反馈和审批。继续吗？"
            : "关闭后将停用约定，并使本项目的旧步骤依据和审批失效。继续吗？"
        }
        onToggle={() => change("", { enabled: !enabled })}
      />
      {busy && <small role="status">保存中…</small>}
      {error && <span role="alert">{error}</span>}
      {"gate" in view ? (
        <AgreementList {...context} view={view} change={change} />
      ) : enabled && session ? (
        <ProcedureList {...context} session={session} view={view} change={change} />
      ) : (
        <small>需开启全局、项目和会话记忆。启用后只采纳新回答的明确反馈。</small>
      )}
    </fieldset>
  );
}

function AgreementList({
  files,
  session,
  messages,
  view,
  change,
}: ReviewContext & { view: Agreements; change: Change }) {
  const [kind, setKind] = useState("language");
  const custom = kind === "term" || kind === "unit";
  const active = view.enabled && view.global_enabled;
  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const name = data.get("name");
    const value = data.get("value");
    if (typeof value !== "string") return;
    change("/items", {
      key: custom && typeof name === "string" ? kind + ":" + name.trim() : kind,
      value: value.trim(),
      file_id: data.get("file") || undefined,
    });
  }
  return (
    <>
      {active && (
        <form className={s.fields} onSubmit={add} key={view.version}>
          <select
            aria-label="约定类型"
            value={kind}
            onChange={(event) => setKind(event.target.value)}
          >
            {options(Object.entries(preferences).map(([key, [label]]) => [key, label]))}
          </select>
          {custom ? (
            <>
              <input
                key={kind}
                name="name"
                aria-label="名称"
                required
                maxLength={24}
                placeholder={kind === "term" ? "术语，如 KV缓存" : "量纲，如 吞吐量"}
              />
              <input
                key={kind + "value"}
                name="value"
                aria-label="写法"
                required
                maxLength={24}
                placeholder={kind === "term" ? "如 KV Cache" : "如 tokens/s"}
              />
            </>
          ) : (
            <select key={kind} name="value" aria-label="取值">
              {preferences[kind].slice(1).map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          )}
          <select name="file" aria-label="关联来源">
            <option value="">不关联文献</option>
            {options(files.map((file) => [file.id, file.name]))}
          </select>
          <Button type="submit" size="sm">
            加入待审
          </Button>
        </form>
      )}
      {!view.items.length && <small>暂无项目约定</small>}
      {view.items.toReversed().map((item) => {
        const path = "/items/" + encodeURIComponent(item.id);
        const others = view.items.filter(
          (row) => row.id !== item.id && row.key.toLowerCase() === item.key.toLowerCase(),
        );
        const replacements = others.map((row) => row.value).join("、");
        const canConfirm =
          active && item.status !== "stale" && (item.status !== "confirmed" || replacements);
        const file = files.find((file) => file.id === item.file_id);
        const source =
          item.session_id === session?.id
            ? messages.find((row) => row.id === item.message_id)?.content
            : "";
        const [kind, name] = item.key.split(":");
        const label = [preferences[kind]?.[0], name].filter(Boolean).join(" · ");
        return (
          <section key={item.id} className={s.receipt}>
            <div className={s.runHead}>
              <strong>
                {label} · {item.value}
              </strong>
              <small>{status[item.status]}</small>
            </div>
            <small>
              {item.origin === "manual"
                ? "手动添加"
                : source ||
                  `提取自会话 ${item.session_id?.slice(0, 8)} · 消息 ${item.message_id?.slice(0, 8)}`}
              {item.file_id && ` · ${file?.name ?? "来源已删除"} v${item.file_revision}`}
            </small>
            {canConfirm && replacements && (
              <small>保留此项会删除「{replacements}」，之后不会自动恢复。</small>
            )}
            <div className={s.fields}>
              {canConfirm && (
                <Button size="sm" onClick={() => change(path + "/confirm", {})}>
                  {replacements ? "确认覆盖" : "确认"}
                </Button>
              )}
              <Button size="sm" variant="ghost" onClick={() => change(path)}>
                {item.confirmed || item.status === "stale" ? "遗忘" : "拒绝"}
              </Button>
            </div>
          </section>
        );
      })}
    </>
  );
}

function ProcedureList({
  session,
  messages,
  files,
  onLocate,
  view,
  change,
}: ReviewContext & { session: Session; view: Procedures; change: Change }) {
  const answers = feedbackAnswers(messages, files, session.id, view.eligible_message_ids);
  const replies = messages.filter(
    (row) => row.session_id === session.id && row.role === "assistant",
  );
  const choices = answers.toReversed().map((row) => {
    const preview = row.content.trim().replace(/\s+/g, " ");
    return [
      row.id,
      `第 ${replies.indexOf(row) + 1} 条回答 · ${preview.slice(0, 32)}${preview.length > 32 ? "…" : ""}`,
    ];
  });
  function feedback(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const messageId = data.get("answer");
    if (!answers.some((row) => row.id === messageId)) return;
    change("/feedback", {
      message_id: messageId,
      behavior: data.get("behavior"),
      signal: data.get("signal"),
    });
  }
  return (
    <>
      {answers.length ? (
        <form className={s.fields} onSubmit={feedback} key={view.version}>
          <select name="answer" required aria-label="本会话回答" defaultValue="">
            <option value="" disabled>
              选择有来源的回答
            </option>
            {options(choices)}
          </select>
          <select name="behavior" aria-label="研究步骤">
            {options(Object.entries(behaviors))}
          </select>
          <select name="signal" aria-label="反馈类型">
            {options(Object.entries(signals))}
          </select>
          <Button type="submit" size="sm">
            提交反馈
          </Button>
          <small>仅限启用后的只读研究。再次反馈会替换原反馈并重置相关审批。</small>
        </form>
      ) : (
        <small>
          本会话暂无可反馈的回答。只有启用经验步骤后、引用了真实来源的只读研究回答才能提交反馈。
        </small>
      )}
      {!view.items.length && <small>不同会话的反馈相互支持后，才会提出待审步骤。</small>}
      {view.items.map((item) => (
        <section key={item.behavior} className={s.receipt}>
          <div className={s.runHead}>
            <strong>{item.label}</strong>
            <small>{status[item.status]}</small>
          </div>
          {item.sources.map((source) => {
            const row = messages.find(
              (row) => row.id === source.message_id && row.session_id === source.session_id,
            );
            const ref = row?.refs.find(
              (ref) =>
                ref.locatable &&
                ref.file_id === source.file_id &&
                ref.parse_revision === source.file_revision &&
                ref.block_id === source.block_id &&
                ref.evidence_ids?.includes(source.evidence_id),
            );
            const chip = ref && refChips([ref], files, null)[0];
            const target = chip && !chip.disabled && chip.target;
            const file = files.find((file) => file.id === source.file_id);
            return (
              <div key={source.message_id}>
                <div>{file?.name ?? "文献不可用"}</div>
                <small>
                  {signals[source.signal]} · 证据 {source.evidence_id} ·{" "}
                  {source.session_id === session.id ? "本会话" : "其他会话"} ·{" "}
                  {source.tool === "read_file" ? "精读" : "检索"}
                </small>
                <details>
                  <summary>
                    <small>来源详情</small>
                  </summary>
                  <p>
                    文件版本 {source.file_revision} · 文件 {source.file_id}
                  </p>
                  <p>会话 {source.session_id}</p>
                  <p>消息 {source.message_id}</p>
                  <p>原文块 {source.block_id}</p>
                </details>
                {target && (
                  <Button size="sm" variant="ghost" onClick={() => onLocate(target)}>
                    查看原文
                  </Button>
                )}
              </div>
            );
          })}
          <div className={s.fields}>
            {Object.entries(procedureActions(item.status)).map(([action, label]) => (
              <Button
                key={action}
                size="sm"
                variant={action === "approve" ? "primary" : "ghost"}
                onClick={() => change("/review", { behavior: item.behavior, action })}
              >
                {label}
              </Button>
            ))}
          </div>
        </section>
      ))}
    </>
  );
}
