import { comparisonIssue, differenceUnit, figure } from "./figures.ts";
import { example, matchesExample, stateNames, type Experiment } from "./model.ts";

type Field = string | number | null | undefined;

/** 记录中的文字只进入文本节点。即使是文件名、JSON、日志，也不解释成标记或链接。 */
function text(value: Field) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function row(label: string, value: Field) {
  return `<div><dt>${text(label)}</dt><dd>${text(value ?? "未记录")}</dd></div>`;
}

function listing(label: string, value: string, fallback = "未提供") {
  return `<h3>${text(label)}</h3><pre><code>${text(value || fallback)}</code></pre>`;
}

function metric(label: string, value: number | null, unit: string) {
  const shown = figure(value, unit);
  return `<div><dt>${text(label)}</dt><dd>${shown.rounded ? "≈ " : ""}${text(shown.number)}<small>${text(shown.unit)}</small></dd></div>`;
}

/** 不以页面舍入数字重判，也不从日志文字猜测通过与否。 */
function assessment(record: Experiment) {
  const { state, result, stale } = record;
  const { plan } = record.snapshot;
  const final = state === "passed" || state === "mismatch";
  const issue = comparisonIssue(record);
  const comparable = final && !issue && result;
  const status = final && !comparable ? "记录不完整，未判定" : stateNames[state];
  const tone = stale
    ? "warn"
    : comparable && state === "passed"
      ? "pass"
      : state === "review" || state === "running"
        ? "pending"
        : "warn";
  const note =
    state === "review"
      ? "方案尚未批准，未运行。"
      : state === "missing"
        ? "材料不齐，未运行。"
        : state === "running"
          ? "导出时仍在运行。本页不会自动更新。"
          : final && !comparable
            ? `原记录为「${stateNames[state]}」。${issue}，无法复核这一结论。`
            : result?.reason || "未取得可比较的数值。";
  const unit = differenceUnit(plan.unit);
  const measured = comparable ? result.measured : null;
  const delta = comparable ? result.difference : null;
  const abs = delta == null ? null : Math.abs(delta);
  const raw = [
    plan.expected != null ? "对照值 " + plan.expected + " " + plan.unit : null,
    measured != null ? "输出值 " + measured + " " + plan.unit : null,
    delta != null ? "差值（输出 − 对照）" + (delta > 0 ? "+" : "") + delta + " " + unit : null,
    "容许误差 " + plan.tolerance + " " + unit,
  ]
    .filter((item) => item !== null)
    .map((item) => item.trim())
    .join(" · ");
  const staleNote = stale
    ? '<p class="warning">原文版本已变化或无法核实。以下仅保留历史记录，重新运行前须重选原文并重新审阅。</p>'
    : "";
  return `<section class="outcome ${tone}" aria-label="核查结果">
    <div class="verdict"><strong>${stale ? "历史记录 · " : ""}${text(status)}</strong><span>${text(note)}</span></div>
    ${staleNote}
    ${state === "missing" && result?.reason ? `<p>${text(result.reason)}</p>` : ""}
    ${plan.missing && !result?.reason.includes(plan.missing) ? `<p>材料缺口 · ${text(plan.missing)}</p>` : ""}
    ${result?.truncated ? '<p class="warning">输出已截断，无法用于数值判定。</p>' : ""}
    <dl class="metrics">
      ${metric("预设对照值", plan.expected, plan.unit)}
      ${metric("代码输出值", measured, plan.unit)}
      ${metric("绝对误差", abs, unit)}
      ${metric("容许误差", plan.tolerance, unit)}
    </dl>
    <p class="rule">判据 · <code>${text(plan.metric)}</code> 的输出值与预设对照值之差的绝对值不超过容许误差。${plan.expected == null ? "对照值尚未提供。" : ""}${unit === "个百分点" ? "百分数之差用百分点表示。" : ""}</p>
    <p class="exact">完整数值 · ${text(raw)}</p>
  </section>`;
}

