import { useState } from "react";
import { Check, ChevronLeft, Download, History, LoaderCircle, RotateCcw } from "lucide-react";
import { history, restore, oldContent, backup, saveBlob, type Working } from "./document";
import { Popup } from "./Tools";
import type { Content, HistoryItem, Snapshot } from "./protocol";
import s from "./Revision.module.css";

const sources = { user: "手动修改", agent: "助手修改", restore: "恢复版本", import: "原始副本" };
function difference(a: Content, b: Content) {
  const before = a.kind === "notes" ? a.items : a.blocks;
  const after = b.kind === "notes" ? b.items : b.blocks;
  const byId = new Map(before.map((item, i) => [item.id, { item, i }]));
  const kept = new Set(after.map((x) => x.id));
  const added = after.filter((x) => !byId.has(x.id)).length;
  const removed = before.filter((x) => !kept.has(x.id)).length;
  const changed = after.filter(
    (x) => byId.has(x.id) && JSON.stringify(byId.get(x.id)?.item) !== JSON.stringify(x),
  ).length;
  const previous = before.filter((x) => kept.has(x.id));
  const reordered = after.filter((x) => byId.has(x.id)).some((x, i) => previous[i]?.id !== x.id);
  const layout =
    a.kind === "draft" &&
    b.kind === "draft" &&
    JSON.stringify(a.layout) !== JSON.stringify(b.layout);
  return [
    "新增 " + added,
    "移除 " + removed,
    "修改 " + changed,
    reordered && "调整顺序",
    layout && "调整版式",
  ]
    .filter(Boolean)
    .join(" · ");
}
const describe = (content: Content) =>
  content.kind === "draft"
    ? content.blocks.map((x) => x.text || "［图］")
    : content.items.map((x) => "第 " + x.page + " 页 · " + (x.text || "图形"));

export function Revision<T extends Content>({
  working,
  title,
  reset,
}: {
  working: Working<T>;
  title: string;
  reset: () => void;
}) {
  const { doc, path, state } = working;
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [selected, setSelected] = useState<{ version: number; content: Content } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const snapshot = state.doc;
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取失败");
    } finally {
      setBusy(false);
    }
  }
  function show(next: boolean) {
    if (busy && !next) return;
    setOpen(next);
    if (!next) return;
    setItems([]);
    setSelected(null);
    void run(async () => {
      const current = await doc.flush();
      if (!current) throw Error("先处理未保存的改动");
      const versions = await history(path);
      if (current.version !== versions[0]?.version) throw Error("其他窗口已修改。请先重新载入。");
      setItems(versions);
    });
  }
  function goBack(version: number) {
    void run(async () => {
      const saved = await doc.flush();
      if (!saved || items[0].version !== saved.version)
        throw Error("版本已变化，请重新打开历史记录");
      const restored = await restore(path, saved.version, version);
      if (restored.content.kind !== saved.content.kind) throw Error("版本类型错误");
      doc.replace(restored as Snapshot<T>);
      setOpen(false);
      reset();
    });
  }
  const spinning = state.phase === "saving" || state.phase === "loading";
  const status =
    state.phase === "ready"
      ? snapshot?.busy
        ? "占用中"
        : "已保存"
      : state.phase === "dirty"
        ? "待保存"
        : spinning
          ? "同步中"
          : "未保存";
  return (
    <div className={s.status}>
      <Popup
        label={status + " · 版本记录"}
        align="end"
        open={open}
        onOpenChange={show}
        disabled={!snapshot || state.phase === "loading"}
        trigger={
          <>
            {spinning ? <LoaderCircle className={s.spin} /> : <History />}
            <span className={s.caption}>{status}</span>
          </>
        }
      >
        <div className={s.history}>
          <div className={s.title}>
            {selected ? (
              <>
                <button
                  type="button"
                  aria-label="返回版本列表"
                  onClick={() => setSelected(null)}
                  disabled={busy}
                >
                  <ChevronLeft size={15} />
                </button>
                恢复到第 {selected.version} 版
              </>
            ) : (
              "版本记录"
            )}
          </div>
          {error && <div role="alert">{error}</div>}
          {busy ? (
            <p>读取中…</p>
          ) : selected && snapshot ? (
            <div>
              <p>{difference(snapshot.content, selected.content)}</p>
              <div className={s.preview}>
                {describe(selected.content).map((text, index) => (
                  <p key={index}>{text}</p>
                ))}
              </div>
              <p>恢复会生成一版新稿，仍可找回当前内容。</p>
              <button type="button" className={s.primary} onClick={() => goBack(selected.version)}>
                <RotateCcw size={14} />
                确认恢复
              </button>
            </div>
          ) : (
            items.map((item, i) => (
              <button
                type="button"
                key={item.version}
                disabled={!i}
                className={s.item}
                onClick={() =>
                  void run(async () =>
                    setSelected({
                      version: item.version,
                      content: await oldContent(path, item.version),
                    }),
                  )
                }
              >
                <span>
                  第 {item.version} 版 · {sources[item.changed_by]}
                  <small>{new Date(item.updated_at).toLocaleString("zh-CN")}</small>
                </span>
                {i === 0 ? <Check size={15} /> : <span>预览</span>}
              </button>
            ))
          )}
          {!selected && snapshot && (
            <button type="button" className={s.backup} onClick={() => backup(snapshot, title)}>
              <Download size={14} />
              保留 JSON 副本
            </button>
          )}
        </div>
      </Popup>
    </div>
  );
}

