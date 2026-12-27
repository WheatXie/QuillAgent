import { useEffect, useState } from "react";
import { BookOpen, RotateCcw, FileDiff } from "lucide-react";
import { Popup, Option } from "./Tools";
import { alter } from "./manuscript";
import { changes, compared } from "./origin";
import { oldContent, type Working } from "./document";
import type { Draft, Paragraph } from "./protocol";
import s from "./OriginCompare.module.css";

function Difference({ first, current }: { first: string; current: string }) {
  const d = changes(first, current);
  return (
    <div className={s.lines}>
      <p>导入时</p>
      <div>
        {d.prefix}
        <del>{d.before}</del>
        {d.suffix}
      </div>
      <p>编辑稿</p>
      <div>
        {d.prefix}
        <ins>{d.after}</ins>
        {d.suffix}
      </div>
    </div>
  );
}

export function OriginCompare({
  working,
  selected,
  show,
  disabled,
}: {
  working: Working<Draft>;
  selected?: Paragraph;
  show: () => void;
  disabled: boolean;
}) {
  const { doc, path } = working;
  const [initial, setInitial] = useState<Map<string, Paragraph> | null>(null);
  const [failed, setFailed] = useState(false);
  const ready = !!working.state.doc;
  const hasSource = !!selected?.origin;
  useEffect(() => {
    if (!ready || initial || !hasSource) return;
    let stopped = false;
    async function load() {
      const snap = doc.get();
      if (!snap.doc) return;
      // 版本一未修改时一直只读；若已开始输入，等到这次保存结束再取首版。
      const saved = snap.doc.version === 1 && snap.phase !== "ready" ? await doc.flush() : snap.doc;
      if (!saved) throw Error();
      const first = saved.version === 1 ? saved.content : await oldContent(path, 1);
      if (!stopped && first.kind === "draft")
        setInitial(new Map(first.blocks.map((b) => [b.id, b])));
    }
    load().catch(() => {
      if (!stopped) setFailed(true);
    });
    return () => {
      stopped = true;
    };
  }, [doc, path, ready, hasSource, initial]);
  if (!selected || !selected.origin) return null;
  const { label, original } = initial
    ? compared(initial, selected, working.state.doc?.content.blocks)
    : { label: "", original: null };
  const modified = label === "已改写" && original;
  const page = selected.origin.page;
  return (
    <Popup
      label="对照导入稿"
      disabled={disabled}
      trigger={
        <>
          <FileDiff />
          <span className={s.source} data-edited={!!modified}>
            {label || "对照"}
          </span>
        </>
      }
    >
      <section className={s.compare}>
        <strong>
          第 {page} 页 · {label || "段落出处"}
        </strong>
        {modified ? (
          <Difference first={original.text} current={selected.text} />
        ) : (
          <p>
            {original
              ? "文字与导入时一致。核对引用请查看原页。"
              : initial
                ? "段落经过拆分或重组，请按原页核对。"
                : failed
                  ? "暂时读不到首版，仍可查阅原页。"
                  : "正在读取首版…"}
          </p>
        )}
        {!selected.origin.box && <p>这段只保留了原页页码，无法定位到具体行。</p>}
        <Option onClick={show}>
          <BookOpen />
          回到 PDF 第 {page} 页
        </Option>
        {modified && selected.kind !== "figure" && selected.kind !== "break" && (
          <Option onClick={() => doc.update((d) => alter(d, selected.id, { text: original.text }))}>
            <RotateCcw />
            恢复这段文字
          </Option>
        )}
      </section>
    </Popup>
  );
}
