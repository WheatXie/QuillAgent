import { useEffect, useRef, useState } from "react";
import type { Project, Tree } from "@/api";
import { Button } from "@/components/arc/button/button";
import { Dialog, DialogContent } from "@/components/arc/dialog/dialog";
import { Input } from "@/components/arc/input/input";
import {
  importPaper,
  keywords,
  libraryError,
  searchPapers,
  type Batch,
  type Candidate,
} from "./library";
import { ParseQueue } from "./ParseQueue";
import s from "./Library.module.css";

export type LibraryRequest = {
  trigger: Element | null;
} & ({ view: "papers" } | { view: "queue"; batch?: Batch });

export function LibraryDialog({
  request,
  project,
  tree,
  onRefresh,
  onClose,
}: {
  request: LibraryRequest;
  project: Project;
  tree: Tree;
  onRefresh: () => void;
  onClose: () => void;
}) {
  const papers = request.view === "papers";
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        className={s.dialog}
        title={papers ? "检索 arXiv" : "解析队列"}
        description={
          papers
            ? `仅本次向 arXiv 发送下方关键词，不附带项目文件或对话。导入时仅保存 Markdown 书目到「${project.name}」根目录，不下载全文。`
            : project.name
        }
        onOpenAutoFocus={(event) => {
          const field =
            event.currentTarget instanceof HTMLElement &&
            event.currentTarget.querySelector("input");
          if (field) {
            event.preventDefault();
            field.focus();
          }
        }}
        onCloseAutoFocus={(event) => {
          if (request.trigger instanceof HTMLElement && request.trigger.isConnected) {
            event.preventDefault();
            request.trigger.focus();
          }
        }}
      >
        {papers ? (
          <PaperSearch projectId={project.id} onRefresh={onRefresh} />
        ) : (
          <ParseQueue project={project} tree={tree} batch={request.batch} onRefresh={onRefresh} />
        )}
      </DialogContent>
    </Dialog>
  );
}

function PaperSearch({ projectId, onRefresh }: { projectId: string; onRefresh: () => void }) {
  const [text, setText] = useState("");
  const [items, setItems] = useState<(Candidate & { saved?: string })[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const query = keywords(text);

  async function search() {
    if (busy || !query) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy("search");
    setItems(null);
    setError("");
    try {
      setItems(await searchPapers(projectId, query, controller.signal));
    } catch (error) {
      if (!controller.signal.aborted) setError(libraryError(error));
    } finally {
      setBusy(null);
    }
  }

  async function save(id: string) {
    if (busy) return;
    setBusy(id);
    setError("");
    try {
      const file = await importPaper(projectId, id);
      setItems(
        (rows) =>
          rows?.map((item) => (item.candidate_id === id ? { ...item, saved: file.name } : item)) ??
          null,
      );
    } catch (error) {
      // 句柄可能已被消费，不能静默重放。
      setItems(null);
      setError(libraryError(error) + "。请核对文件列表，必要时重新检索。");
    } finally {
      onRefresh();
      setBusy(null);
    }
  }

  return (
    <div className={s.group}>
      <Input
        label="公开关键词"
        value={text}
        autoComplete="off"
        spellCheck={false}
        placeholder="输入 1 至 160 个字符"
        readOnly={!!busy}
        error={text.trim() && !query ? "请输入 1 至 160 个字符，以文字、数字和空格为主" : undefined}
        onChange={(event) => {
          setText(event.target.value);
          setItems(null);
          setError("");
        }}
      />
      <div className={s.actions}>
        <span>{query ? `将发送「${query}」` : "仅限主题词，请勿填写链接或私密信息"}</span>
        <Button
          size="sm"
          disabled={!query || !!busy}
          loading={busy === "search"}
          onClick={() => void search()}
        >
          同意本次检索
        </Button>
      </div>
      {error && (
        <div className={s.error} role="alert">
          {error}
        </div>
      )}
      {items && (
        <div role="status">
          {items.length
            ? `${items.length} 条候选 · 最多保留十分钟，服务重启后请重新检索`
            : "未找到候选，请调整关键词"}
        </div>
      )}
      {items?.map((item) => (
        <article key={item.candidate_id} className={s.entry}>
          <strong>{item.title}</strong>
          <span>{item.authors.join("、")}</span>
          <span>
            {item.source_url}
            {item.doi && ` · DOI ${item.doi}`}
          </span>
          <span>获取于 {new Date(item.fetched_at).toLocaleString()}</span>
          <span>
            {item.license_status === "reported" && item.license_url
              ? `上游声明的许可（未核验） · ${item.license_url}`
              : "许可未知"}
          </span>
          <div className={s.actions}>
            {item.saved ? (
              <span role="status">已导入书目 · {item.saved}</span>
            ) : (
              <Button
                size="sm"
                variant="secondary"
                disabled={!!busy}
                loading={busy === item.candidate_id}
                onClick={() => void save(item.candidate_id)}
              >
                仅导入这条书目
              </Button>
            )}
          </div>
        </article>
      ))}
    </div>
  );
}
