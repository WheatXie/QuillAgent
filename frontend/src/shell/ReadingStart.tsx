import { useRef, useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import { ArrowRight, ArrowUpFromLine, Files, MessageSquareText, Plus } from "lucide-react";
import type { FileNode, Project, Session } from "@/api";
import { isMarkdown, SOURCE_ACCEPT } from "./markdownSource";
import { position } from "./workspacePosition";
import { sessionsPanel } from "./panelModules";
import s from "./ReadingStart.module.css";

interface StartProps {
  project: Project | null;
  files: FileNode[];
  busy: boolean;
  open: (file: FileNode) => void;
  upload: (files: File[]) => void;
  create: () => void;
}

const spring = { type: "spring", stiffness: 305, damping: 25 } as const;

function Manuscript({ active }: { active: boolean }) {
  const reduced = useReducedMotion();
  const lifted = active && !reduced;
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 120 100"
      className={s.manuscript}
      fill="none"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <motion.g
        animate={{ rotate: lifted ? -16 : -10, y: lifted ? -2 : 1 }}
        transition={spring}
        style={{ transformOrigin: "50% 84%" }}
      >
        <path
          d="M41 20H79Q86 20 86 27V79Q86 86 79 86H41Q34 86 34 79V27Q34 20 41 20Z"
          fill="var(--accent-subtle)"
          stroke="var(--accent)"
          strokeOpacity=".48"
          strokeWidth="1.5"
        />
      </motion.g>
      <motion.g
        animate={{ rotate: lifted ? 9 : 5, y: lifted ? -5 : 0 }}
        transition={spring}
        style={{ transformOrigin: "50% 80%" }}
      >
        <path
          d="M42 15Q36 15 36 22V78Q36 85 43 85H82Q89 85 89 78V22Q89 15 82 15Z"
          fill="var(--surface)"
          stroke="var(--accent)"
          strokeWidth="1.8"
        />
        <path
          d="M68 15V39.4C68 41 69 41.4 70.1 40.5L74.4 36.7L78.9 40.5C80 41.4 81 41 81 39.4V15Z"
          fill="var(--accent)"
        />
        <path d="M46 31H59M46 37H55" stroke="var(--accent-strong)" strokeWidth="2.8" />
        <path
          d="M46 50H78M46 58H72M46 66H78M46 74H61"
          stroke="var(--text-muted)"
          strokeOpacity=".47"
          strokeWidth="2.1"
        />
        <motion.path
          d="M45 57H73"
          stroke="var(--accent)"
          strokeOpacity=".23"
          strokeWidth="7"
          strokeLinecap="butt"
          animate={{ pathLength: lifted ? 1 : 0.6 }}
          transition={spring}
        />
      </motion.g>
    </svg>
  );
}

export function ReadingStart({ project, files, upload, busy, create, open }: StartProps) {
  const pick = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [drag, setDrag] = useState(false);
  const [error, setError] = useState("");
  const [previous] = useState(() => (project ? position("reader." + project.id) : null));
  const past = files.find((f) => f.id === previous);
  const newest = files.reduce<FileNode | undefined>(
    (a, b) => (!a || a.created_at < b.created_at ? b : a),
    undefined,
  );
  const item = past ?? newest;
  const select = (list: FileList | null) => {
    if (!list?.length || busy) return;
    if (!project) {
      create();
      return;
    }
    const file = list[0];
    if (list.length === 1 && !file.name.toLowerCase().endsWith(".pdf") && !isMarkdown(file.name)) {
      setError("请选择 PDF 或 Markdown（.md）文件");
      return;
    }
    setError("");
    upload(Array.from(list));
  };
  return (
    <div
      className={s.landing}
      data-drop={drag}
      onDragOver={(event) => {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        setDrag(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDrag(false);
      }}
      onDrop={(event) => {
        event.preventDefault();
        setDrag(false);
        select(event.dataTransfer.files);
      }}
    >
      <div className={s.center}>
        <Manuscript active={over || drag} />
        <h2>
          {drag
            ? "松开以导入"
            : !project
              ? "创建研究项目"
              : past
                ? "继续阅读"
                : item
                  ? "打开文献"
                  : "添加第一篇文献"}
        </h2>
        {item && (
          <button
            className={s.open}
            onClick={() => open(item)}
            onPointerEnter={() => setOver(true)}
            onPointerLeave={() => setOver(false)}
            onFocus={() => setOver(true)}
            onBlur={() => setOver(false)}
          >
            <span className={s.file}>
              <strong title={item.name}>{item.name}</strong>
              <small>
                {past ? "上次打开" : "最近添加"} ·{" "}
                {item.size_bytes >= 1048576
                  ? (item.size_bytes / 1048576).toFixed(1) + " MB"
                  : Math.ceil(item.size_bytes / 1024) + " KB"}
              </small>
            </span>
            <ArrowRight size={18} strokeWidth={1.85} />
          </button>
        )}
        {project ? (
          <>
            <input
              type="file"
              hidden
              ref={pick}
              multiple
              accept={SOURCE_ACCEPT}
              onChange={(e) => {
                select(e.target.files);
                e.target.value = "";
              }}
            />
            <button className={s.import} onClick={() => pick.current?.click()} disabled={busy}>
              <ArrowUpFromLine size={15} />
              {busy ? "正在导入…" : "导入文献"}
            </button>
            <span className={s.hint}>可多选或拖入 PDF 或 Markdown（.md）</span>
          </>
        ) : (
          <button className={s.import} onClick={create}>
            <Plus size={16} />
            新建项目
          </button>
        )}
        {error && (
          <span className={s.hint} role="alert">
            {error}
          </span>
        )}
      </div>
    </div>
  );
}

export function ProjectOverview({
  files,
  sessions,
  onSession,
}: {
  files: FileNode[];
  sessions: Session[];
  onSession: (id: string) => void;
}) {
  const ready = files.filter(
    (f) => f.index_status === "ready" && (f.status === "ready" || f.status === "enriching"),
  ).length;
  const issues = files.filter(
    (f) => f.status === "failed" || f.status === "stale" || f.index_status === "failed",
  ).length;
  const recent = sessions
    .filter((session) => session.title && session.title !== "新会话")
    .slice(0, 5);
  const reduced = useReducedMotion();
  return (
    <section className={s.summary} aria-label="项目概览">
      <div className={s.stat}>
        <Files size={16} strokeWidth={1.7} />
        <span>项目文献</span>
        <strong>{files.length}</strong>
        <small>篇</small>
      </div>
      <div className={s.track} aria-hidden="true">
        <motion.span
          animate={{ scaleX: files.length ? ready / files.length : 0 }}
          initial={false}
          transition={reduced ? { duration: 0 } : spring}
        />
      </div>
      <div className={s.legend}>
        <span>已建索引 {ready}</span>
        {issues > 0 && <span>需处理 {issues}</span>}
      </div>
      <h3>最近会话</h3>
      {recent.length ? (
        recent.map((item) => (
          <button
            key={item.id}
            title={item.title}
            onPointerEnter={sessionsPanel.prepare}
            onFocus={sessionsPanel.prepare}
            onClick={() => onSession(item.id)}
          >
            <MessageSquareText size={15} strokeWidth={1.7} />
            <span>{item.title}</span>
          </button>
        ))
      ) : (
        <p className={s.hint}>提出问题后，可在这里接着聊。</p>
      )}
    </section>
  );
}
