/** 会话数据：项目内的会话列表、当前会话的消息、发一轮与失败重试；切会话时旧请求作废 */
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type MemorySettings, type Message, type Session } from "@/api";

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
  }, [selectedId]);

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
        // 进会话页默认接着最近一次会话，没有选中过才自动选
        setSelectedId((current) =>
          current && rows.some((row) => row.id === current) ? current : (rows[0]?.id ?? null),
        );
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) errorRef.current(error, "读取会话失败");
      });
    return () => controller.abort();
  }, [projectId, enabled]);

  // 切会话时旧请求还在路上，返回后只允许写当前这一份
  useEffect(() => {
    if (!selectedId) return;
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
  }, [selectedId]);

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

  async function create() {
    if (!projectId || creating) return;
    const pid = projectId;
    setCreating(true);
    try {
      const session = await api.createSession(pid);
      if (projectRef.current !== pid) return;
      setSessions((prev) => [session, ...prev.filter((row) => row.id !== session.id)]);
      setListFor(pid);
      setSelectedId(session.id);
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
        setSessions((prev) => [turn.session, ...prev.filter((row) => row.id !== sid)]);
        setLoaded((prev) => {
          if (!prev || prev.sessionId !== sid) return prev;
          const rows = [...prev.rows];
          for (const row of [turn.user, turn.assistant]) {
            if (!rows.some((message) => message.id === row.id)) rows.push(row);
          }
          return { sessionId: sid, rows };
        });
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
    setSessions((rows) =>
      selectedId
        ? rows.map((row) => (row.id === saved.id ? saved : row))
        : [saved, ...rows.filter((row) => row.id !== saved.id)],
    );
    if (!selectedId && !selectedRef.current) setSelectedId(saved.id);
  }

  /**
   * 一轮流式写完，把会话与消息一起对齐。
   * 首轮没有选中会话，落库后到这一刻才把会话挂上去；换文件与切面板都不改这一轮。
   */
  const finishTurn = useCallback((sessionId: string) => {
    const pid = projectRef.current;
    if (!pid) return;
    void (async () => {
      try {
        const [rows, messages] = await Promise.all([
          api.listSessions(pid),
          api.listMessages(sessionId),
        ]);
        if (projectRef.current !== pid) return;
        setSessions(rows);
        setListFor(pid);
        // 用户已经切到别的会话时不抢回来，只把列表补上
        const active = selectedRef.current;
        if (active && active !== sessionId) return;
        setSelectedId(sessionId);
        setLoaded({ sessionId, rows: messages });
      } catch {
        // 对齐失败不打断界面，下一次切会话会再拉
      }
    })();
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
    create,
    send,
    retry,
    reset,
    finishTurn,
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
