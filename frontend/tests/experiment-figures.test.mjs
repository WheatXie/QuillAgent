import assert from "node:assert/strict";
import test from "node:test";
import {
  comparisonIssue,
  displayNumber,
  differenceUnit,
  figure,
} from "../src/experiments/figures.ts";

test("实机示例短摘要保留符号、百分点和未修改的原始值", () => {
  assert.deepEqual(figure(23.29, "%"), {
    number: "23.29",
    unit: "%",
    raw: "23.29",
    rounded: false,
  });
  assert.deepEqual(figure(23.289269795114098, "%"), {
    number: "23.28927",
    unit: "%",
    raw: "23.289269795114098",
    rounded: true,
  });
  assert.deepEqual(figure(-0.000730204885902, differenceUnit("%"), true), {
    number: "−0.0007302",
    unit: "个百分点",
    raw: "-0.000730204885902",
    rounded: true,
  });
});

test("百分数和差值分别标单位，不额外乘以 100", () => {
  for (const unit of ["%", " ％ ", "% "]) assert.equal(differenceUnit(unit), "个百分点");
  for (const unit of ["ms", "fps", "个百分点", ""]) assert.equal(differenceUnit(unit), unit);
  assert.equal(figure(0.4, differenceUnit("%"), true).number, "+0.4");
  assert.equal(figure(0, "ms", true).number, "0");
  assert.equal(displayNumber(-0, true), "0");
});

test("小于普通显示精度的非零差值不显示为零，量级极大时不溢出", () => {
  for (const value of [1e-100, -1.7e-11, 2.28e-5, 3.7e7, -1e100, Number.MIN_VALUE]) {
    const shown = figure(value, "s", true);
    assert.match(shown.number, /^[+−][1-9](?:\.\d+)?e[+-]\d+$/);
    assert.equal(shown.raw, String(value));
    assert.equal(shown.number.length <= 12, true);
  }
  assert.equal(displayNumber(1e-4), "0.0001");
  assert.doesNotThrow(() => displayNumber(9999999.999999998));
});

test("看似相同的摘要不能隐去临界差异或重算判据", () => {
  const tolerance = 0.01;
  const over = figure(0.010000000000000002, "s");
  assert.equal(over.number, displayNumber(tolerance));
  assert.equal(over.rounded, true);
  assert.ok(Number(over.raw) > tolerance);
  assert.equal(figure(tolerance, "s").rounded, false);
});

test("未取得数值时保留缺失状态，不带伪单位", () => {
  assert.deepEqual(figure(null, "ms", true), { number: "—", raw: "—", unit: "", rounded: false });
  assert.equal(displayNumber(Infinity), "—");
  assert.equal(displayNumber(NaN), "—");
});

test("历史结论若缺运行凭证则解释不能复核，其他状态始终沿用原始含义", () => {
  const result = {
    backend: "docker",
    measured: 0,
    difference: 0,
    exit_code: 0,
    error: null,
    truncated: false,
  };
  const original = {
    state: "passed",
    approved_at: "2026-01-01",
    result,
    snapshot: { plan: { expected: 0 } },
  };
  assert.equal(comparisonIssue(original), "");
  assert.equal(comparisonIssue({ ...original, state: "mismatch" }), "");
  for (const state of [
    "review",
    "missing",
    "cancelled",
    "running",
    "failed",
    "invalid",
    "timeout",
    "interrupted",
  ]) {
    assert.equal(comparisonIssue({ state, result: null, approved_at: null }), "");
  }
  assert.match(comparisonIssue({ ...original, approved_at: null }), /批准/);
  assert.match(comparisonIssue({ ...original, result: null }), /结果/);
  for (const [change, reason] of [
    [{ truncated: true }, /截断/],
    [{ exit_code: 1 }, /退出/],
    [{ error: "failed" }, /退出/],
    [{ backend: "local" }, /容器/],
    [{ measured: null }, /不完整/],
    [{ difference: NaN }, /不完整/],
  ])
    assert.match(comparisonIssue({ ...original, result: { ...result, ...change } }), reason);
  assert.equal(original.state, "passed");
});
