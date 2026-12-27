import { useMemo, useState } from "react";
import type { BlocksPayload } from "@/api";
import { Button } from "@/components/arc/button/button";
import { blank, example, excerpt, matchesExample, parseTable, passages } from "./model";
import type { Citation, Experiment, Passage, Plan } from "./model";
import styles from "./ExperimentDesk.module.css";

interface Props {
  doc: BlocksPayload;
  base: Experiment | null;
  pending: string;
  full: boolean;
  onSave: (source: Citation, plan: Plan, suggest: boolean) => void;
}

function initial(source: Experiment | null, choices: Passage[]) {
  const evidence = source?.snapshot.source;
  return (
    choices.find(
      (item) => item.block.id === evidence?.block_id && item.text.includes(evidence.quote),
    ) ??
    choices.find((item) => item.block.type === "text" && /\d/.test(item.text)) ??
    choices[0]
  );
}

function prepare(plan: Plan) {
  return {
    ...plan,
    expected: String(plan.expected ?? ""),
    tolerance: String(plan.tolerance),
    seed: String(plan.seed),
  };
}

export function PlanEditor({ doc, base, full, pending, onSave }: Props) {
  const choices = useMemo(() => passages(doc), [doc]);
  const [selected, setSelected] = useState(() => initial(base, choices));
  const [quote, setQuote] = useState(() =>
    base &&
    selected?.block.id === base.snapshot.source.block_id &&
    selected.text.includes(base.snapshot.source.quote)
      ? base.snapshot.source.quote
      : excerpt(selected?.text ?? ""),
  );
  const [query, setQuery] = useState("");
  const [fields, setFields] = useState(() => prepare(base?.snapshot.plan ?? blank));
  const [tableError, setTableError] = useState("");
  const sizeError = useMemo(() => {
    const bytes = new TextEncoder();
    if (bytes.encode(fields.input_json).length > 256 * 1024)
      return "输入数据超过 256 KiB，请缩小样本。";
    if (bytes.encode(fields.code).length > 32 * 1024) return "代码超过 32 KiB，请缩短后再保存。";
    if (fields.params_json.length > 8192) return "参数不可超过 8192 个字符。";
    return "";
  }, [fields.input_json, fields.params_json, fields.code]);
  const filtered = useMemo(() => {
    const needle = query.toLowerCase().trim();
    return needle
      ? choices.filter((item) => (item.location + " " + item.text).toLowerCase().includes(needle))
      : choices;
  }, [choices, query]);
  if (!selected) return <p className={styles.hint}>当前版本没有可引用的文本。请先补全正文。</p>;

  const choose = (item: Passage, term = query) => {
    setSelected(item);
    setQuote(excerpt(item.text, term));
  };
  const demo = () => {
    const match = choices.find((item) => matchesExample(item.text));
    if (match) choose(match, "0.261365");
    setFields(prepare(example));
    setTableError("");
    setQuery("");
  };
  const change = (patch: Partial<typeof fields>) => setFields({ ...fields, ...patch });
  const convert = () => {
    try {
      change({ input_json: parseTable(fields.input_json) });
      setTableError("");
    } catch (err) {
      setTableError(err instanceof Error ? err.message : "请检查列名与每一行数据。");
    }
  };
  const invalid = !quote.trim() || !selected.text.includes(quote);
  const save = (suggest: boolean) => {
    const source = { revision: doc.parse_revision, block_id: selected.block.id, quote };
    const plan = {
      ...fields,
      expected: fields.expected === "" ? null : Number(fields.expected),
      tolerance: Number(fields.tolerance),
      seed: Number(fields.seed),
    };
    onSave(source, plan, suggest);
  };
  return (
    <form
      className={styles.stack}
      onSubmit={(event) => {
        event.preventDefault();
        if (!invalid && !sizeError && filtered.length && fields.claim.trim() && !pending && !full)
          save(false);
      }}
    >
      <fieldset className={styles.stack} disabled={!!pending || full}>
        <div className={styles.line}>
          <h3>选择依据 · 版本 {doc.parse_revision}</h3>
          <Button type="button" size="sm" variant="secondary" onClick={demo}>
            填入公开示例
          </Button>
        </div>
        <div className={styles.selectRow}>
          <input
            type="search"
            aria-label="搜索原文"
            placeholder="搜索关键词或数值"
            value={query}
            onChange={(event) => {
              const value = event.currentTarget.value;
              setQuery(value);
              const found = choices.find((item) =>
                (item.location + " " + item.text)
                  .toLowerCase()
                  .includes(value.toLowerCase().trim()),
              );
              if (value.trim() && found) choose(found, value);
            }}
          />
          <select
            aria-label="选择原文段落"
            value={selected.block.id}
            onChange={(event) => {
              const item = choices.find((entry) => entry.block.id === event.currentTarget.value);
              if (item) choose(item);
            }}
          >
            {filtered.length === 0 && <option value="">没有匹配的段落</option>}
            {filtered.map(({ block, text, location }) => (
              <option key={block.id} value={block.id}>
                {location} · {text.slice(0, 84)}
              </option>
            ))}
          </select>
        </div>
        <label>
          原文摘录 · {selected.location}
          <textarea
            rows={3}
            value={quote}
            maxLength={4000}
            onChange={(event) => setQuote(event.currentTarget.value)}
          />
        </label>
        {invalid && <p className={styles.notice}>请保留本段中连续的一段原文。</p>}
        <label>
          要验证的定量主张
          <input
            required
            maxLength={600}
            placeholder="如，延迟平均下降 15%"
            value={fields.claim}
            onChange={(event) => change({ claim: event.currentTarget.value })}
          />
        </label>
        {fields.claim === example.claim && !matchesExample(quote) && (
          <p className={styles.notice}>
            此示例来自 ScholarAgent 的公开测量。当前摘录未包含这组数值，演示结果无法验证当前选文。
          </p>
        )}
        <div className={styles.line}>
          <p className={styles.hint}>
            模型仅收到选中的摘录与主张。草案保存后可修改，需你批准才会运行。
          </p>
          <Button
            type="button"
            size="sm"
            variant="secondary"
            loading={pending === "suggest"}
            disabled={invalid || !filtered.length}
            onClick={() => save(true)}
          >
            让模型起草
          </Button>
        </div>
        <h3 className={styles.divider}>判定方法</h3>
        <div className={styles.grid}>
          <label>
            验证范围
            <select
              value={fields.scope}
              onChange={(event) =>
                change({ scope: event.currentTarget.value === "sample" ? "sample" : "recalculate" })
              }
            >
              <option value="recalculate">指标复算</option>
              <option value="sample">小样本验证</option>
            </select>
          </label>
          <label>
            输出字段
            <input
              required
              value={fields.metric}
              maxLength={64}
              pattern="[A-Za-z_][A-Za-z0-9_]{0,63}"
              title="使用英文字母、数字或下划线，不能以数字开头"
              onChange={(event) => change({ metric: event.currentTarget.value })}
            />
          </label>
          <label>
            单位
            <input
              value={fields.unit}
              placeholder="如，ms"
              maxLength={32}
              onChange={(event) => change({ unit: event.currentTarget.value })}
            />
          </label>
          <label>
            对照值
            <input
              type="number"
              step="any"
              min="-1e100"
              max="1e100"
              placeholder="论文报告的数值"
              value={fields.expected}
              onChange={(event) => change({ expected: event.currentTarget.value })}
            />
          </label>
          <label>
            允许绝对误差{fields.unit === "%" ? "（百分点）" : ""}
            <input
              required
              type="number"
              step="any"
              min="0"
              max="1e100"
              value={fields.tolerance}
              onChange={(event) => change({ tolerance: event.currentTarget.value })}
            />
          </label>
          <label>
            随机种子
            <input
              required
              type="number"
              min="0"
              max="4294967295"
              value={fields.seed}
              onChange={(event) => change({ seed: event.currentTarget.value })}
            />
          </label>
        </div>
        <div className={styles.line}>
          <h3>实验数据与代码</h3>
          <Button type="button" variant="ghost" size="sm" onClick={convert}>
            将粘贴的表格转为 JSON
          </Button>
        </div>
        <label>
          输入数据
          <textarea
            className={styles.mono}
            rows={3}
            spellCheck={false}
            value={fields.input_json}
            placeholder="粘贴 JSON 对象、数组，或带列名的 CSV、制表符或 Markdown 表格"
            onChange={(event) => {
              change({ input_json: event.currentTarget.value });
              setTableError("");
            }}
          />
        </label>
        {tableError && (
          <p className={styles.notice} role="alert">
            {tableError}
          </p>
        )}
        <label>
          参数 · JSON 对象
          <textarea
            required
            className={styles.mono}
            rows={1}
            spellCheck={false}
            value={fields.params_json}
            onChange={(event) => change({ params_json: event.currentTarget.value })}
          />
        </label>
        <label>
          Python 代码
          <textarea
            className={styles.mono}
            rows={6}
            spellCheck={false}
            value={fields.code}
            placeholder={
              'import json\nvalues = DATA["input"]\nprint(json.dumps({"value": sum(values) / len(values)}))'
            }
            onChange={(event) => change({ code: event.currentTarget.value })}
          />
        </label>
        <p className={styles.hint}>
          从 DATA["input"]、DATA["params"] 和 DATA["seed"] 读取数据、参数与种子。只打印一个 JSON
          对象，唯一字段 {fields.metric || "value"} 必须是有限数值。输入合计上限 256 KiB，代码上限
          32 KiB。请勿粘贴密钥或口令。
        </p>
        <label>
          还缺哪些材料
          <textarea
            rows={2}
            value={fields.missing}
            maxLength={800}
            placeholder="填写后只保存材料清单。补齐再清空本栏即可审阅。"
            onChange={(event) => change({ missing: event.currentTarget.value })}
          />
        </label>
        {sizeError && (
          <p role="alert" className={styles.notice}>
            {sizeError}
          </p>
        )}
        <div className={styles.line}>
          <p className={styles.hint}>保存后可逐项核对，暂不运行。</p>
          <Button
            type="submit"
            loading={pending === "save"}
            disabled={invalid || !filtered.length || !fields.claim.trim() || !!sizeError}
          >
            保存并审阅
          </Button>
        </div>
      </fieldset>
    </form>
  );
}
