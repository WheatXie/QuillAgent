/** 会话数据：项目内的会话列表、当前会话的消息、发一轮与失败重试；切会话时旧请求作废 */
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type MemorySettings, type Message, type Session, type Turn } from "@/api";
import { position, rememberPosition } from "./workspacePosition";

/** 一轮还没落库的提问，用来在失败后保留原文并给重试 */
export interface TurnAttempt {
  content: string;
  status: "sending" | "failed";
  at: string;
  error?: string;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "请求失败";
}

/** 会话状态与动作。projectId 为空时不发请求，enabled 控制列表是否现在拉 */
export function useSessions(
  projectId: string | null,
  enabled: boolean,
  onError: (error: unknown, title: string) => void,
) {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loaded, setLoaded] = useState<{ sessionId: string; rows: Message[] } | null>(null);
  const [attempts, setAttempts] = useState<Record<string, TurnAttempt>>({});
  const [creating, setCreating] = useState(false);
  // 列表拉到哪一天的项目，用来区分「还没拉」和「这个项目就是空的」
  const [listFor, setListFor] = useState<string | null>(null);
  const projectRef = useRef(projectId);
  // 刷新时要拿当前选中的会话，放 ref 避免回调跟着选中项换身份
  const selectedRef = useRef(selectedId);
  // 回调放 ref：通知函数换身份不该让列表重拉
  const errorRef = useRef(onError);

  useEffect(() => {
    projectRef.current = projectId;
  }, [projectId]);

  useEffect(() => {
    selectedRef.current = selectedId;
    if (projectId && projectId === listFor && selectedId) rememberPosition(selectedId, projectId);
  }, [selectedId, projectId, listFor]);

  useEffect(() => {
    errorRef.current = onError;
  }, [onError]);

  // 只认最后一次项目：切项目时上一份列表随后到达也不写回
  useEffect(() => {
    if (!projectId || !enabled) return;
    const controller = new AbortController();
    api
      .listSessions(projectId, controller.signal)
      .then((rows) => {
        if (controller.signal.aborted) return;
        setSessions(rows);
        setListFor(projectId);
        const previous = position(projectId);
        setSelectedId((current) => {
          const match = rows.find((row) => row.id === (current ?? previous));
          return match?.id ?? rows[0]?.id ?? null;
        });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) errorRef.current(error, "读取会话失败");
      });
    return () => controller.abort();
  }, [projectId, enabled]);

  // 切会话时旧请求还在路上，返回后只允许写当前这一份
  useEffect(() => {
    if (!selectedId || loaded?.sessionId === selectedId) return;
    const controller = new AbortController();
    api
      .listMessages(selectedId, controller.signal)
      .then((rows) => {
        if (controller.signal.aborted) return;
        setLoaded({ sessionId: selectedId, rows });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setLoaded({ sessionId: selectedId, rows: [] });
        errorRef.current(error, "读取消息失败");
      });
    return () => controller.abort();
  }, [selectedId, loaded?.sessionId]);

  const reset = useCallback(() => {
    setSessions([]);
    setSelectedId(null);
    setLoaded(null);
    setAttempts({});
    setListFor(null);
  }, []);

  const select = useCallback((sessionId: string) => {
    setSelectedId(sessionId);
  }, []);

  /** 创建接口已经确认它是新会话。直接登记空消息，首轮失败后重试仍能沿用这个 ID。 */
  function adopt(session: Session) {
    if (projectRef.current !== session.project_id) return;
    setSessions((prev) => [session, ...prev.filter((row) => row.id !== session.id)]);
    setListFor(session.project_id);
    setSelectedId(session.id);
    setLoaded({ sessionId: session.id, rows: [] });
  }

  async function create() {
    if (!projectId || creating || listFor !== projectId) return;
    const pid = projectId;
    setCreating(true);
    try {
      const session = await api.createSession(pid);
      adopt(session);
    } catch (error) {
      if (projectRef.current === pid) errorRef.current(error, "新建会话失败");
    } finally {
      setCreating(false);
    }
  }

  /** 发一条提问。成功写回两条消息，失败把原文留下等重试，不重复落库 */
  function send(content: string) {
    const text = content.trim();
    const sid = selectedId;
    if (!sid || !text || attempts[sid]?.status === "sending") return;
    const pid = projectId;
    const at = new Date().toISOString();
    setAttempts((prev) => ({ ...prev, [sid]: { content: text, status: "sending", at } }));
    api
      .sendTurn(sid, text)
      .then((turn) => {
        if (projectRef.current !== pid) return;
        setAttempts((prev) => {
          const next = { ...prev };
          delete next[sid];
          return next;
        });
        finishTurn(turn);
      })
      .catch((error: unknown) => {
        if (projectRef.current !== pid) return;
        setAttempts((prev) => ({
          ...prev,
          [sid]: { content: text, status: "failed", at, error: messageOf(error) },
        }));
        errorRef.current(error, "未发送");
      });
  }

  /** 重试失败的那一轮；失败时后端没有写库，重发不会出现重复消息 */
  function retry() {
    const attempt = selectedId ? attempts[selectedId] : undefined;
    if (!attempt) return;
    send(attempt.content);
  }

  async function saveMemory(memory: MemorySettings) {
    if (!projectId || listFor !== projectId) throw new Error("请等待会话加载完成");
    const saved = selectedId
      ? await api.saveMemory(selectedId, memory)
      : await api.createSession(projectId, memory);
    if (projectRef.current !== projectId) return;
    if (!selectedId && !selectedRef.current) {
      adopt(saved);
      return;
    }
    setSessions((rows) =>
      selectedId
        ? rows.map((row) => (row.id === saved.id ? { ...row, memory: saved.memory } : row))
        : [saved, ...rows.filter((row) => row.id !== saved.id)],
    );
  }

  /** done 在事务提交后携带完整回执。只追加本轮，两条旧请求不必再读整份历史。 */
  const finishTurn = useCallback((turn: Turn) => {
    const { session, user, assistant } = turn;
    if (session.project_id !== projectRef.current) return;
    setSessions((rows) => {
      const current = rows.find((row) => row.id === session.id);
      const memory = current?.memory ?? session.memory;
      return [{ ...session, memory }, ...rows.filter((row) => row.id !== session.id)];
    });
    setLoaded((prev) => {
      if (prev?.sessionId !== session.id) return prev;
      const added = [user, assistant].filter(
        (item) => !prev.rows.some((row) => row.id === item.id),
      );
      return added.length ? { ...prev, rows: [...prev.rows, ...added] } : prev;
    });
  }, []);

  /** 主动向服务端重拉本会话的真实持久消息（用于续接失效或刷新后核对） */
  const refreshMessages = useCallback(async (sessionId: string) => {
    const sid = sessionId;
    if (!sid) return;
    try {
      const rows = (await api.listMessages(sid, AbortSignal.timeout(6000))).filter(
        (row) => row.session_id === sid,
      );
      if (selectedRef.current === sid) {
        setLoaded({ sessionId: sid, rows });
      }
      return rows;
    } catch (error) {
      if (selectedRef.current === sid) errorRef.current(error, "核对会话消息失败");
    }
  }, []);

  const selected = sessions.find((row) => row.id === selectedId) ?? null;
  const attempt = selectedId ? (attempts[selectedId] ?? null) : null;
  const messages = loaded && loaded.sessionId === selectedId ? loaded.rows : [];

  return {
    sessions,
    selected,
    messages,
    attempt,
    creating,
    // 加载中由「有没有为这个项目 / 会话拉过」推出来，不在 effect 里另存一份状态
    listLoading: Boolean(projectId && enabled && listFor !== projectId),
    messageLoading: Boolean(selectedId && loaded?.sessionId !== selectedId),
    sending: attempt?.status === "sending",
    select,
    adopt,
    create,
    send,
    retry,
    reset,
    finishTurn,
    refreshMessages,
    saveMemory,
  };
}

/** 会话行右侧的时间：今天给时刻，昨天给词，更早给月日，列宽稳定 */
export function formatSessionTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
  }
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return "昨天";
  return date.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });
}
