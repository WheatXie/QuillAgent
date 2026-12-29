import { ResumeChat, type ResumeTurn } from "@/components/arc/ai-chat/continuation";
import { useContext, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { CornerDownRight, Play, Trash2 } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import { api, type FileNode, type PausedResearch } from "@/api";
import { groupPauses, pauseKind, pausedStatus } from "./pausedStatus";
import styles from "./ContinueResearch.module.css";

interface Props {
  sessionId: string;
  files: FileNode[];
}

/** 只在空闲且显示研究模式时挂载。切会话通过 key 销毁，防止把上篇任务带过来。 */
export function ContinueResearch({ sessionId, files }: Props) {
  const context = useContext(ResumeChat);
  const [items, setItems] = useState<PausedResearch[]>([]);
  const [failed, setFailed] = useState(false);
  const [request, setRequest] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    // 停止时浏览器的 abort 可能领先服务端释放会话锁。
    const handle = window.setTimeout(() => {
      api
        .paused(sessionId, ctrl.signal)
        .then((list) => {
          if (!ctrl.signal.aborted) {
            setItems(list);
            setFailed(false);
          }
        })
        .catch(() => {
          if (!ctrl.signal.aborted) setFailed(true);
        });
    }, 250);
    return () => {
      ctrl.abort();
      window.clearTimeout(handle);
    };
  }, [sessionId, request]);

  if (failed)
    return (
      <button className={styles.retry} onClick={() => setRequest((n) => n + 1)}>
        读取研究进度失败，点此重试
      </button>
    );
  if (!context || !items.length) return null;
  const { active, history } = groupPauses(items);
  async function discard(id: string) {
    await api.discardPause(sessionId, id);
    setItems((old) => old.filter((item) => item.id !== id));
  }
  return (
    <>
      {active.length > 0 && (
        <PauseCard items={active} files={files} resume={context.resume} discard={discard} />
      )}
      {history.length > 0 &&
        context.historySlot &&
        createPortal(
          <details className={styles.history}>
            <summary>已失效的研究进度 · {history.length}</summary>
            <PauseCard items={history} files={files} discard={discard} />
          </details>,
          context.historySlot,
        )}
    </>
  );
}

function PauseCard({
  items,
  files,
  resume,
  discard,
}: {
  items: PausedResearch[];
  files: FileNode[];
  resume?: ResumeTurn;
  discard: (id: string) => Promise<void>;
}) {
  const [current, setCurrent] = useState("");
  const [confirm, setConfirm] = useState<"ask" | "pending" | "failed" | null>(null);
  const reduced = useReducedMotion();
  const task = items.find((i) => i.id === current) ?? items[0];
  const discarding = confirm === "pending";
  const canResume = pauseKind(task) === "resume";
  const title = task.action_unconfirmed
    ? "操作结果待核对"
    : !task.resumable
      ? "进度已失效"
      : task.team
        ? "协作核对已暂停"
        : "研究已暂停";
  const file = task.file_id
    ? (files.find((file) => file.id === task.file_id)?.name ?? "单篇")
    : "全项目";
  async function confirmDiscard() {
    setConfirm("pending");
    try {
      await discard(task.id);
      setConfirm(null);
    } catch {
      setConfirm("failed");
    }
  }
  return (
    <motion.section
      className={styles.resume}
      aria-label={title}
      initial={reduced ? false : { opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
    >
      <header>
        <CornerDownRight size={14} aria-hidden />
        <span title={file}>
          {title} · {file}
        </span>
        {items.length > 1 && (
          <select
            aria-label={resume ? "选择暂停的研究" : "选择失效进度"}
            disabled={discarding}
            value={task.id}
            onChange={(e) => {
              setCurrent(e.target.value);
              setConfirm(null);
            }}
          >
            {items.map((item, n) => (
              <option key={item.id} value={item.id}>
                {n + 1}/{items.length} · {item.action_unconfirmed && "待核对 · "}
                {item.question.slice(0, 22)}
              </option>
            ))}
          </select>
        )}
        {!confirm && !task.action_unconfirmed && (
          <button
            type="button"
            title="丢弃进度"
            aria-label="丢弃进度"
            onClick={() => setConfirm("ask")}
          >
            <Trash2 size={14} />
          </button>
        )}
      </header>
      <p title={task.question}>{task.question}</p>
      {canResume && task.limited && (
        <p role="status">最近一步内容太长，继续时会从上次保存处重查。</p>
      )}
      {confirm ? (
        <footer>
          <span>
            {task.action_unconfirmed ? "丢弃进度？已执行的操作会保留。" : "只丢弃这次进度？"}
          </span>
          <button disabled={discarding} onClick={() => setConfirm(null)}>
            取消
          </button>
          <button
            disabled={discarding}
            className={styles.discard}
            onClick={() => void confirmDiscard()}
          >
            丢弃
          </button>
        </footer>
      ) : (
        <footer>
          <span>{pausedStatus(task)}</span>
          {task.action_unconfirmed && (
            <button className={styles.discard} onClick={() => setConfirm("ask")}>
              丢弃进度
            </button>
          )}
          {canResume && resume && (
            <button
              className={styles.primary}
              onClick={() =>
                resume(
                  task.question,
                  {
                    mode: "agent",
                    scope: task.file_id ? "file" : "project",
                    fileId: task.file_id,
                    savedEffort: task.effort,
                  },
                  task.id,
                )
              }
            >
              <Play fill="currentColor" size={11} />
              继续研究
            </button>
          )}
        </footer>
      )}
      {confirm === "failed" && <small role="alert">丢弃失败，请重试。</small>}
    </motion.section>
  );
}
