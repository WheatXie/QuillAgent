import { useState } from "react";
import { Settings2, Check, Type, AlignJustify } from "lucide-react";
import { Popup } from "./Tools";
import { templates, preset } from "./manuscript";
import type { Layout } from "./protocol";
import s from "./Typeset.module.css";

function Metric({
  name,
  label,
  value,
  min,
  max,
  step = 1,
  unit,
  apply,
}: {
  name: string;
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  unit: string;
  apply: (n: number) => void;
}) {
  const [raw, setRaw] = useState<string | null>(null);
  return (
    <label>
      <span>{label}</span>
      <span className={s.metric}>
        <input
          name={name}
          type="number"
          min={min}
          max={max}
          step={step}
          value={raw ?? value}
          onChange={(e) => {
            const v = e.target.valueAsNumber;
            setRaw(e.target.value);
            if (Number.isFinite(v) && v >= min && v <= max) apply(v);
          }}
          onBlur={() => setRaw(null)}
          onKeyDown={(e) => {
            if (e.key === "Enter") e.currentTarget.blur();
          }}
        />
        <small>{unit}</small>
      </span>
    </label>
  );
}
export function Typeset({
  layout: l,
  disabled,
  update,
}: {
  layout: Layout;
  disabled: boolean;
  update: (next: Layout, group?: string) => void;
}) {
  function metric(
    name: { [K in keyof Layout]: Layout[K] extends number ? K : never }[keyof Layout],
    label: string,
    min: number,
    max: number,
    unit = "mm",
    step = 1,
  ) {
    return (
      <Metric
        key={name}
        name={name}
        label={label}
        value={l[name]}
        min={min}
        max={max}
        step={step}
        unit={unit}
        apply={(v) => update({ ...l, [name]: v }, name)}
      />
    );
  }
  return (
    <Popup
      label="论文版式"
      trigger={
        <>
          <Settings2 />
          <span className={s.name}>版式</span>
        </>
      }
      disabled={disabled}
      align="end"
    >
      <div className={s.form}>
        <h4>论文版式</h4>
        <div className={s.presets}>
          {(Object.keys(templates) as Layout["preset"][]).map((p) => (
            <button key={p} aria-pressed={p === l.preset} onClick={() => update(preset(p, l))}>
              <span className={s.preview} data-preset={p} aria-hidden="true">
                <i />
                <i />
                <i />
                <i />
                <i />
              </span>
              {templates[p]}
              {p === l.preset && <Check size={13} />}
            </button>
          ))}
        </div>
        <h5>
          <Type />
          文字
        </h5>
        <div className={s.grid}>
          <label>
            字体
            <select
              value={l.font}
              onChange={(e) => update({ ...l, font: e.target.value as Layout["font"] })}
            >
              <option value="serif">衬线</option>
              <option value="sans">无衬线</option>
              <option value="kai">楷体</option>
            </select>
          </label>
          {metric("size", "字号", 8, 22, "pt", 0.5)}
          {metric("line_height", "行距", 1, 3, "倍", 0.05)}
          {metric("spacing", "字距", -0.04, 0.3, "em", 0.01)}
          {metric("paragraph_gap", "段后", 0, 15)}
          {metric("indent", "缩进", 0, 4, "字", 0.5)}
        </div>
        <h5>
          <AlignJustify />
          纸张与页边距{" "}
          <select
            aria-label="纸张"
            value={l.paper}
            onChange={(e) => update({ ...l, paper: e.target.value as Layout["paper"] })}
          >
            <option>A4</option>
            <option>Letter</option>
          </select>
        </h5>
        <div className={s.grid}>
          {metric("top", "上", 12, 50)}
          {metric("bottom", "下", 12, 50)}
          {metric("left", "左", 10, 50)}
          {metric("right", "右", 10, 50)}
        </div>
        <div className={s.marginals}>
          {(["header", "footer"] as const).map((name, i) => (
            <label key={name}>
              {i ? "页脚" : "页眉"}
              <input
                maxLength={96}
                placeholder="留空隐藏"
                value={l[name]}
                onChange={(e) => update({ ...l, [name]: e.target.value }, name)}
              />
            </label>
          ))}
        </div>
        <div className={s.grid}>
          <label>
            页码
            <input
              type="checkbox"
              checked={l.numbering}
              onChange={(e) => update({ ...l, numbering: e.target.checked })}
            />
          </label>
          <label>
            标题自动编号
            <input
              type="checkbox"
              checked={l.heading_numbers}
              onChange={(e) => update({ ...l, heading_numbers: e.target.checked })}
            />
          </label>
        </div>
        <p>编辑时连续排版。导出 PDF 时分页，楷体和自定义字距建议用 HTML 打印。</p>
      </div>
    </Popup>
  );
}
