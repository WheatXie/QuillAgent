import { createContext, useEffect, useState } from "react";
import { api, ApiFailure, type ResearchRun } from "@/api";

interface Archive {
  sessionId: string | undefined;
  rows: ResearchRun[];
  removed: ReadonlySet<string>;
  failed: boolean;
  retry: () => void;
  remove: (id: string, sid?: string) => void;
}

export const RunArchive = createContext<Archive | null>(null);

function removedKey(sessionId: string | undefined, runId: string): string {
  return `${sessionId ?? ""}:${runId}`;
}

// 只取当前会话的运行摘要。正在接收 SSE 时由回答自己持有节点，断线后的终态以服务器为准。
export function useRunArchive(sessionId: string | undefined, busy: boolean): Archive {
  const [list, setList] = useState<{ sessionId: string; rows: ResearchRun[]; failed: boolean }>();
  const [removedKeys, setRemovedKeys] = useState(() => new Set<string>());
  const [request, setRequest] = useState(0);
  useEffect(() => {
    if (!sessionId || busy) return;
    const sid = sessionId;
    const controller = new AbortController();
    const { signal } = controller;
    let timer = 0;
    async function load() {
      try {
        const rows = await api.listRuns(sid, signal);
        if (signal.aborted) return;
        setList({
          sessionId: sid,
          rows: rows.filter((row) => row.session_id === sid),
          failed: false,
        });
        if (rows.some((run) => run.session_id === sid && run.status === "running")) {
          timer = window.setTimeout(() => void load(), 2000);
        }
      } catch (error) {
        if (signal.aborted) return;
        const unavailable = error instanceof ApiFailure && error.status === 404;
        setList((prev) => ({
          sessionId: sid,
          rows: prev?.sessionId === sid ? prev.rows : [],
          failed: !unavailable,
        }));
      }
    }
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [sessionId, busy, request]);
  const selected = list?.sessionId === sessionId ? list : undefined;
  const sessionRemoved = new Set<string>();
  const prefix = `${sessionId ?? ""}:`;
  for (const key of removedKeys) {
    if (key.startsWith(prefix)) sessionRemoved.add(key.slice(prefix.length));
  }
  return {
    sessionId,
    rows: selected?.rows.filter((run) => !sessionRemoved.has(run.run_id)) ?? [],
    failed: selected?.failed ?? false,
    retry: () => setRequest((n) => n + 1),
    removed: sessionRemoved,
    remove: (id, sid) =>
      setRemovedKeys((prev) => new Set(prev).add(removedKey(sid ?? sessionId, id))),
  };
}
