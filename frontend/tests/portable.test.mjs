import assert from "node:assert/strict";
import { resolveObjectURL } from "node:buffer";
import test from "node:test";
import { example, stateNames } from "../src/experiments/model.ts";
import { buildReport, downloadReport } from "../src/experiments/portable.ts";

function sample() {
  return {
    id: "run-a",
    state: "passed",
    stale: false,
    revision: 7,
    created_at: "2026-05-07T05:15:00+00:00",
    updated_at: "2026-05-07T05:17:03+00:00",
    approved_at: "2026-05-07T05:17:02+00:00",
    fingerprint: "52".repeat(32),
    claim: example.claim,
    snapshot: {
      source: {
        revision: 7,
        block_id: "md_3_aa",
        quote: "测量值是 0.261365 和 0.322235 毫秒。",
        file_id: "paper",
        file_name: "观测.md",
        file_hash: "d3".repeat(32),
        location: "第 3 段",
        section: "计时",
        engine: "markdown",
      },
      plan: { ...example },
      model: null,
      base_id: "run-previous",
      image: "python:3.13-slim",
      timeout_seconds: 30,
      limit_note: "仅限指标复算，未复测硬件。",
    },
    result: {
      reason: "绝对误差在允许范围内",
      measured: 23.289269795114098,
      difference: -0.000730204885902,
      duration_ms: 98,
      exit_code: 0,
      image_id: "sha256:" + "12".repeat(32),
      backend: "docker",
      stdout: '{"increase_pct":23.289269795114098}\n',
      stderr: "",
      truncated: false,
      error: null,
    },
  };
}

test("独立中文核查单明确对照、实测、绝对误差、方向和预设阈值，保存足够的复查依据", () => {
  const record = sample();
  const html = buildReport(record);
  assert.equal(buildReport(sample()), html);
  assert.match(html, /^<!doctype html>\n<html lang="zh-CN">/);
  assert.match(html, /@page.*A4/);
  assert.match(html, /@media print/);
  assert.match(html, /white-space:\s*pre-wrap/);
  assert.match(html, /<strong>符合判据<\/strong>/);
  assert.match(html, /预设对照值<\/dt><dd>23.29<small>%/);
  assert.match(html, /代码输出值<\/dt><dd>≈ 23.28927/);
  assert.match(html, /绝对误差<\/dt><dd>≈ 0.0007302<small>个百分点/);
  assert.match(html, /容许误差<\/dt><dd>0.01<small>个百分点/);
  assert.match(html, /差值（输出 − 对照）-0.000730204885902 个百分点/);
  assert.match(html, /&quot;increase_pct&quot;:23.289269795114098/);
  for (const expected of [
    record.snapshot.source.file_hash,
    record.snapshot.source.quote,
    record.snapshot.limit_note,
    record.snapshot.image,
    record.snapshot.base_id,
    record.fingerprint,
    record.approved_at,
    record.result.image_id,
    "第 3 段",
    "版本 7",
    "md_3_aa",
    "退出码 0",
    "20260717",
    "heads_8_ms",
    "scale",
    "import json",
    "单份记录无法证明多次运行一致",
  ])
    assert.ok(html.includes(expected), expected);
  assert.doesNotMatch(html, /仅演示计算方法/);
});

test("旧版与选文不符的示例只保留历史判定和方法演示", () => {
  const record = sample();
  record.stale = true;
  record.snapshot.source.quote = "本段只报告硬件设置。";
  const html = buildReport(record);
  assert.match(html, /历史记录 · 符合判据/);
  assert.match(html, /须重选原文并重新审阅/);
  assert.match(html, /仅演示计算方法/);
  assert.doesNotMatch(html, /class="outcome pass"/);
});

test("待审、缺材、运行中都没有可比较数值，零阈值不消失", () => {
  for (const state of ["review", "missing", "running"]) {
    const record = sample();
    record.state = state;
    record.snapshot.plan.tolerance = 0;
    if (state !== "running") record.approved_at = null;
    record.result = null;
    if (state === "missing") {
      record.snapshot.plan.expected = null;
      record.snapshot.plan.missing = "未取得测量数据";
      record.result = { reason: "未取得测量数据。缺少对照值" };
    }
    const html = buildReport(record);
    assert.ok(html.includes(stateNames[state]));
    assert.match(html, /代码输出值<\/dt><dd>—/);
    assert.match(html, /容许误差<\/dt><dd>0<small>个百分点/);
    assert.doesNotMatch(html, /<strong>符合判据|<h3>标准输出|退出码 0/);
    if (state === "running") assert.match(html, /本页不会自动更新/);
    else assert.match(html, /未运行.*[\s\S]*未批准/);
    if (state === "missing") assert.match(html, /未取得测量数据。缺少对照值/);
  }
});

