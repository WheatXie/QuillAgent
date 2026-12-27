import assert from "node:assert/strict";
import { test } from "node:test";
import { inks, inkFor, inkColor, isPresetInk, isRgbInk, paperColor } from "../src/studio/ink.ts";

test("批注保留八种预设和既有图表色序，六位自定色不受纸面或界面主题转换", () => {
  assert.deepEqual(inks, ["azure", "jade", "iris", "ochre", "rose", "sea", "midnight", "coral"]);
  assert.equal(inkFor(6), "azure");
  for (const preset of inks) {
    assert.ok(isPresetInk(preset));
    assert.equal(inkColor(preset), "var(--ink-" + preset + ")");
    assert.equal(paperColor(preset), "var(--paper-" + preset + ")");
  }
  for (const rgb of ["#aA0F73", "#01f8Be", "#F4cd00", "#ffffff", "#000000"]) {
    assert.ok(isRgbInk(rgb));
    assert.equal(inkColor(rgb), rgb);
    assert.equal(paperColor(rgb), rgb);
  }
});

test("未知颜色、短码、透明通道和样式表达式不能进入页面样式", () => {
  for (const invalid of [
    "red",
    "Azure",
    "#fff",
    "#12345678",
    "#12345g",
    " #abcdef",
    "#abcdef\n",
    "rgb(0,0,0)",
    "var(--ink)",
    "url(#123456)",
    "<svg/>",
    "#abcdef;opacity:0",
    "#１２３４５６",
    null,
    123456,
  ]) {
    assert.equal(isPresetInk(invalid), false);
    assert.equal(isRgbInk(invalid), false);
    assert.equal(inkColor(invalid), "var(--ink-azure)");
    assert.equal(paperColor(invalid), "var(--paper-azure)");
  }
});