function evidence(record: Experiment) {
  const { source, plan, limit_note } = record.snapshot;
  const demo = plan.claim === example.claim && !matchesExample(source.quote);
  return `<section>
    <h2><span>01</span>选文与适用范围</h2>
    <p class="source">${text(source.file_name)} · 版本 ${text(source.revision)} · ${text(source.location)}${source.section ? " · " + text(source.section) : ""}</p>
    <blockquote>${text(source.quote)}</blockquote>
    ${demo ? '<p class="warning">选文未包含公开示例的两项延迟数据。这里仅演示计算方法，不能据此验证所选文献。</p>' : ""}
    <p class="note">${text(limit_note)}</p>
  </section>`;
}

function execution(record: Experiment) {
  const { result, snapshot, state } = record;
  const notRun = state === "missing" || state === "review";
  const executionInfo = notRun
    ? "未运行"
    : state === "running"
      ? "运行中，尚无最终输出"
      : [
          result?.backend ?? "未记录执行后端",
          result?.duration_ms != null ? result.duration_ms + " 毫秒" : "未记录耗时",
          result?.exit_code != null ? "退出码 " + result.exit_code : "未记录退出码",
        ].join(" · ");
  return `<section>
    <h2><span>02</span>运行环境与输出</h2>
    <dl class="rows">
      ${row("预设环境", `${snapshot.image} · 限时 ${snapshot.timeout_seconds} 秒 · 离线容器，无挂载，不安装依赖`)}
      ${row("执行情况", executionInfo)}
      ${!notRun ? row("实际镜像 ID", result?.image_id) : ""}
    </dl>
    ${result?.error ? listing("执行错误", result.error) : ""}
    ${result?.stderr ? listing("标准错误", result.stderr) : ""}
    ${!notRun && state !== "running" ? listing("标准输出", result?.stdout ?? "", "无输出记录") : ""}
  </section>`;
}

function materials(record: Experiment) {
  const { snapshot, approved_at } = record;
  const { plan, source, base_id } = snapshot;
  return `<section class="materials">
    <h2><span>03</span>复核材料</h2>
    <p>随机种子 <code>${text(plan.seed)}</code>，通过 <code>DATA[&quot;seed&quot;]</code> 提供给程序。代码仅供阅读，不会在本页执行。</p>
    ${listing('输入数据 · DATA["input"]', plan.input_json)}
    ${listing('参数 · DATA["params"]', plan.params_json)}
    ${listing("Python 代码", plan.code)}
  </section>
  <section>
    <h2><span>04</span>记录与指纹</h2>
    <dl class="rows">
      ${row("记录编号", record.id)}
      ${base_id ? row("基于记录", base_id) : ""}
      ${row("方案起草", snapshot.model ? "模型辅助起草" : "手工方案")}
      ${row("创建时间", record.created_at)}
      ${row("批准时间", approved_at ?? "未批准")}
      ${row("更新时间", record.updated_at)}
      ${row("原文定位", `${source.engine} · ${source.block_id}`)}
      ${row("原文指纹", source.file_hash)}
      ${row("方案指纹", record.fingerprint)}
    </dl>
    <p class="note">复查时请逐项比对原文、输入、参数、代码、种子和实际镜像 ID。单份记录无法证明多次运行一致。重新运行须在原应用中核对材料并再次批准。</p>
  </section>`;
}

