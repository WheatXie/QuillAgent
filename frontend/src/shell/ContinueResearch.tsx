import { ResumeChat } from "@/components/arc/ai-chat/continuation";
import { useContext, useEffect, useState } from "react";
import { CornerDownRight, Play, Trash2 } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import { api, type FileNode, type PausedResearch } from "@/api";
import { pausedStatus } from "./pausedStatus";
import styles from "./ContinueResearch.module.css";

interface Props {
  sessionId: string;
  files: FileNode[];
}

/** 只在空闲且显示研究模式时挂载。切会话通过 key 销毁，防止把上篇任务带过来。 */
export function ContinueResearch({ sessionId, files }: Props) {
  const resume = useContext(ResumeChat);
  const [items, setItems] = useState<PausedResearch[]>([]);
  const [current, setCurrent] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [failed, setFailed] = useState(false);
  const [request, setRequest] = useState(0);
  const reduced = useReducedMotion();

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

  const task = items.find((i) => i.id === current) ?? items[0];
  if (failed)
    return (
      <button className={styles.retry} onClick={() => setRequest((n) => n + 1)}>
        读取研究进度失败，点此重试
      </button>
    );
  if (!task || !resume) return null;
  const file = task.file_id
    ? (files.find((file) => file.id === task.file_id)?.name ?? "单篇")
    : "全项目";
  async function discard() {
    try {
      await api.discardPause(sessionId, task.id);
      setItems((old) => old.filter((item) => item.id !== task.id));
      setCurrent("");
      setConfirm(false);
    } catch {
      setFailed(true);
    }
  }
  return (
    <motion.section
      className={styles.resume}
      aria-label="暂停的研究"
      initial={reduced ? false : { opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
    >
      <header>
        <CornerDownRight size={14} aria-hidden />
        <span title={file}>
          {task.team ? "协作核对已暂停" : "研究已暂停"} · {file}
        </span>
        {items.length > 1 && (
          <select
            aria-label="选择暂停的研究"
            value={task.id}
            onChange={(e) => {
              setCurrent(e.target.value);
              setConfirm(false);
            }}
          >
            {items.map((item, n) => (
              <option key={item.id} value={item.id}>
                {n + 1}/{items.length} · {item.question.slice(0, 22)}
              </option>
            ))}
          </select>
        )}
        {!confirm && !task.action_unconfirmed && (
          <button
            type="button"
            title="丢弃进度"
            aria-label="丢弃进度"
            onClick={() => setConfirm(true)}
          >
            <Trash2 size={14} />
          </button>
        )}
      </header>
      <p title={task.question}>{task.question}</p>
      {task.resumable && task.limited && (
        <p role="status">最近一步内容太长，继续时会从上次保存处重查。</p>
      )}
      {confirm ? (
        <footer>
          <span>
            {task.action_unconfirmed ? "丢弃进度？已执行的操作会保留。" : "只丢弃这次进度？"}
          </span>
          <button onClick={() => setConfirm(false)}>取消</button>
          <button className={styles.discard} onClick={() => void discard()}>
            丢弃
          </button>
        </footer>
      ) : (
        <footer>
          <span>{pausedStatus(task)}</span>
          {task.action_unconfirmed && (
            <button className={styles.discard} onClick={() => setConfirm(true)}>
              丢弃进度
            </button>
          )}
          {task.resumable && (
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
    </motion.section>
  );
}
