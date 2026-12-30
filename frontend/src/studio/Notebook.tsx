import { useState, useImperativeHandle, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";
import {
  ArrowUpRight,
  Check,
  ChevronDown,
  Circle,
  CopyPlus,
  CornerDownLeft,
  Highlighter,
  MessageSquarePlus,
  MessageSquareText,
  Minus,
  MousePointer2,
  PenLine,
  RectangleHorizontal,
  Redo2,
  Trash2,
  Type,
  Undo2,
  X,
  List,
  Ellipsis,
  ZoomIn,
  ZoomOut,
  Paintbrush,
} from "lucide-react";
import { catalog, relatives } from "./coordinates";
import { artBounds, maxNotes } from "./illustration";
import { Action, Option, Popup, Swatches } from "./Tools";
import { Revision, SaveNotice } from "./Revision";
import { inkColor, type Ink } from "./ink";
import type { Pen } from "./InkSurface";
import type { Notebook } from "./useNotebook";
import type { Mark } from "./protocol";
import s from "./Notebook.module.css";

const tools = [
  { id: "select", label: "选择与移动", Icon: MousePointer2 },
  { id: "note", label: "添加批注", Icon: MessageSquareText },
  { id: "highlight", label: "高亮", Icon: Highlighter },
  { id: "pen", label: "自由画笔", Icon: PenLine },
  { id: "ellipse", label: "圈画", Icon: Circle },
  { id: "arrow", label: "箭头", Icon: ArrowUpRight },
  { id: "box", label: "方框", Icon: RectangleHorizontal },
  { id: "line", label: "直线", Icon: Minus },
  { id: "label", label: "行内文字", Icon: Type },
  { id: "erase", label: "删除标记", Icon: Trash2 },
] as const;
const nameFor = (kind: Pen) => tools.find((tool) => tool.id === kind)?.label;
function Color({
  ink,
  width,
  apply,
  stroke,
  style,
}: {
  ink: Ink;
  width: number;
  stroke: Notebook["stroke"];
  style: Notebook["surface"]["style"];
  apply: (ink: Ink, width: number) => void;
}) {
  return (
    <Popup
      label="颜色与笔宽"
      trigger={
        <>
          <span className={s.ink} style={{ color: inkColor(ink) }} />
          <ChevronDown className={s.down} />
        </>
      }
    >
      <Swatches ink={ink} onChange={(tone) => apply(tone, width)} />
      <div className={s.nibs} role="group" aria-label="线条风格">
        {(["hand", "precise"] as const).map((v) => (
          <button key={v} type="button" aria-pressed={style === v} onClick={() => stroke(v)}>
            <svg viewBox="0 0 34 14" aria-hidden="true">
              {v === "hand" ? (
                <path
                  fill="currentColor"
                  d="M1 10C9 3 13 1 17 5S21 12 33 4C24 13 20 13 16 8S9 6 2 11Q.4 11 1 10Z"
                />
              ) : (
                <path d="M2 9L32 5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
              )}
            </svg>
            {v === "hand" ? "自然" : "规整"}
          </button>
        ))}
      </div>
      <div className={s.weights} role="group" aria-label="笔宽">
        {[1, 2, 4, 7].map((w) => (
          <button
            type="button"
            key={w}
            aria-label={w + " 磅"}
            aria-pressed={w === width}
            onClick={() => apply(ink, w)}
          >
            <span style={{ height: w }} />
          </button>
        ))}
      </div>
    </Popup>
  );
}

export function NotebookBar({
  book,
  title,
  go,
  actions,
  chatMarkIds,
  onToggleChatMark,
}: {
  book: Notebook;
  title: string;
  go: (mark: Mark) => void;
  actions?: ReactNode;
  chatMarkIds?: readonly string[];
  onToggleChatMark?: (mark: Mark) => void;
}) {
  const { surface, setTool, apply, working, reset } = book;
  const { tool, marks, disabled } = surface;
  const { doc, state } = working;
  const groups = catalog(marks);
  return (
    <>
      <div className={s.bar} role="toolbar" aria-label="批注工具">
        <div className={s.left}>
          {tools.map(({ id, label, Icon }, i) => (
            <div className={i >= 6 ? s.extra : i >= 3 ? s.medium : s.base} key={id}>
              <Action
                label={label}
                current={tool === id}
                disabled={disabled}
                onClick={() => setTool(id)}
              >
                <Icon />
              </Action>
            </div>
          ))}
          <div className={s.more}>
            <Popup label="更多画笔" disabled={disabled} trigger={<Ellipsis />}>
              {tools.slice(3).map(({ id, label, Icon }) => (
                <Option key={id} current={tool === id} onClick={() => setTool(id)}>
                  <Icon />
                  {label}
                </Option>
              ))}
            </Popup>
          </div>
          <Color
            ink={surface.ink}
            width={surface.width}
            apply={apply}
            stroke={book.stroke}
            style={surface.style}
          />
        </div>
        <div className={s.right}>
          <Action
            label="撤销"
            onClick={() => {
              reset();
              doc.undo();
            }}
            disabled={disabled || !state.undo}
          >
            <Undo2 />
          </Action>
          <Action
            label="重做"
            onClick={() => {
              reset();
              doc.redo();
            }}
            disabled={disabled || !state.redo}
          >
            <Redo2 />
          </Action>
          <Popup label={"全部批注 · " + groups.length} align="end" trigger={<List />}>
            <div className={s.catalog}>
              <h4>全部批注 · {groups.length}</h4>
              {!marks.length ? (
                <p>选一种工具，在原文上点按或拖动。</p>
              ) : (
                groups.map(({ anchor: mark, label, count }) => {
                  const picked = chatMarkIds?.includes(mark.id) ?? false;
                  return (
                    <div key={mark.id} className={s.catalogRow}>
                      <Option
                        onClick={() => {
                          go(mark);
                          surface.inspect(mark);
                        }}
                      >
                        <i style={{ background: inkColor(mark.ink) }} />
                        <span>
                          第 {mark.page} 页 · {mark.author === "agent" ? "助手" : "手动"}
                          {count > 1 && mark.kind !== "pen" && !mark.regions?.length ? "图解" : ""}
                          <strong>{label || nameFor(mark.kind)}</strong>
                        </span>
                      </Option>
                      {onToggleChatMark ? (
                        <button
                          type="button"
                          className={s.catalogPick}
                          aria-pressed={picked}
                          aria-label={picked ? "移出对话参考" : "加入对话参考"}
                          title={picked ? "移出对话参考" : "加入对话参考"}
                          onClick={(event) => {
                            event.stopPropagation();
                            onToggleChatMark(mark);
                          }}
                        >
                          {picked ? "已选" : "+对话"}
                        </button>
                      ) : null}
                    </div>
                  );
                })
              )}
            </div>
          </Popup>
          <Revision working={working} title={title} reset={reset} />
          {actions}
        </div>
      </div>
      <SaveNotice working={working} title={title} reset={reset} />
    </>
  );
}

function IllustrationTools({
  book,
  group,
  mark,
  edit,
}: {
  book: Notebook;
  group: Mark[];
  mark: Mark;
  edit: () => void;
}) {
  const { surface, scaleIllustration, duplicateIllustration, separate } = book;
  const { x, y, r, b } = artBounds(group);
  const extent = Math.max(r - x, b - y);
  const full = surface.marks.length + group.length > maxNotes;
  return (
    <section className={s.artTools} aria-label="插画工具" data-left={x + r > 1}>
      <div className={s.head}>
        <Paintbrush size={14} />第 {mark.page} 页 · 手绘插画 · {group.length} 笔
        <Action label="收起插画工具" onClick={book.reset}>
          <X />
        </Action>
      </div>
      <div className={s.artActions}>
        <Action
          label="等比缩小插画"
          onClick={() => scaleIllustration(1 / 1.15)}
          disabled={extent <= 0.025}
        >
          <ZoomOut />
        </Action>
        <Action label="等比放大插画" onClick={() => scaleIllustration(1.15)} disabled={extent >= 1}>
          <ZoomIn />
        </Action>
        <Action
          label={full ? "批注数量已达上限" : "复制整幅插画"}
          onClick={duplicateIllustration}
          disabled={full}
        >
          <CopyPlus />
        </Action>
        <Action label="编辑这笔的批注" onClick={edit}>
          <MessageSquareText />
        </Action>
        {group.length > 1 && (
          <button type="button" className={s.split} onClick={() => separate(mark)}>
            拆开
          </button>
        )}
        <Action label="删除整组" onClick={() => surface.remove(mark.id)}>
          <Trash2 />
        </Action>
      </div>
      <small>拖动插画可移动，拖动四角可等比缩放。</small>
    </section>
  );
}

function Comment({
  book,
  mark,
  chatMarkIds,
  onToggleChatMark,
  onDraftMarkInChat,
}: {
  book: Notebook;
  mark: Mark;
  chatMarkIds?: readonly string[];
  onToggleChatMark?: (mark: Mark) => void;
  onDraftMarkInChat?: (mark: Mark) => void;
}) {
  const { surface, apply } = book;
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(mark.text);
  const [before, setBefore] = useState(mark.text);
  const reduced = useReducedMotion();
  const grouped = !!mark.group_id && relatives(surface.marks, mark).length > 1;
  const must = mark.kind === "note" || mark.kind === "label" || !!mark.regions?.length;
  const valid = !must || !!text.trim();
  const exists = surface.marks.some((item) => item.id === mark.id);
  const inChat = exists && (chatMarkIds?.includes(mark.id) ?? false);
  if (before !== mark.text) {
    setBefore(mark.text);
    setText(mark.text);
  }
  function close() {
    surface.inspect(null);
  }
  function save() {
    if (!valid) return;
    if (!exists || text !== mark.text) surface.draw({ ...mark, text: text.trim() });
    close();
  }
  useImperativeHandle(book.confirmText, () => () => {
    if (!valid) return false;
    save();
    return true;
  });
  if (book.art && !editing)
    return (
      <IllustrationTools group={book.art} book={book} mark={mark} edit={() => setEditing(true)} />
    );
  return (
    <motion.section
      aria-label="批注内容"
      className={s.comment}
      initial={reduced ? false : { opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ type: "spring", stiffness: 400, damping: 32 }}
    >
      <div className={s.head}>
        <i style={{ background: inkColor(mark.ink) }} />第 {mark.page} 页 ·{" "}
        {mark.author === "agent" ? "助手批注" : nameFor(mark.kind)}
        <Action label="收起批注" onClick={() => (valid && exists ? save() : close())}>
          <X />
        </Action>
      </div>
      {mark.quote && (
        <blockquote className={s.quote} style={{ borderColor: inkColor(mark.ink) }}>
          {mark.quote}
        </blockquote>
      )}
      <textarea
        aria-label="批注文字"
        rows={3}
        maxLength={2000}
        value={text}
        autoFocus={!exists}
        placeholder={must ? "写下这段话…" : "给标记附上一句话…"}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing) return;
          e.stopPropagation();
          if (e.key === "Escape") close();
          if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) save();
        }}
      />
      <div className={s.foot}>
        <Swatches ink={mark.ink} onChange={(tone) => apply(tone, mark.width)} />
        {exists && onToggleChatMark && (
          <button
            type="button"
            className={s.chatAction}
            aria-pressed={inChat}
            onClick={() => onToggleChatMark(mark)}
          >
            {inChat ? "已在对话" : "加入对话"}
          </button>
        )}
        {exists && onDraftMarkInChat && (
          <button
            type="button"
            className={s.chatAction}
            title="在统一对话输入框起草一句话（不会自动发送）"
            onClick={() => onDraftMarkInChat(mark)}
          >
            <MessageSquarePlus size={12} aria-hidden="true" />
            起草提问
          </button>
        )}
        {grouped && (
          <button type="button" className={s.split} onClick={() => book.separate(mark)}>
            拆开
          </button>
        )}
        {exists && (
          <Action label={grouped ? "删除整组" : "删除批注"} onClick={() => surface.remove(mark.id)}>
            <Trash2 />
          </Action>
        )}
        <button type="button" className={s.done} onClick={save} disabled={!valid}>
          {!exists ? "添加" : text === mark.text ? "收起" : "完成"}
          {text === mark.text ? <Check size={13} /> : <CornerDownLeft size={13} />}
        </button>
      </div>
    </motion.section>
  );
}

export function NoteDetail({
  book,
  chatMarkIds,
  onToggleChatMark,
  onDraftMarkInChat,
}: {
  book: Notebook;
  chatMarkIds?: readonly string[];
  onToggleChatMark?: (mark: Mark) => void;
  onDraftMarkInChat?: (mark: Mark) => void;
}) {
  const { chosen, surface } = book;
  if (surface.disabled) return null;
  if (chosen)
    return (
      <Comment
        key={chosen.id}
        mark={chosen}
        book={book}
        chatMarkIds={chatMarkIds}
        onToggleChatMark={onToggleChatMark}
        onDraftMarkInChat={onDraftMarkInChat}
      />
    );
  if (surface.tool === "select") return null;
  const tip =
    surface.tool === "note" || surface.tool === "label"
      ? "点一下落笔"
      : surface.tool === "erase"
        ? "点击移除"
        : "拖动绘制";
  return (
    <button type="button" onClick={book.reset} className={s.hint} aria-label="结束绘制">
      <span style={{ color: inkColor(surface.ink) }}>{nameFor(surface.tool)}</span>
      {tip}
      <X size={13} />
    </button>
  );
}
