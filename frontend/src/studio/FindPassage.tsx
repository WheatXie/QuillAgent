import { useState, useEffect, useRef } from "react";
import { ArrowDownLeft, Search } from "lucide-react";
import { find, type Working } from "./document";
import type { Matches, SearchMode, Draft } from "./protocol";
import { Popup, Option } from "./Tools";
import s from "./FindPassage.module.css";

const modes: Record<SearchMode, string> = {
  auto: "精确优先",
  literal: "精确",
  keywords: "关键词",
  semantic: "语义",
};
export function FindPassage({
  working,
  jump,
}: {
  working: Working<Draft>;
  jump: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<SearchMode>("auto");
  const [results, setResults] = useState<Matches | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), []);
  function reset() {
    current.current?.abort();
    setBusy(false);
    setError("");
    setResults(null);
  }
  async function search() {
    if (!query.trim() || busy) return;
    const controller = new AbortController();
    current.current = controller;
    setBusy(true);
    setResults(null);
    setError("");
    try {
      const saved = await working.doc.flush();
      if (!saved) throw Error("先处理稿件的保存问题");
      const response = await find(
        saved.file_id,
        saved.version,
        query.trim(),
        mode,
        controller.signal,
      );
      if (!controller.signal.aborted) setResults(response);
    } catch (e) {
      if (!controller.signal.aborted)
        setError(e instanceof Error ? e.message : "搜索遇到问题，请重试");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  const outdated =
    results && (results.version !== working.state.doc?.version || working.doc.changed());
  return (
    <Popup
      label="查找稿件"
      trigger={<Search />}
      disabled={!working.state.doc}
      align="end"
      onOpenChange={(open) => {
        if (!open) reset();
      }}
    >
      <div className={s.card}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void search();
          }}
        >
          <input
            value={query}
            onChange={(e) => {
              reset();
              setQuery(e.target.value);
            }}
            placeholder="在编辑稿里查找"
            aria-label="查找段落"
            maxLength={500}
          />
          <button aria-label="查找" disabled={busy || !query.trim()}>
            <ArrowDownLeft size={16} />
          </button>
        </form>
        <div className={s.row}>
          {(Object.keys(modes) as SearchMode[]).map((v) => (
            <button
              key={v}
              onClick={() => {
                reset();
                setMode(v);
              }}
              aria-pressed={mode === v}
            >
              {modes[v]}
            </button>
          ))}
        </div>
        <p role="status">
          {busy
            ? "正在查找…"
            : error
              ? error
              : outdated
                ? "稿件有变化，请重新查找"
                : results
                  ? (results.hits.length
                      ? "找到 " + results.hits.length + " 段"
                      : "没有匹配的段落") +
                    (mode === "semantic"
                      ? " · 新算 " + results.embedded + " 段，复用 " + results.reused + " 段"
                      : "")
                  : mode === "semantic"
                    ? "查询与缺少向量的段落会发送给已配置的嵌入模型。"
                    : mode === "auto"
                      ? "先找原句，找不到时再按关键词匹配。"
                      : "只查当前稿件，使用本地计算。"}
        </p>
        {!outdated &&
          results?.hits.map((hit) => (
            <Option key={hit.block_id} onClick={() => jump(hit.block_id)}>
              <span>
                <small>{modes[hit.match]}</small>
                {hit.excerpt}
              </span>
            </Option>
          ))}
      </div>
    </Popup>
  );
}