test("展示层不能把同样舍入为 1 的负对照改判为通过", () => {
  const record = sample();
  record.state = "mismatch";
  Object.assign(record.snapshot.plan, { scope: "sample", expected: 1, tolerance: 0, unit: "" });
  Object.assign(record.result, {
    measured: 1.00000000001,
    difference: 1e-11,
    reason: "超过阈值",
    stdout: '{"value":1.00000000001}',
  });
  const html = buildReport(record);
  assert.match(html, /小样本验证/);
  assert.match(html, /<strong>超出误差/);
  assert.match(html, /≈ 1<small>/);
  assert.match(html, /输出值 1.00000000001/);
  assert.match(html, /差值（输出 − 对照）\+1e-11/);
});

test("失败、超时、中断、手动停止和无效输出都保留原因，不以 stdout 自述为判定", () => {
  for (const state of ["failed", "timeout", "interrupted", "cancelled", "invalid"]) {
    const record = sample();
    record.state = state;
    Object.assign(record.result, {
      reason: "本次没有判定结果",
      error: "容器不可用",
      stderr: "异常详情",
      stdout: '{"passed":true}',
      truncated: state === "invalid",
      exit_code: 1,
    });
    const html = buildReport(record);
    assert.ok(html.includes(stateNames[state]));
    assert.match(html, /本次没有判定结果/);
    assert.match(html, /容器不可用/);
    assert.match(html, /异常详情/);
    assert.match(html, /代码输出值<\/dt><dd>—/);
    if (state === "invalid") assert.match(html, /输出已截断/);
  }
});

test("批准缺失、输出截断、非容器执行或无结果不能展示为已通过", () => {
  for (const edit of [{ truncated: true }, { backend: "local" }, { measured: null }, null]) {
    const record = sample();
    if (edit) Object.assign(record.result, edit);
    else record.approved_at = null;
    assert.match(buildReport(record), /记录不完整，未判定/);
  }
});

test("标题、原文、代码、输入、日志和指纹仅作为文本，不带入相邻配置", () => {
  const record = sample();
  const hostile =
    '</title></style></pre><script>x()</script><img src="https://example.invalid/"> & \'';
  const secret = "PRIVATE-CONFIG-MARKER";
  record.id = record.fingerprint = hostile;
  record.settings = { key: secret };
  record.snapshot.model = secret;
  record.snapshot.other_records = [secret];
  Object.assign(record.snapshot.source, { quote: hostile, file_name: hostile, file_hash: hostile });
  Object.assign(record.snapshot.plan, {
    code: hostile,
    input_json: hostile,
    claim: hostile,
    unit: hostile,
  });
  Object.assign(record.result, {
    stderr: hostile,
    stdout: hostile,
    error: hostile,
    provider: secret,
  });
  const html = buildReport(record);
  assert.ok(!html.includes(secret));
  assert.match(html, /模型辅助起草/);
  assert.match(html, /default-src 'none'/);
  assert.match(html, /base-uri 'none'/);
  assert.doesNotMatch(html, /<(?:script|img|svg|iframe|form|a|link|object|base)\b|@import|url\(/i);
  assert.ok(html.split("&lt;script&gt;x()&lt;/script&gt;").length > 10);
  assert.match(html, /&quot;&gt; &amp; &#39;/);
});

test("下载以单份 UTF-8 HTML 给出，文件名限定安全字符，点击后收回临时地址", async (t) => {
  const record = sample();
  record.id = "../../run:a";
  let link;
  let cleanup;
  let blob;
  globalThis.document = {
    createElement(tag) {
      assert.equal(tag, "a");
      link = {
        click() {
          blob = resolveObjectURL(this.href);
        },
      };
      return link;
    },
  };
  t.after(() => {
    delete globalThis.document;
  });
  t.mock.method(globalThis, "setTimeout", (fn) => {
    cleanup = fn;
  });
  downloadReport(record);
  assert.equal(blob.type, "text/html;charset=utf-8");
  assert.equal(await blob.text(), buildReport(record));
  assert.equal(link.download, "experiment-runa.html");
  cleanup();
  assert.equal(resolveObjectURL(link.href), undefined);
});
