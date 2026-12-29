/**
 * 历史纠偏按需取回与会话隔离缓存：
 * - 复用现有 GET /api/sessions/{sid}/runs/{rid}/steer
 * - 刷新后仅受控预取最近少量（默认 6 条）agent 运行，避免全历史 N+1
 * - 更早运行支持显式按需加载（ensure）
 * - 切会话或卸载时立即中止所有在途请求，绝不跨会话串数据，绝不写入本地持久化
 */
import { createContext, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type ResearchRun } from "@/api";
import { selectSteeringPrefetchRuns, toReadOnlySteeringEntries } from "./activityStream";
import type { SteeringEntry } from "./runControl";

export interface ArchivedSteeringRecord {
  status: "idle" | "loading" | "ready" | "error";
  entries: SteeringEntry[];
}

export interface SteeringArchiveContextValue {
  sessionId: string | undefined;
  get: (runId: string | undefined) => ArchivedSteeringRecord;
  ensure: (runId: string, runStatus?: ResearchRun["status"]) => void;
}

const IDLE_RECORD: ArchivedSteeringRecord = { status: "idle", entries: [] };

export const SteeringArchive = createContext<SteeringArchiveContextValue | null>(null);

function cacheKey(sessionId: string, runId: string): string {
  return `${sessionId}:${runId}`;
}

export function useArchivedSteering(
  sessionId: string | undefined,
  runs: readonly ResearchRun[],
  busy: boolean,
): SteeringArchiveContextValue {
  const [records, setRecords] = useState<Record<string, ArchivedSteeringRecord>>({});
  const recordsRef = useRef(records);
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  const sessionRef = useRef(sessionId);

  useEffect(() => {
    recordsRef.current = records;
  }, [records]);

  useEffect(() => {
    sessionRef.current = sessionId;
    // 切换会话时立即取消上一会话全部在途请求，防止慢响应串轮
    const active = controllersRef.current;
    return () => {
      for (const controller of active.values()) {
        controller.abort();
      }
      active.clear();
    };
  }, [sessionId]);

  const fetchRunSteering = useCallback(
    (sid: string, runId: string, runStatus?: ResearchRun["status"], forceRetry = false) => {
      if (!sid || !runId) return;
      const key = cacheKey(sid, runId);
      const existing = recordsRef.current[key];
      if (
        !forceRetry &&
        existing &&
        (existing.status === "loading" || existing.status === "ready")
      ) {
        return;
      }
      if (controllersRef.current.has(key)) return;

      const controller = new AbortController();
      controllersRef.current.set(key, controller);

      void api
        .listSteering(sid, runId, controller.signal)
        .then((items) => {
          if (controller.signal.aborted || sessionRef.current !== sid) return;
          const entries = toReadOnlySteeringEntries(items, runId, runStatus);
          setRecords((prev) => ({
            ...prev,
            [key]: { status: "ready", entries },
          }));
        })
        .catch(() => {
          if (controller.signal.aborted || sessionRef.current !== sid) return;
          setRecords((prev) => ({
            ...prev,
            [key]: { status: "error", entries: prev[key]?.entries ?? [] },
          }));
        })
        .finally(() => {
          if (controllersRef.current.get(key) === controller) {
            controllersRef.current.delete(key);
          }
        });
    },
    [],
  );

  // 刷新或切换会话后，对最近少量可见的 agent 运行做有界预取，避免全历史 N+1
  useEffect(() => {
    if (!sessionId || busy || runs.length === 0) return;
    const targets = selectSteeringPrefetchRuns(runs, sessionId, 6);
    for (const run of targets) {
      fetchRunSteering(sessionId, run.run_id, run.status);
    }
  }, [sessionId, runs, busy, fetchRunSteering]);

  const get = useCallback(
    (runId: string | undefined): ArchivedSteeringRecord => {
      if (!sessionId || !runId) return IDLE_RECORD;
      return records[cacheKey(sessionId, runId)] ?? IDLE_RECORD;
    },
    [sessionId, records],
  );

  const ensure = useCallback(
    (runId: string, runStatus?: ResearchRun["status"]) => {
      if (!sessionId || !runId) return;
      const key = cacheKey(sessionId, runId);
      const existing = recordsRef.current[key];
      fetchRunSteering(sessionId, runId, runStatus, existing?.status === "error");
    },
    [sessionId, fetchRunSteering],
  );

  return useMemo(
    () => ({
      sessionId,
      get,
      ensure,
    }),
    [sessionId, get, ensure],
  );
}