function ArchiveLinks({ path, title }: { path: string; title: string }) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  async function download(markdown: boolean) {
    if (busy) return;
    setBusy(true);
    setFailure("");
    try {
      const res = await fetch(path + (markdown ? "/archive.md" : "/archive"), {
        cache: "no-store",
      });
      if (!res.ok) {
        setFailure(res.status === 404 ? "没有可下载的已存副本。" : "暂时无法下载，请重试。");
        return;
      }
      const kind = path.endsWith("/draft") ? "文稿" : "批注";
      saveBlob(
        await res.blob(),
        title.replace(/\.pdf$/i, "") + "-旧版" + kind + (markdown ? ".md" : ".json"),
      );
    } catch {
      setFailure("下载失败，请检查连接。");
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button disabled={busy} onClick={() => void download(false)}>
        下载已存旧版 JSON
      </button>
      {path.endsWith("/draft") && (
        <button
          disabled={busy}
          title="只含已保存的文字，图片保留占位"
          onClick={() => void download(true)}
        >
          取回旧稿文字
        </button>
      )}
      {failure && <span>{failure}</span>}
    </>
  );
}

export function SaveNotice<T extends Content>({
  working,
  title,
  reset,
}: {
  working: Working<T>;
  title: string;
  reset: () => void;
}) {
  const { doc, state } = working;
  const [confirm, setConfirm] = useState(false);
  if (!state.error && !state.doc?.busy) return null;
  async function reload() {
    if (doc.changed() && !confirm) {
      setConfirm(true);
      return;
    }
    await doc.open(true);
    setConfirm(false);
    reset();
  }
  return (
    <div role="alert" className={s.notice}>
      <span>
        {confirm
          ? "放弃未保存的改动，载入服务器版本？"
          : state.error || "另一窗口的助手正在操作，当前为只读。"}
      </span>
      {state.sourceUnavailable && (
        <ArchiveLinks key={working.path} path={working.path} title={title} />
      )}
      {state.doc && doc.changed() && (
        <button onClick={() => state.doc && backup(state.doc, title)}>下载本地稿</button>
      )}
      {state.phase === "error" && doc.changed() && (
        <button onClick={() => void doc.flush(true)}>重试</button>
      )}
      {confirm && <button onClick={() => setConfirm(false)}>取消</button>}
      <button onClick={() => void reload()}>{confirm ? "放弃并载入" : "重新载入"}</button>
    </div>
  );
}
