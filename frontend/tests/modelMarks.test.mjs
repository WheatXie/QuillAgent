import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { resolveChatModel, selectedChatModel } from "../src/shell/chatHubLogic.ts";
import { displayReplyModel, markFor, providerLabel, toChatModel } from "../src/shell/modelMarks.ts";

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

test("模型与匹配的供应商前缀使用同一品牌，选择值保留原样", () => {
  for (const [id, label] of [
    ["openai/gpt-4o-mini", "OpenAI"],
    ["gpt-5", "OpenAI"],
    ["o1", "OpenAI"],
    ["openai/o3-mini", "OpenAI"],
    ["o4-mini", "OpenAI"],
    ["google/gemini-2.5-pro", "Google"],
    ["anthropic/claude-sonnet-4", "Anthropic"],
    ["Qwen/Qwen3-Embedding-8B", "通义千问"],
    ["mistralai/mistral-large-latest", "Mistral"],
    ["mixtral-8x7b", "Mistral"],
  ]) {
    const name = id.split("/").at(-1);
    const model = toChatModel(id);
    assert.equal(model.id, id);
    assert.equal(model.name, id);
    assert.equal(model.note, label);
    assert.equal(providerLabel(name.toUpperCase()), label);
    assert.equal(model.mark, markFor(id));
    assert.equal(model.mark, markFor("cn:" + id));
    const svg = renderToStaticMarkup(createElement(model.mark));
    assert.equal(svg, renderToStaticMarkup(createElement(markFor(name))));
    assert.match(svg, /<path\b/);
    assert.doesNotMatch(svg, /<text\b/);
  }
});

test("相似词、未知代理及错配的供应商前缀保留首字母", () => {
  for (const id of [
    "gptlike",
    "openai/gptlike",
    "mycustomxxx",
    "o3proxy",
    "geminimal",
    "claudette",
    "qwenish",
    "mistralike",
    "proxy/gpt-4o",
    "google/claude-3",
  ]) {
    assert.equal(providerLabel(id), "其他");
    const svg = renderToStaticMarkup(createElement(markFor(id)));
    assert.ok(svg.includes(">" + id.slice(0, 2).toUpperCase() + "</text>"));
  }
});

test("#129 混元菜单下恢复智谱和未记录的回复，历史模型不进入发送菜单", () => {
  const hy = toChatModel("cn:hy4.1-flash");
  const models = Object.freeze([hy]);
  const glm = resolveChatModel("cn:glm-5.4", models, toChatModel);
  assert.equal(glm.name, "cn:glm-5.4");
  assert.equal(glm.mark, markFor("glm-5.4"));
  assert.notEqual(glm.mark, hy.mark);
  for (const id of ["", "   "]) {
    const missing = resolveChatModel(id, models, toChatModel);
    assert.equal(missing.id, "");
    assert.equal(missing.name, "未记录模型");
    assert.equal(missing.mark, markFor(""));
    const svg = renderToStaticMarkup(createElement(missing.mark));
    assert.match(svg, /^<svg\b/);
    assert.doesNotMatch(svg, />\?<\/text>/);
  }
  assert.equal(selectedChatModel(models, glm.id), hy);
  assert.equal(selectedChatModel([hy, glm], glm.id), glm);
});

test("#183 区分本地提示、未记录模型与未知/已识别模型，不伪造模型 id", () => {
  const hy = toChatModel("cn:hy4.1-flash");
  const models = Object.freeze([hy]);
  const glm = resolveChatModel("cn:glm-5.4", models, toChatModel);

  const local = displayReplyModel(resolveChatModel("", models, toChatModel), "local");
  const localBlank = displayReplyModel(resolveChatModel("   ", models, toChatModel), "local");
  assert.equal(local.id, "");
  assert.equal(local.name, "本地提示");
  assert.equal(local.mark, localBlank.mark);
  const localSvg = renderToStaticMarkup(createElement(local.mark));
  assert.match(localSvg, /^<svg\b/);
  assert.doesNotMatch(localSvg, />\?<\/text>/);

  for (const origin of [undefined, null, "", "unknown"]) {
    const missing = displayReplyModel(resolveChatModel("", models, toChatModel), origin);
    assert.equal(missing.id, "");
    assert.equal(missing.name, "未记录模型");
    assert.equal(missing.mark, markFor(""));
    assert.notEqual(missing.mark, local.mark);
    assert.notEqual(missing.mark, hy.mark);
  }

  const unknown = displayReplyModel(resolveChatModel("acme-7b", models, toChatModel));
  assert.equal(unknown.id, "acme-7b");
  assert.equal(unknown.name, "acme-7b");
  assert.equal(providerLabel(unknown.id), "其他");
  assert.match(renderToStaticMarkup(createElement(unknown.mark)), />AC<\/text>/);

  assert.equal(displayReplyModel(hy), hy);
  assert.equal(displayReplyModel(glm), glm);
  assert.equal(displayReplyModel(glm, "local"), glm);
  assert.equal(selectedChatModel(models, local.id), hy);
});
