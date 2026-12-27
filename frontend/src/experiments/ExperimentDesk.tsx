import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronRight,
  CircleCheck,
  FlaskConical,
  History as HistoryIcon,
  FilePenLine,
  RefreshCw,
} from "lucide-react";
import { ApiFailure, send, type BlocksPayload, type FileNode } from "@/api";
import { Button } from "@/components/arc/button/button";
import { Dialog, DialogContent, DialogTrigger } from "@/components/arc/dialog/dialog";
import type { OutlineEntry } from "@/shell/outline";
import { PlanEditor } from "./PlanEditor";
import { Report } from "./Report";
import { StateLabel } from "./StateLabel";
import {
  passageJump,
  passages,
  type Citation,
  type Experiment,
  type Overview,
  type Plan,
} from "./model";
import styles from "./ExperimentDesk.module.css";

interface Props {
  file: FileNode;
  blocks: BlocksPayload | null;
  onJump: (entry: OutlineEntry) => void;
}

type View =
  | { mode: "plan"; base: Experiment | null }
  | { mode: "history" }
  | { mode: "report"; record: Experiment };

function explain(error: unknown) {
  if (error instanceof ApiFailure && error.status === 422)
    return "请检查实验参数、数据大小和输出字段格式。";
  if (error instanceof ApiFailure) return error.detail || error.message;
  return "无法连接实验服务，请稍后重试。";
}

function History({ overview, onPick }: { overview: Overview; onPick: (id: string) => void }) {
  if (!overview.items.length)
    return (
      <p className={styles.empty}>还没有实验记录。可在「新建方案」中选择原文，核对一项指标。</p>
    );
  return (
    <ul className={styles.history}>
      {overview.items.map((item) => (
        <li key={item.id}>
          <button type="button" onClick={() => onPick(item.id)}>
            <StateLabel state={item.state} />
            <span className={styles.entry}>
              <span>{item.claim}</span>
              <small>
                原文第 {item.revision} 版 · {new Date(item.updated_at).toLocaleString()}
                {item.stale && <span className={styles.notice}> · 原文已变化</span>}
              </small>
            </span>
            <ChevronRight size={15} aria-hidden />
          </button>
        </li>
      ))}
    </ul>
  );
}

