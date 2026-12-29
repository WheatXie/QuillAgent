import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { markFor, providerLabel, toChatModel } from "../src/shell/modelMarks.ts";

test("WorkBuddy 模型沿用品牌图标，选值和提示保留完整 ID", () => {
  for (const [name, label] of [
    ["hy4.1-flash", "腾讯混元"],
    ["hy4.1-flash-paid", "腾讯混元"],
    ["hy4std", "腾讯混元"],
    ["glm-5.3-flash", "智谱"],
    ["glm-5.4", "智谱"],
    ["ChatGLM-3", "智谱"],
    ["hunyuan-pro", "腾讯混元"],
    ["deepseek:7b", "DeepSeek"],
  ]) {
    const id = "cn:" + name;
    const model = toChatModel(id);
    assert.equal(providerLabel(id), label);
    assert.equal(model.note, label);
    assert.equal(model.id, id);
    assert.equal(model.name, id);
    assert.equal(model.mark, markFor(id));
    assert.equal(model.mark, markFor(name));
    assert.equal(providerLabel(id.toUpperCase()), label);
  }
});

test("未知模型取代号首字母，不把相似名称当作混元", () => {
  const id = "cn:hybrid";
  assert.equal(providerLabel(id), "其他");
  assert.match(renderToStaticMarkup(createElement(markFor(id))), />HY<\/text>/);
});
