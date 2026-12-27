import {
  memo,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import { ChevronDown, ChevronUp, FileText, Search, X } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import type { BlockOut, BlocksPayload, FileNode } from "@/api";
import { inkColor } from "@/studio/ink";
import { IconAction } from "./IconAction";
import {
  findOccurrences,
  focusOccurrence,
  focusQuote,
  indexMarkdown,
  occurrenceAt,
  type Matches,
} from "./markdownFocus";
import { sourceComponents } from "./markdownSource";
import { READER_MOTION } from "./readerMotion";
import type { RefHighlight } from "./refs";
import s from "./MarkdownReader.module.css";

interface Props {
  file: FileNode;
  doc: BlocksPayload | null;
  failed: boolean;
  highlight: RefHighlight | null;
  onViewportReady: (element: HTMLDivElement | null) => void;
  actions: ReactNode;
}

interface Find {
  sections: ReturnType<typeof indexMarkdown>;
  query: string;
  hits: Matches;
  index: number;
}

/** 单段过长时直接显示原文，避免让一次富文本解析阻塞整份资料。 */
const Body = memo(function Body({ block }: { block: BlockOut }) {
  const text = block.type === "title" ? `${"#".repeat(block.level)} ${block.text}` : block.text;
  if (text.length > 24000) return <div className={s.plain}>{text}</div>;
  return (
    <Markdown components={sourceComponents} remarkPlugins={[gfm]}>
      {text}
    </Markdown>
  );
});

const Article = memo(function Article({
  doc,
  articleRef,
  highlight,
  match,
}: {
  doc: BlocksPayload;
  articleRef: React.RefObject<HTMLElement | null>;
  highlight: RefHighlight | null;
  match?: string;
}) {
  const reduced = useReducedMotion();
  return (
    <article ref={articleRef} className={s.article}>
      {doc.blocks.map((block) => {
        const marked =
          highlight?.fileId === doc.file_id &&
          highlight.parseRevision === doc.parse_revision &&
          highlight.blockId === block.id;
        return (
          <div
            key={block.id}
            className={s.paragraph}
            data-source-block={block.id}
            data-paragraph={block.reading_order + 1}
            data-heading={block.type === "title" ? block.level : undefined}
            data-match={block.id === match || undefined}
            data-ref-highlight={marked ? block.id : undefined}
            style={
              marked && highlight.ink
                ? ({ "--md-ink": inkColor(highlight.ink) } as CSSProperties)
                : undefined
            }
          >
            {marked && (
              <motion.span
                key={highlight.token}
                aria-hidden="true"
                className={s.mark}
                initial={reduced ? false : { opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={READER_MOTION.highlightIn}
              />
            )}
            <Body block={block} />
          </div>
        );
      })}
    </article>
  );
});

export function MarkdownReader({ file, doc, failed, highlight, onViewportReady, actions }: Props) {
  const article = useRef<HTMLElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [find, setFind] = useState<Find | null>(null);
  const match = find && occurrenceAt(find.hits, find.index);

  function open() {
    if (input.current) {
      input.current.focus({ preventScroll: true });
      input.current.select();
      return;
    }
    const sections = indexMarkdown(article.current);
    setFind({ sections, query: "", hits: { count: 0, groups: [] }, index: 0 });
  }

  function search(query: string) {
    if (!find) return;
    setFind({ ...find, query, hits: findOccurrences(find.sections, query), index: 0 });
  }

  function move(delta: number) {
    if (!find?.hits.count) return;
    const index = (find.index + delta + find.hits.count) % find.hits.count;
    setFind({ ...find, index });
  }

  function close() {
    setFind(null);
    article.current?.parentElement?.focus({ preventScroll: true });
  }

  useEffect(() => {
    if (!doc) return;
    function shortcut(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || !article.current?.getClientRects().length)
        return;
      const target = event.target;
      if (
        target instanceof Element &&
        target !== input.current &&
        target.closest('input, textarea, select, [contenteditable="true"], [role="dialog"]')
      )
        return;
      if (
        (event.ctrlKey || event.metaKey) &&
        !event.altKey &&
        !event.shiftKey &&
        event.key.toLowerCase() === "f"
      ) {
        event.preventDefault();
        open();
      } else if (event.key === "Escape" && input.current) {
        event.preventDefault();
        close();
      }
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, [doc]);

  useLayoutEffect(() => {
    const host = article.current?.parentElement;
    if (host && find) return focusOccurrence(host, find.hits, find.index);
  }, [find]);

  useLayoutEffect(() => {
    const host = article.current?.parentElement;
    const block = article.current?.querySelector<HTMLElement>("[data-ref-highlight]");
    if (host && block && highlight?.snippet) return focusQuote(block, host, highlight.snippet);
  }, [highlight, doc]);

  const error = file.status === "failed" || file.status === "stale";
  return (
    <>
      <header className={`cardHead ${s.toolbar}`}>
        {find ? (
          <>
            <label className={s.field}>
              <Search size={15} aria-hidden="true" />
              <input
                ref={input}
                autoFocus
                type="text"
                value={find.query}
                aria-label="查找文中段落"
                placeholder="查找文中段落"
                onChange={(event) => search(event.target.value)}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing) return;
                  if (event.key === "Enter") {
                    event.preventDefault();
                    move(event.shiftKey ? -1 : 1);
                  }
                }}
              />
              <span aria-live="polite">
                {find.query.trim() &&
                  (match ? `${find.index + 1} / ${find.hits.count} 处` : "未找到")}
              </span>
            </label>
            <IconAction label="上一处" disabled={!match} onClick={() => move(-1)}>
              <ChevronUp size={16} />
            </IconAction>
            <IconAction label="下一处" disabled={!match} onClick={() => move(1)}>
              <ChevronDown size={16} />
            </IconAction>
            <IconAction label="关闭查找" onClick={close}>
              <X size={16} />
            </IconAction>
          </>
        ) : (
          <>
            <FileText size={16} strokeWidth={1.7} aria-hidden="true" />
            <span className={s.name} title={file.name}>
              {file.name}
            </span>
            <IconAction label="查找文中段落" disabled={!doc} onClick={open}>
              <Search size={16} />
            </IconAction>
          </>
        )}
        {actions}
      </header>
      {doc ? (
        <div
          ref={onViewportReady}
          tabIndex={0}
          role="region"
          aria-label="Markdown 原文"
          className={s.viewport}
        >
          <Article
            doc={doc}
            articleRef={article}
            highlight={highlight}
            match={match?.section.blockId}
          />
        </div>
      ) : (
        <div role="status" className={s.state}>
          {error
            ? "正文解析失败，请在文献信息中重新解析。"
            : failed
              ? "正文加载失败，请在文献信息中重新加载。"
              : "正在打开 Markdown…"}
        </div>
      )}
    </>
  );
}
