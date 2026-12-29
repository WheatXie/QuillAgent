import { useEffect, useState } from "react";
import { api, send, type Project, type Tree } from "@/api";
import { Button } from "@/components/arc/button/button";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import {
  active,
  fastOnly,
  jobStatus,
  libraryError,
  uploadBatch,
  waiting,
  type Batch,
  type ParseJob,
} from "./library";
import s from "./Library.module.css";

interface Props {
  project: Project;
  tree: Tree;
  batch?: Batch;
  onRefresh: () => void;
}

export function ParseQueue({ project, tree, batch, onRefresh }: Props) {
  const [priority, setPriority] = useState("0");
  const [receipt, setReceipt] = useState<string[] | null>(null);
  const [jobs, setJobs] = useState<ParseJob[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [version, setVersion] = useState(0);
  const path = `/api/projects/${project.id}/parse-jobs`;
  const preview = batch && !receipt;

  // 只在队列可见且仍有活动任务时续查。提交会中断旧查询，回执后再读。
  useEffect(() => {
    if (preview || busy) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer = window.setTimeout(() => void load(), 0);
    async function load() {
      try {
        const rows = await send<ParseJob[]>("GET", path, undefined, signal);
        if (signal.aborted) return;
        setJobs(rows);
        if (rows.some(active)) timer = window.setTimeout(() => void load(), 5000);
      } catch (error) {
        if (signal.aborted) return;
        setJobs(null);
        setError(libraryError(error));
      }
    }
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [path, preview, busy, version]);

  async function change(action: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (error) {
      setError(libraryError(error));
    } finally {
      onRefresh();
      setJobs(null);
      setVersion((n) => n + 1);
      setBusy(false);
    }
  }

  if (preview) {
    const folder = tree.dirs.find((dir) => dir.id === batch.dirId);
    const missing = !!batch.dirId && !folder;
    return (
      <div className={s.group}>
        <strong>
          {missing
            ? "上传目录已失效，请重新选择"
            : `上传 ${batch.files.length} 份文件至${folder ? "「" + folder.name + "」" : "项目根目录"}`}
        </strong>
        <div className={s.names}>
          {batch.files.map((file, index) => (
            <div key={index}>{file.name}</div>
          ))}
        </div>
        {error && (
          <div role="alert" className={s.error}>
            {error}
          </div>
        )}
        <div className={s.actions}>
          <SegmentedControl
            label="解析优先级"
            value={priority}
            onValueChange={(v) => !busy && setPriority(v)}
            options={[
              { value: "0", label: "普通" },
              { value: "100", label: "优先" },
            ]}
          />
          <Button
            size="sm"
            loading={busy}
            disabled={missing}
            onClick={() =>
              void change(async () => {
                setReceipt(await uploadBatch(project.id, batch, Number(priority)));
              })
            }
          >
            上传并排队
          </Button>
        </div>
      </div>
    );
  }

  const files = new Map(tree.files.map((file) => [file.id, file]));
  return (
    <div className={s.group}>
      {batch && receipt && (
        <div role="status">
          已接收 {batch.files.length - receipt.length} / {batch.files.length}{" "}
          份，同目录重复文件沿用原件。
          {receipt.map((problem, index) => (
            <div key={index} className={s.error}>
              {problem}
            </div>
          ))}
        </div>
      )}
      <div className={s.actions}>
        <span role="status">
          {jobs
            ? jobs.length
              ? `待处理或进行中 ${jobs.filter(active).length} 项`
              : "暂无任务，可上传 PDF 或 Markdown"
            : !error && "正在读取队列…"}
        </span>
        <Button
          size="sm"
          variant="secondary"
          disabled={busy || (!jobs && !error)}
          onClick={() => {
            setError("");
            setJobs(null);
            setVersion((n) => n + 1);
            onRefresh();
          }}
        >
          刷新队列
        </Button>
      </div>
      {error && (
        <div role="alert" className={s.error}>
          {error}
        </div>
      )}
      {jobs
        ?.toSorted((a, b) => Number(active(b)) - Number(active(a)))
        .map((job) => {
          const file = files.get(job.file_id);
          const url = `${path}/${job.id}`;
          const failure = job.status === "isolated" || job.status === "cancelled";
          const retry = file && (failure || fastOnly(job, file));
          const reason =
            job.reason ||
            (job.stage === "enrich" &&
              job.status === "succeeded" &&
              file?.status === "ready" &&
              file.error);
          return (
            <article key={job.id} className={s.entry}>
              <strong>{file?.name ?? `文件 ${job.file_id}`}</strong>
              <span>
                {job.stage === "enrich" ? "补公式与表格" : "解析"} · {jobStatus(job, file)} · 尝试{" "}
                {job.attempts} 次 · 优先级 {job.priority}
              </span>
              {reason && <span className={failure ? s.error : undefined}>{reason}</span>}
              {(active(job) || retry) && (
                <div className={s.actions}>
                  {waiting(job) && (
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={busy}
                      onClick={() =>
                        void change(() =>
                          send("PATCH", url, { priority: job.priority === 100 ? 0 : 100 }),
                        )
                      }
                    >
                      {job.priority === 100 ? "恢复普通" : "优先解析"}
                    </Button>
                  )}
                  {active(job) && (
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={busy}
                      onClick={() => void change(() => send("POST", url + "/cancel"))}
                    >
                      {waiting(job) ? "取消排队" : "取消解析"}
                    </Button>
                  )}
                  {retry && (
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={busy}
                      onClick={() => void change(() => api.reparseFile(job.file_id))}
                    >
                      重新解析
                    </Button>
                  )}
                </div>
              )}
            </article>
          );
        })}
    </div>
  );
}
