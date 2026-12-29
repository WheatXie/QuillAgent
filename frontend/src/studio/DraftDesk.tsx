import {
  useRef,
  useState,
  useMemo,
  useCallback,
  useLayoutEffect,
  useImperativeHandle,
  type RefObject,
  type CSSProperties,
  type ReactNode,
} from "react";
import {
  Undo2,
  Redo2,
  ChevronDown,
  ArrowUp,
  ArrowDown,
  Plus,
  Trash2,
  BookOpen,
  ListTree,
  FilePlus2,
  BetweenHorizontalStart,
  Ellipsis,
  MessageSquarePlus,
  Rows3,
} from "lucide-react";
import { Action, Option, Popup } from "./Tools";
import type { Working } from "./document";
import { ExportButton } from "./ExportButton";
import { Revision, SaveNotice } from "./Revision";
import { Typeset } from "./Typeset";
import { OriginCompare } from "./OriginCompare";
import { DraftBlock, type EditOps } from "./DraftBlock";
import { FindPassage } from "./FindPassage";
import { alter, insert, move, blank, kinds, sequence } from "./manuscript";
import type { Paragraph, Layout, BlockKind, Draft, Origin } from "./protocol";
import { draftPlace, placeDraft, type DraftPlace, type Entry } from "./position";
import s from "./DraftDesk.module.css";

export type DraftLocation = (explicit: boolean) => { place: DraftPlace; follow: boolean } | null;

interface Props {
  working: Working<Draft>;
  title: string;
  modes: ReactNode;
  actions: ReactNode;
  locate: (origin: Origin) => void;
  entry: Entry;
  location: RefObject<DraftLocation | null>;
  preview?: Draft;
  assistant?: (id: string | null, origin: number | undefined) => ReactNode;
  onDraftInChat?: (input: { page: number; quote: string }) => void;
}

function pageStyle(l: Layout) {
  const width = l.paper === "A4" ? 210 : 215.9;
  const fonts = {
    serif: '"Times New Roman","Songti SC","Noto Serif CJK SC",serif',
    kai: '"Kaiti SC","KaiTi","STKaiti",serif',
    sans: 'Arial,"PingFang SC","Noto Sans CJK SC",sans-serif',
  };
  return {
    fontFamily: fonts[l.font],
    fontSize: l.size + "pt",
    lineHeight: l.line_height,
    letterSpacing: l.spacing + "em",
    maxWidth: width + "mm",
    "--page-top": l.top + "mm",
    "--page-bottom": l.bottom + "mm",
    "--page-left": (l.left / width) * 100 + "%",
    "--page-right": (l.right / width) * 100 + "%",
    "--page-indent": l.indent + "em",
    "--page-gap": l.paragraph_gap + "mm",
  } as CSSProperties;
}
function BlockTools({
  block,
  change,
  busy,
}: {
  block?: Paragraph;
  change: (change: Partial<Paragraph>) => void;
  busy: boolean;
}) {
  if (!block) return <span className={s.tip}>点选段落开始编辑</span>;
  if (block.kind === "break") return <span className={s.tip}>分页符</span>;
  return (
    <>
      <Popup
        label="段落类型"
        disabled={busy}
        trigger={
          <>
            <span className={s.kind}>{kinds[block.kind]}</span>
            <ChevronDown />
          </>
        }
      >
        {(Object.keys(kinds) as BlockKind[])
          .filter((k) => k !== "break" && (k !== "figure" || block.origin))
          .map((k) => (
            <Option key={k} current={block.kind === k} onClick={() => change({ kind: k })}>
              {kinds[k]}
            </Option>
          ))}
      </Popup>
      {block.kind === "heading" && (
        <Popup
          label="标题层级"
          disabled={busy}
          trigger={
            <>
              <span>H{block.level}</span>
              <ChevronDown />
            </>
          }
        >
          {[1, 2, 3, 4, 5, 6].map((n) => (
            <Option key={n} current={block.level === n} onClick={() => change({ level: n })}>
              {n} 级标题
            </Option>
          ))}
        </Popup>
      )}
    </>
  );
}

function scrollTo(block: HTMLElement, center: boolean) {
  const motion = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  block.scrollIntoView({
    behavior: center && motion ? "smooth" : "instant",
    block: center ? "center" : "nearest",
  });
}

