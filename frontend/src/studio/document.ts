import { useEffect, useMemo, useSyncExternalStore } from "react";
import { send } from "@/api";
import type { Content, HistoryItem, Matches, SearchMode, Snapshot, Kind } from "./protocol";
import { Replica } from "./replica";

export function base(file: string, kind: Kind) {
  return "/api/files/" + encodeURIComponent(file) + "/studio/" + kind;
}
export const history = (url: string) => send<HistoryItem[]>("GET", url + "/history");
export function oldContent(url: string, version: number) {
  return send<Content>("GET", url + "/history/" + version);
}
export const restore = (url: string, version: number, selected: number) =>
  send<Snapshot>("POST", url + "/restore/" + selected, { version });
export function find(
  file: string,
  version: number,
  query: string,
  mode: SearchMode,
  signal: AbortSignal,
) {
  return send<Matches>("POST", base(file, "draft") + "/search", { version, query, mode }, signal);
}
function create<T extends Content>(path: string) {
  return new Replica<T>({
    read: () => send<Snapshot<T>>("POST", path + "/open"),
    write: (version, content) => send<Snapshot<T>>("PUT", path, { version, content }),
  });
}

/** 切文献时让最后一笔继续落库。仅为仍有本地改动的窗口保留副本，不持久保存论文到浏览器。 */
const pending = new Map<string, Replica<Content>>();
let watching = false;
function guard(event: BeforeUnloadEvent) {
  if (!pending.size) return;
  event.preventDefault();
  event.returnValue = true;
}
function watch(path: string, store: Replica<Content>) {
  if (store.changed()) pending.set(path, store);
  else if (pending.get(path) === store) pending.delete(path);
  if (pending.size && !watching) {
    window.addEventListener("beforeunload", guard);
    watching = true;
  } else if (!pending.size && watching) {
    window.removeEventListener("beforeunload", guard);
    watching = false;
  }
}
export function useDocument<T extends Content>(file: string, kind: T["kind"], active: boolean) {
  const path = base(file, kind);
  const doc = useMemo(() => pending.get(path) ?? create<Content>(path), [path]);
  const state = useSyncExternalStore(doc.subscribe, doc.get);
  useEffect(() => {
    const track = () => watch(path, doc);
    track();
    const remove = doc.subscribe(track);
    if (active) void doc.open();
    return () => {
      remove();
      if (doc.changed()) void doc.flush().finally(track);
    };
  }, [active, doc, path]);
  return {
    doc: doc as unknown as Replica<T>,
    state: { ...state, doc: state.doc as Snapshot<T> | null },
    path,
  };
}
export function saveBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
export function backup(snapshot: Snapshot, title: string) {
  saveBlob(
    new Blob([JSON.stringify(snapshot, null, 2)], { type: "application/json" }),
    title.replace(/\.pdf$/i, "") + "." + snapshot.content.kind + ".json",
  );
}

export type Working<T extends Content> = ReturnType<typeof useDocument<T>>;
