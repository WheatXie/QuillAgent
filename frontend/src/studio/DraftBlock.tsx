import { memo, useLayoutEffect, useRef, type KeyboardEvent, type RefObject } from "react";
import type { Paragraph } from "./protocol";
import { figureUrl, kinds } from "./manuscript";
import s from "./DraftDesk.module.css";

export interface EditOps {
  edit: (id: string, caret?: number) => void;
  setText: (id: string, text: string) => void;
  split: (id: string, start: number, end: number) => void;
  back: (id: string) => void;
  deselect: () => void;
}
interface Props {
  file: string;
  block: Paragraph;
  label?: string;
  active: boolean;
  busy: boolean;
  ops: EditOps;
}
function Table({ text }: { text: string }) {
  if (!text.includes("|")) return <>{text}</>;
  const rows = text
    .split("\n")
    .map((row) =>
      row
        .trim()
        .replace(/^\||\|$/g, "")
        .split(/(?<!\\)\|/)
        .map((cell) => cell.trim().replaceAll("\\|", "|")),
    )
    .filter((cells) => !cells.every((v) => /^:?-+:?$/.test(v)));
  return (
    <table>
      <tbody>
        {rows.map((cells, i) => (
          <tr key={i}>{cells.map((v, j) => (i ? <td key={j}>{v}</td> : <th key={j}>{v}</th>))}</tr>
        ))}
      </tbody>
    </table>
  );
}
function fit(ref: RefObject<HTMLTextAreaElement | null>) {
  const input = ref.current;
  if (!input || CSS.supports("field-sizing", "content")) return;
  input.style.height = "auto";
  input.style.height = input.scrollHeight + "px";
}
function DraftField({ block, ops }: Pick<Props, "block" | "ops">) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => fit(ref), [block.text]);
  function handle(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.nativeEvent.isComposing) return;
    const { selectionStart: a, selectionEnd: b } = e.currentTarget;
    if (e.key === "Escape") {
      e.preventDefault();
      ops.deselect();
    } else if (
      e.key === "Enter" &&
      !e.shiftKey &&
      (e.metaKey || e.ctrlKey || !["table", "formula", "figure"].includes(block.kind))
    ) {
      e.preventDefault();
      ops.split(block.id, a, b);
    } else if (
      e.key === "Backspace" &&
      a === 0 &&
      b === 0 &&
      block.kind === "text" &&
      !e.metaKey &&
      !e.ctrlKey &&
      !e.altKey
    ) {
      e.preventDefault();
      ops.back(block.id);
    }
  }
  return (
    <textarea
      ref={ref}
      aria-label={"编辑" + kinds[block.kind]}
      rows={1}
      maxLength={100000}
      value={block.text}
      onChange={(e) => ops.setText(block.id, e.target.value)}
      placeholder={
        block.kind === "figure"
          ? "输入图注"
          : block.kind === "table"
            ? "输入 Markdown 表格"
            : block.kind === "formula"
              ? "输入 LaTeX 公式"
              : "输入" + kinds[block.kind]
      }
      onKeyDown={handle}
    />
  );
}
/** 只为正在改的段落挂载输入框。保留其他段落的原生选择与复制。 */
export const DraftBlock = memo(function DraftBlock({
  block,
  file,
  active,
  label,
  ops,
  busy,
}: Props) {
  const image = block.kind === "figure" && block.origin;
  const divider = block.kind === "break";
  const field = active && !busy && !divider;
  return (
    <div
      className={s.block}
      data-block-id={block.id}
      data-kind={block.kind}
      data-level={block.level}
      data-current={active}
      tabIndex={busy || field ? -1 : 0}
      role="group"
      aria-label={kinds[block.kind]}
      onKeyDown={(e) => {
        if (!busy && (e.key === "Enter" || e.key === " ") && e.target === e.currentTarget) {
          e.preventDefault();
          ops.edit(block.id);
        }
      }}
      onClick={(e) => {
        if (busy || e.target instanceof HTMLTextAreaElement || !window.getSelection()?.isCollapsed)
          return;
        let caret: number | undefined;
        if (!field && !image && !divider && block.kind !== "table") {
          const point = document.caretPositionFromPoint?.(e.clientX, e.clientY);
          if (
            point?.offsetNode.parentElement?.hasAttribute("data-text") &&
            point.offsetNode.textContent === block.text
          )
            caret = point.offset;
        }
        ops.edit(block.id, caret);
      }}
    >
      {image && (
        <img
          alt={block.text || "第 " + image.page + " 页原图"}
          loading="lazy"
          src={figureUrl(file, image)}
        />
      )}
      {divider ? (
        <div className={s.pagebreak}>分页符</div>
      ) : (
        <div className={s.line}>
          {label && <span className={s.number}>{label}</span>}
          {block.kind === "list" && <span className={s.number}>• </span>}
          {field ? (
            <DraftField block={block} ops={ops} />
          ) : block.kind === "table" ? (
            <Table text={block.text} />
          ) : (
            <span data-text>
              {block.text || (!image && <span className={s.empty}>{kinds[block.kind]}</span>)}
            </span>
          )}
        </div>
      )}
    </div>
  );
});