export function ExperimentDesk({ file, blocks, onJump }: Props) {
  const [open, setOpen] = useState(false);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [view, setView] = useState<View>({ mode: "plan", base: null });
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const inflight = useRef<AbortController | null>(null);
  const endpoint = "/api/files/" + encodeURIComponent(file.id) + "/experiments";
  const doc =
    file.status === "ready" &&
    blocks?.file_id === file.id &&
    (!file.parse_revision || file.parse_revision === blocks.parse_revision)
      ? blocks
      : null;
  const record = view.mode === "report" ? view.record : null;
  const item = useMemo(
    () =>
      record && doc && !record.stale && record.revision === doc.parse_revision
        ? passages(doc).find((passage) => passage.block.id === record.snapshot.source.block_id)
        : undefined,
    [doc, record],
  );
  const running = record?.state === "running" ? record.id : null;
  const full = !!overview && overview.items.length >= overview.limit;

  useEffect(() => () => inflight.current?.abort(), []);

  function request<T>(
    label: string,
    method: string,
    path: string,
    body: unknown,
    done: (value: T) => void,
  ) {
    inflight.current?.abort();
    const controller = new AbortController();
    inflight.current = controller;
    setError("");
    setPending(label);
    void send<T>(method, endpoint + path, body, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) done(value);
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setError(explain(reason));
      })
      .finally(() => {
        if (inflight.current === controller) {
          inflight.current = null;
          setPending("");
        }
      });
  }

  const show = useCallback((next: Experiment) => {
    setView({ mode: "report", record: next });
    setOverview((previous) => {
      if (!previous) return null;
      const { id, state, claim, revision, stale, created_at, updated_at } = next;
      const entry = { id, state, claim, revision, stale, created_at, updated_at };
      return { ...previous, items: [entry, ...previous.items.filter((row) => row.id !== id)] };
    });
  }, []);
  const refresh = () => request<Overview>("refresh", "GET", "", undefined, setOverview);
  const select = (id: string) => request<Experiment>("detail", "GET", "/" + id, undefined, show);
  const changeOpen = (next: boolean) => {
    setOpen(next);
    if (!next) {
      inflight.current?.abort();
      inflight.current = null;
      setPending("");
      return;
    }
    refresh();
    if (record && !running) setView({ mode: "history" });
  };

  useEffect(() => {
    if (!open || !running || pending) return;
    const controller = new AbortController();
    const path = endpoint + "/" + running;
    let timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      try {
        const { state } = await send<Pick<Experiment, "state">>(
          "GET",
          path + "/progress",
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted || inflight.current) return;
        setError("");
        if (state !== "running") {
          const response = await send<Experiment>("GET", path, undefined, controller.signal);
          if (!controller.signal.aborted && !inflight.current) show(response);
          return;
        }
      } catch (reason) {
        if (!controller.signal.aborted) setError(explain(reason));
        if (reason instanceof ApiFailure && reason.status === 404) return;
      }
      if (!controller.signal.aborted)
        timer = setTimeout(() => {
          void check();
        }, 1000);
    };
    timer = setTimeout(() => {
      void check();
    }, 1000);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [open, running, pending, endpoint, show]);

  const save = (source: Citation, plan: Plan, suggest: boolean) => {
    if (view.mode !== "plan") return;
    if (suggest) request("suggest", "POST", "/suggest", { source, claim: plan.claim }, show);
    else request("save", "POST", "", { source, plan, base_id: view.base?.id ?? null }, show);
  };
  const history = () => {
    setView({ mode: "history" });
    refresh();
  };
  const act = (name: "approve" | "repeat" | "cancel" | "delete") => {
    if (!record) return;
    const path = "/" + record.id;
    if (name === "delete") request(name, "DELETE", path, undefined, history);
    else
      request(
        name,
        "POST",
        path + "/" + name,
        name === "approve" ? { approved: true, fingerprint: record.fingerprint } : undefined,
        show,
      );
  };
  const fresh =
    record && (!doc || record.revision !== doc.parse_revision)
      ? { ...record, stale: true }
      : record;
  const screen = [view.mode, record?.id, record?.state, record?.fingerprint, fresh?.stale].join(
    "/",
  );
  const content = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (open && document.activeElement === document.body)
      content.current
        ?.querySelector<HTMLElement>("." + styles.scroll)
        ?.focus({ preventScroll: true });
  }, [open, screen]);
  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogTrigger asChild>
        <Button size="sm" variant="secondary">
          <FlaskConical size={15} />
          复现实验
        </Button>
      </DialogTrigger>
      <DialogContent className={styles.dialog} title="复现实验" description={file.name}>
        <nav aria-label="实验视图" className={styles.nav}>
          <Button
            variant="ghost"
            aria-pressed={view.mode === "plan"}
            size="sm"
            disabled={!!pending}
            onClick={() => {
              setView({ mode: "plan", base: null });
              setError("");
            }}
          >
            <FilePenLine size={15} aria-hidden />
            新建方案
          </Button>
          <Button
            variant="ghost"
            aria-pressed={view.mode === "history"}
            size="sm"
            disabled={!!pending}
            onClick={history}
          >
            <HistoryIcon size={15} aria-hidden />
            {overview ? "实验记录 " + overview.items.length + "/" + overview.limit : "实验记录"}
          </Button>
          {overview?.ready ? (
            <span className={styles.ready}>
              <CircleCheck size={14} aria-hidden />
              离线环境就绪
            </span>
          ) : overview ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={!!pending}
              onClick={refresh}
              title="重新检查本机容器"
              aria-label="重新检查本机容器"
            >
              <RefreshCw size={14} aria-hidden />
              <span className={styles.environmentLabel}>检查环境</span>
            </Button>
          ) : null}
        </nav>
        {error && (
          <div role="alert" className={styles.line}>
            <span className={styles.notice}>{error}</span>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => (record ? select(record.id) : refresh())}
            >
              刷新
            </Button>
          </div>
        )}
        {full && view.mode !== "history" && (
          <p className={styles.notice}>
            当前文献已达到记录上限。可先下载报告，再删除不需要的记录。
          </p>
        )}
        {overview && !overview.ready && (view.mode === "plan" || record?.state === "review") && (
          <p className={styles.hint}>
            离线容器暂不可用，仍可保存和下载。请检查 Docker 与本机镜像 {overview.image}。
          </p>
        )}
        <div ref={content} className={styles.body} key={screen} tabIndex={-1} aria-busy={!!pending}>
          {view.mode === "history" && (
            <div className={styles.scroll} role="region" aria-label="实验记录列表" tabIndex={0}>
              {overview ? (
                <History overview={overview} onPick={select} />
              ) : (
                pending && (
                  <p role="status" className={styles.empty}>
                    正在读取实验记录…
                  </p>
                )
              )}
            </div>
          )}
          {view.mode === "plan" &&
            (doc ? (
              <PlanEditor
                key={doc.parse_revision + (view.base?.id ?? "")}
                doc={doc}
                base={view.base}
                pending={pending}
                full={full}
                onSave={save}
              />
            ) : (
              <p className={styles.empty}>原文解析完成后可新建实验。历史记录仍可查看和下载。</p>
            ))}
          {fresh && (
            <Report
              record={fresh}
              ready={!!overview?.ready}
              full={full}
              pending={pending}
              onAction={act}
              onEdit={doc ? () => setView({ mode: "plan", base: fresh }) : undefined}
              onJump={
                item
                  ? () => {
                      changeOpen(false);
                      onJump(passageJump(item));
                    }
                  : undefined
              }
            />
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
