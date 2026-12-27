import test from "node:test";
import assert from "node:assert/strict";
import {
  fromMarkdown,
  examples,
  exportSkill,
  checkSkill,
  cleanSkill,
} from "../src/shell/skillFile.ts";

test("导入只取可复核文字，默认关闭，不继承其他目录权限", () => {
  const sample = fromMarkdown(
    "\uFEFF---\r\nname: sample\r\ndescription: >-\r\n  hello\r\n  world\r\nallowed-tools: any\r\nenabled: true\r\n---\r\n\r\n# 例子\r\n---\r\n正文",
  );
  assert.equal(sample.description, "hello world");
  assert.equal(sample.enabled, false);
  assert.equal(sample.instructions, "# 例子\n---\n正文");
  assert.deepEqual(fromMarkdown(exportSkill(sample)), sample);
  assert.throws(() => fromMarkdown("---\nname: x"));
});
test("重复名称、超长、缺失场景均提示，不静默丢弃", () => {
  const base = cleanSkill(examples[0], "甲，乙,甲");
  assert.deepEqual(base.triggers, ["甲", "乙"]);
  assert.equal(checkSkill(base, []), "");
  for (const change of [
    { name: "-hello" },
    { instructions: "x".repeat(6001) },
    { scenes: [] },
    { triggers: ["x".repeat(61)] },
  ])
    assert.ok(checkSkill({ ...base, ...change }, []));
  assert.ok(checkSkill(base, [base]));
});