export function DraftDesk({
  working,
  title,
  modes,
  actions,
  locate,
  entry,
  location,
  preview,
  assistant,
  onDraftInChat,
}: Props) {
  const { doc, state } = working;
  const sheet = useRef<HTMLElement>(null);
  const [chosen, select] = useState<string | null>(entry.resume?.active ? entry.resume.id : null);
  const startTop = useRef<number | null>(null);
  const navigated = useRef(false);
  const value = preview ?? state.doc?.content;
  const busy = !!preview || !value || !!state.doc?.busy || state.phase === "loading";
  const blocks = value?.blocks;
  const selected = blocks?.find((b) => b.id === chosen);
  const index = selected && blocks ? blocks.indexOf(selected) : -1;
  const numbers = useMemo(
    () => sequence(blocks ?? [], !!value?.layout.heading_numbers),
    [blocks, value?.layout.heading_numbers],
  );
  const headings = useMemo(
    () => blocks?.filter((b) => b.kind === "heading" || b.kind === "title") ?? [],
    [blocks],
  );
  const jump = useCallback((id: string, caret?: number, center = true) => {
    navigated.current = true;
    select(id);
    requestAnimationFrame(() => {
      const block = sheet.current?.querySelector<HTMLElement>(
        '[data-block-id="' + CSS.escape(id) + '"]',
      );
      if (!block) return;
      const input = block.querySelector("textarea");
      if (input) {
        input.focus({ preventScroll: true });
        const pos = caret ?? input.value.length;
        input.setSelectionRange(pos, pos);
      } else block.focus({ preventScroll: true });
      if (center || caret === 0) scrollTo(block, center);
    });
  }, []);
  useLayoutEffect(() => {
    if (!blocks || startTop.current !== null || state.phase === "loading") return;
    // 再次进入时旧快照可能先挂载，等当前打开请求启动；用户已跳转则不再移动。
    const frame = requestAnimationFrame(() => {
      const host = sheet.current?.parentElement;
      if (!sheet.current || !host || doc.get().phase === "loading") return;
      if (!navigated.current && !host.scrollTop) placeDraft(sheet.current, blocks, entry);
      startTop.current = host.scrollTop;
    });
    return () => cancelAnimationFrame(frame);
  }, [blocks, doc, entry, state.phase]);
  useImperativeHandle(
    location,
    () => (explicit) => {
      const host = sheet.current?.parentElement;
      if (!sheet.current || !host || !blocks) return null;
      const place = draftPlace(sheet.current, blocks, explicit);
      if (!place) return null;
      const scrolled = Math.abs(host.scrollTop - (startTop.current ?? 0)) > 8;
      return { place, follow: navigated.current || scrolled };
    },
    [blocks],
  );
  const ops = useMemo<EditOps>(
    () => ({
      edit: (id, caret) => jump(id, caret, false),
      deselect: () => select(null),
      setText: (id, text) => doc.update((d) => alter(d, id, { text }), "text." + id),
      split: (id, start, end) => {
        const item = doc.get().doc?.content.blocks.find((b) => b.id === id);
        if (!item) return;
        const copy = blank(
          item.kind === "list" ? "list" : "text",
          item.text.slice(end),
          end < item.text.length ? item.origin : null,
        );
        doc.update((d) => insert(alter(d, id, { text: item.text.slice(0, start) }), id, copy));
        jump(copy.id, 0, false);
      },
      back: (id) => {
        const all = doc.get().doc?.content.blocks;
        if (!all) return;
        const i = all.findIndex((b) => b.id === id);
        if (i < 1) return;
        const prev = all[i - 1],
          curr = all[i];
        if (curr.text && (prev.kind !== "text" || prev.text.length + curr.text.length > 100000))
          return;
        doc.update((d) => ({
          ...d,
          blocks: alter(d, prev.id, { text: prev.text + curr.text }).blocks.filter(
            (b) => b.id !== id,
          ),
        }));
        jump(prev.id, prev.text.length, false);
      },
    }),
    [doc, jump],
  );
  function add(kind: BlockKind) {
    const block = blank(kind, kind === "table" ? "| 项目 | 数据 |\n| --- | --- |\n|  |  |" : "");
    doc.update((d) => insert(d, selected?.id ?? null, block));
    jump(block.id, 0, kind === "table" || !selected);
  }
  function shift(step: -1 | 1) {
    if (!selected) return;
    doc.update((d) => move(d, selected.id, step));
    jump(selected.id);
  }
  function remove() {
    if (!selected || !blocks || blocks.length === 1) return;
    doc.update((d) => ({ ...d, blocks: d.blocks.filter((b) => b.id !== selected.id) }));
    select(null);
  }
  function showOrigin() {
    if (selected?.origin) locate(selected.origin);
  }
  return (
    <section
      className={s.desk}
      aria-label="论文编辑稿"
      onKeyDown={(e) => {
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
          e.preventDefault();
          void doc.flush();
        }
      }}
    >
      <div className={s.primary}>
        {modes}
        <div className={s.filename} title={title}>
          {title.replace(/\.pdf$/i, "")}
        </div>
        <div className={s.group}>
          {assistant?.(selected?.id ?? null, selected?.origin?.page)}
          <Action label="撤销" onClick={doc.undo} disabled={busy || !state.undo}>
            <Undo2 />
          </Action>
          <Action label="重做" onClick={doc.redo} disabled={busy || !state.redo}>
            <Redo2 />
          </Action>
          <Revision working={working} title={title} reset={() => select(null)} />
          <ExportButton working={working} title={title} disabled={busy} />
          {actions}
        </div>
      </div>
      <div className={s.bar} role="toolbar" aria-label="编辑工具">
        <div className={s.group}>
          <Popup label="稿件目录" trigger={<ListTree />} disabled={!headings.length}>
            <div className={s.headings}>
              {headings.map((b) => (
                <Option key={b.id} onClick={() => jump(b.id)}>
                  <span style={{ paddingLeft: b.kind === "title" ? 0 : b.level * 8 }}>
                    {numbers[b.id]}
                    {b.text || "未命名"}
                  </span>
                </Option>
              ))}
            </div>
          </Popup>
          <Popup label="插入段落" trigger={<Plus />} disabled={busy}>
            <Option onClick={() => add("text")}>
              <FilePlus2 />
              {selected ? "下方插入正文" : "文末追加正文"}
            </Option>
            <Option onClick={() => add("heading")}>章节标题</Option>
            <Option onClick={() => add("table")}>
              <Rows3 />
              表格
            </Option>
            <Option onClick={() => add("formula")}>公式</Option>
            <Option onClick={() => add("break")}>
              <BetweenHorizontalStart />
              分页符
            </Option>
          </Popup>
          <BlockTools
            block={selected}
            busy={busy}
            change={(change) => selected && doc.update((d) => alter(d, selected.id, change))}
          />
          {selected && (
            <Popup label="段落操作" disabled={busy} trigger={<Ellipsis />}>
              {selected.origin && (
                <Option onClick={showOrigin}>
                  <BookOpen />
                  看原文 · 第 {selected.origin.page} 页
                </Option>
              )}
              {onDraftInChat && (
                <Option
                  onClick={() =>
                    onDraftInChat({
                      page: selected.origin?.page ?? entry.reading.page,
                      quote: selected.text.slice(0, 600),
                    })
                  }
                >
                  <MessageSquarePlus />
                  在对话中起草改稿
                </Option>
              )}
              <Option onClick={() => shift(-1)} disabled={index <= 0}>
                <ArrowUp />
                上移
              </Option>
              <Option onClick={() => shift(1)} disabled={index === (blocks?.length ?? 0) - 1}>
                <ArrowDown />
                下移
              </Option>
              <Option onClick={remove} disabled={blocks?.length === 1}>
                <Trash2 />
                删除段落
              </Option>
            </Popup>
          )}
        </div>
        <div className={s.group}>
          <OriginCompare
            key={working.path}
            working={working}
            selected={selected}
            show={showOrigin}
            disabled={busy}
          />
          <FindPassage working={working} jump={jump} />
          {value && (
            <Typeset
              layout={value.layout}
              disabled={busy}
              update={(layout, key) =>
                doc.update((d) => ({ ...d, layout }), key && "layout." + key)
              }
            />
          )}
        </div>
      </div>
      <SaveNotice working={working} title={title} reset={() => select(null)} />
      <div
        className={s.scroller}
        onClick={(e) => {
          if (!(e.target as Element).closest("[data-block-id]")) select(null);
        }}
      >
        {value && state.doc ? (
          <article
            ref={sheet}
            className={s.sheet}
            data-paper-layout=""
            style={pageStyle(value.layout)}
            aria-label="可编辑论文"
            data-readonly={busy}
          >
            {value.layout.header && <header>{value.layout.header}</header>}
            {value.blocks.map((block) => (
              <DraftBlock
                key={block.id}
                block={block}
                file={state.doc!.file_id}
                active={selected === block}
                label={numbers[block.id]}
                busy={busy}
                ops={ops}
              />
            ))}
            {value.layout.footer && <footer>{value.layout.footer}</footer>}
          </article>
        ) : (
          !state.error && (
            <p className={s.message} role="status">
              正在整理原文与图片…
            </p>
          )
        )}
        {value && (
          <div className={s.caption}>独立编辑稿 · 共 {value.blocks.length} 段 · 导出时分页</div>
        )}
      </div>
    </section>
  );
}
