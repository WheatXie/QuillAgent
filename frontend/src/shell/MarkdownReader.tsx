import { memo, useRef, useState, type ReactNode } from "react";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import { ChevronDown, ChevronUp, FileText, Search, X } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import type { BlockOut, BlocksPayload, FileNode } from "@/api";
import { inkColor } from "@/studio/ink";
import { IconAction } from "./IconAction";
import { revealMarkdownBlock, sourceComponents } from "./markdownSource";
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
  query: string;
  hits: string[];
  index: number;
}

/** 以渲染出来的文字查找，忽略 Markdown 标记和被拦截图片的地址。 */
function findParagraphs(article: HTMLElement | null, query: string) {
  const needle = query.trim().toLowerCase();
  if (!article || !needle) return [];
  const hits: string[] = [];
  for (const child of article.querySelectorAll<HTMLElement>("[data-source-block]")) {
    if (child.dataset.sourceBlock && child.textContent?.toLowerCase().includes(needle)) {
      hits.push(child.dataset.sourceBlock);
    }
  }
  return hits;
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
          >
            {marked && (
              <motion.span
                key={highlight.token}
                aria-hidden="true"
                className={s.mark}
                style={{ color: highlight.ink ? inkColor(highlight.ink) : "var(--accent)" }}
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
  const [find, setFind] = useState<Find | null>(null);
  const match = find?.hits[find.index];

  function show(query: string, index = 0, hits = findParagraphs(article.current, query)) {
    const next = hits.length ? (index + hits.length) % hits.length : 0;
    setFind({ query, hits, index: next });
    if (hits[next]) revealMarkdownBlock(article.current?.parentElement ?? null, hits[next]);
  }

  function close() {
    setFind(null);
    article.current?.parentElement?.focus({ preventScroll: true });
  }

  const error = file.status === "failed" || file.status === "stale";
  return (
    <>
      <header className={`cardHead ${s.toolbar}`}>
        {find ? (
          <>
            <label className={s.field}>
              <Search size={15} aria-hidden="true" />
              <input
                autoFocus
                type="text"
                value={find.query}
                aria-label="查找文中段落"
                placeholder="查找文中段落"
                onChange={(event) => show(event.target.value)}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing) return;
                  if (event.key === "Escape") close();
                  if (event.key === "Enter") {
                    event.preventDefault();
                    show(find.query, find.index + (event.shiftKey ? -1 : 1), find.hits);
                  }
                }}
              />
              <span aria-live="polite">
                {find.query.trim() &&
                  (match ? `${find.index + 1} / ${find.hits.length} 段` : "未找到")}
              </span>
            </label>
            <IconAction
              label="上一处"
              disabled={!match}
              onClick={() => show(find.query, find.index - 1, find.hits)}
            >
              <ChevronUp size={16} />
            </IconAction>
            <IconAction
              label="下一处"
              disabled={!match}
              onClick={() => show(find.query, find.index + 1, find.hits)}
            >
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
            <IconAction label="查找文中段落" disabled={!doc} onClick={() => show("")}>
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
          onKeyDown={(event) => {
            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "f") {
              event.preventDefault();
              show("");
            }
          }}
        >
          <Article doc={doc} articleRef={article} highlight={highlight} match={match} />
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