/** 只取这一份快照与运行结果中列出的字段，不读取本机偏好、配置或其他实验。 */
export function buildReport(record: Experiment): string {
  const { plan } = record.snapshot;
  const scope = plan.scope === "sample" ? "小样本验证" : "指标复算";
  return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>实验核查单 · ${text(record.id)}</title>
<style>${styles}</style>
</head>
<body>
<main>
  <header><div><b>QuillAgent</b> 实验核查单</div><code>${text(record.id)}</code></header>
  <p class="scope">${scope} / ${text(record.updated_at.slice(0, 10))}</p>
  <h1>${text(plan.claim)}</h1>
  ${assessment(record)}
  ${evidence(record)}
  ${execution(record)}
  ${materials(record)}
  <footer>QuillAgent · 实验核查单 · 包含原文摘录、输入数据和日志，转发前请检查敏感内容。</footer>
</main>
</body>
</html>
`;
}

export function downloadReport(record: Experiment): void {
  const blob = new Blob([buildReport(record)], { type: "text/html;charset=utf-8" });
  const link = document.createElement("a");
  const url = URL.createObjectURL(blob);
  try {
    link.href = url;
    const id = record.id.replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 64);
    link.download = `experiment-${id || "report"}.html`;
    link.click();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

const styles = `
* { box-sizing: border-box; }
html { background: #eef1f2; color: #172d37; font: 15px/1.75 system-ui, "PingFang SC", "Microsoft YaHei", sans-serif; }
body, p, dl, dd, pre, blockquote { margin: 0; }
main { max-width: 940px; margin: 32px auto; padding: 44px clamp(24px, 6vw, 68px); background: #fff; overflow-wrap: anywhere; }
header, .verdict { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 5px 16px; }
header { padding-bottom: 14px; border-bottom: 2px solid #183c4d; }
header b { margin-right: 14px; font: bold 23px Georgia, serif; letter-spacing: -.5px; }
header code, .scope, .source, .note, h3, .rule, footer { font-size: 13px; color: #49606b; }
.scope { margin-top: 28px; font-weight: 650; letter-spacing: .06em; }
h1 { font: bold clamp(24px, 3.6vw, 34px)/1.45 "Songti SC", "Noto Serif CJK SC", serif; margin: 6px 0 24px; }
h2 { margin: 34px 0 14px; font-size: 18px; letter-spacing: .025em; }
h2 span { color: #437774; margin-right: 12px; font: 18px Georgia, serif; }
h3 { margin: 14px 0 6px; font-weight: 600; }
code, pre, .rows dd, .exact { font-family: ui-monospace, "SFMono-Regular", Consolas, monospace; font-size: 13px; }
pre { padding: 12px 16px; border-left: 2px solid #aec1ca; background: #f5f7f8; white-space: pre-wrap; tab-size: 4; line-height: 1.6; }
.outcome { border-block: 1px solid #c3d1d6; padding-bottom: 16px; }
.pass { --ink: #0c6050; --wash: #eaf5f1; }
.warn { --ink: #914314; --wash: #fcf2e7; }
.pending { --ink: #325679; --wash: #eef3fa; }
.verdict { padding: 10px 15px; background: var(--wash); color: var(--ink); border-left: 4px solid; font-size: 14px; }
.verdict strong { font-size: 17px; }
.metrics { display: grid; grid-template-columns: repeat(4,minmax(0,1fr)); gap: 16px; margin: 20px 0 12px; }
dt { color: #49606b; font-size: 13px; }
.metrics dd { font-weight: 600; font-size: clamp(18px, 2.55vw, 23px); line-height: 1.6; font-variant-numeric: tabular-nums; }
small { display: inline-block; margin-left: 4px; font-size: 13px; font-weight: 450; }
.exact { margin-top: 6px; font-size: 12px; color: #435966; }
.warning { color: #8f4216; font-weight: 600; margin: 10px 0; }
blockquote { margin: 12px 0; border-left: 3px solid #618588; padding-left: 18px; white-space: pre-wrap; font-size: 16px; }
.rows > div { display: grid; grid-template-columns: 8em minmax(0,1fr); gap: 12px; padding: 5px 0; border-bottom: 1px solid #e0e6e8; }
.rows + p { margin-top: 16px; }
footer { margin-top: 32px; padding-top: 14px; border-top: 1px solid #bfccd2; font-size: 12px; }
@media screen and (max-width: 680px) {
  main { padding: 22px 18px; margin: 0; }
  .metrics { grid-template-columns: repeat(2,minmax(0,1fr)); }
  .rows > div { grid-template-columns: 6em minmax(0,1fr); }
}
@page { size: A4; margin: 15mm; }
@media print {
  html { background: white; font-size: 10pt; }
  main { margin: 0; padding: 0; max-width: none; }
  header, h1, h2, h3, .source { break-after: avoid; }
  .metrics, .verdict, .rows > div { break-inside: avoid; }
  .scope, h2 { margin-top: 16px; }
  h1 { font-size: 19pt; margin-bottom: 14px; }
  h2 { margin-bottom: 8px; font-size: 13pt; }
  h3 { margin-top: 9px; }
  .metrics dd { font-size: 14pt; }
  .metrics { margin: 10px 0; }
  .verdict { padding-block: 4px; }
  .rows > div { padding-block: 3px; }
  pre, code, .rows dd { font-size: 9pt; }
  pre { padding: 5px 10px; }
  .materials { break-before: page; }
  .materials h2 { margin-top: 0; }
  footer { margin-top: 16px; }
}
`;
