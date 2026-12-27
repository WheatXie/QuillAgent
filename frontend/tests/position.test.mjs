import { test } from "node:test";
import assert from "node:assert/strict";
import {
  draftPlace,
  draftTarget,
  enterDraft,
  placeDraft,
  showSource,
} from "../src/studio/position.ts";

function p(id, page, box = null, kind = "text") {
  return { id, kind, origin: page ? { page, block_id: id, box } : null };
}
const title = p("title", 1, [0.1, 0.03, 0.75, 0.1], "title");
const later = p("later", 1, [0.1, 0.57, 0.9, 0.62]);
const heading = p("head", 9, [0.1, 0.13, 0.65, 0.2], "heading");
const body = p("part", 9, [0.72, 0.55, 0.95, 0.67]);
const blocks = [title, later, heading, body];

test("保持首次打开的文首，首页滚动后和第九页均按视口参考线而非该页第一段", () => {
  const viewport = {
    scrollTop: 0,
    scrollLeft: 0,
    getBoundingClientRect: () => ({ top: 100, height: 400 }),
    querySelector: () => ({
      dataset: { pdfViewerRotation: "0" },
      getBoundingClientRect: () => ({ top: -400, height: 1000 }),
    }),
  };
  assert.equal(draftTarget(blocks, enterDraft(viewport, 1, null)), undefined);
  viewport.scrollTop = 500;
  assert.equal(draftTarget(blocks, enterDraft(viewport, 1, null)), later);
  assert.equal(draftTarget(blocks, enterDraft(viewport, 9, null)), body);
});

test("旋转页按转后的纵向区间比较，同页小标题也能成为落点", () => {
  for (const [rotation, fraction] of [
    [0, 0.15],
    [90, 0.2],
    [180, 0.83],
    [270, 0.8],
  ]) {
    assert.equal(draftTarget(blocks, { reading: { page: 9, fraction, rotation } }), heading);
  }
  for (const [rotation, fraction] of [
    [0, 0.58],
    [90, 0.9],
    [180, 0.4],
    [270, 0.1],
  ]) {
    assert.equal(draftTarget(blocks, { reading: { page: 9, fraction, rotation } }), body);
  }
});

test("旧文稿只标页码时定位同页首段，缺少来源时不伪造别页对应关系", () => {
  const old = p("old", 4);
  const oldBlocks = [p("inserted", null), old, p("later", 4), p("next", 5)];
  assert.equal(draftTarget(oldBlocks, { reading: { page: 4, fraction: 0.7 } }), old);
  assert.equal(draftTarget(oldBlocks, { reading: { page: 3, fraction: 0.7 } }), undefined);
  assert.equal(draftTarget(blocks, enterDraft(null, 9, null)), heading);
});

test("重排、拆段后按稳定 id 返回；被删除才找同一来源块或退回当前阅读页", () => {
  const split = { ...body, id: "new" };
  const resume = { id: split.id, origin: split.origin, offset: 0.5, active: true };
  const entry = { reading: { page: 9, fraction: 0.14 }, resume };
  assert.equal(draftTarget([body, heading, split], entry), split);
  assert.equal(draftTarget([heading, body], entry), body);
  assert.equal(draftTarget([heading, later], entry), heading);
});

test("新增无来源段仍可原位继续，手动滚动和横移优先于上次编辑位置", () => {
  const item = p("new", null);
  const place = { id: item.id, origin: null, active: true, offset: 0.3 };
  const previous = { place, page: 9, left: 0, top: 300 };
  const viewport = { scrollTop: 300, scrollLeft: 0, querySelector: () => null };
  const all = [item, heading, body];
  assert.equal(draftTarget(all, enterDraft(viewport, 9, previous)), item);
  assert.equal(enterDraft(viewport, 1, previous).resume, undefined);
  viewport.scrollTop = 520;
  assert.equal(draftTarget(all, enterDraft(viewport, 9, previous)), heading);
  viewport.scrollTop = 300;
  viewport.scrollLeft = 95;
  assert.equal(draftTarget(all, enterDraft(viewport, 9, previous)), heading);
});

test("编辑稿只在切换时取可见选中段，手动滚走后取视口段，显式回查仍按选中标题", () => {
  const host = { clientHeight: 400, getBoundingClientRect: () => ({ top: 100, bottom: 500 }) };
  const items = blocks.map((b, i) => ({
    dataset: { blockId: b.id },
    getBoundingClientRect: () => ({ top: -60 + 100 * i, bottom: 20 + 100 * i }),
  }));
  let active = items[3];
  const sheet = { parentElement: host, querySelector: () => active, querySelectorAll: () => items };
  assert.deepEqual(draftPlace(sheet, blocks, false), {
    id: body.id,
    origin: body.origin,
    active: true,
    offset: 0.35,
  });
  active = items[0];
  assert.equal(draftPlace(sheet, blocks, false).id, heading.id);
  assert.deepEqual(draftPlace(sheet, blocks, true), {
    id: title.id,
    origin: title.origin,
    active: true,
    offset: 0.25,
  });
});

test("只改变编辑器内部滚动，按视口占比恢复段落，无需全局滚动或聚焦", (t) => {
  const css = globalThis.CSS;
  if (!css) {
    globalThis.CSS = { escape: (value) => value };
    t.after(() => {
      delete globalThis.CSS;
    });
  }
  const host = { clientHeight: 400, scrollTop: 0, getBoundingClientRect: () => ({ top: 100 }) };
  const sheet = {
    parentElement: host,
    querySelector: (selector) => {
      assert.equal(selector, '[data-block-id="part"]');
      return { getBoundingClientRect: () => ({ top: 1500 - host.scrollTop }) };
    },
  };
  const entry = { reading: { page: 9, fraction: 0.61 } };
  placeDraft(sheet, blocks, entry);
  assert.equal(host.scrollTop, 1300);
  placeDraft(sheet, blocks, { ...entry, resume: { id: "part", offset: 0.5 } });
  assert.equal(host.scrollTop, 1200);
});

test("切回原文沿用原始坐标，旧稿只按页跳转，没有来源或同页缺坐标时不移位", () => {
  const calls = [];
  const reader = {
    scrollToPageArea: (...args) => calls.push(args),
    scrollToPage: (...args) => calls.push(args),
  };
  showSource(reader, 1, heading.origin, true);
  showSource(reader, 1, null, false);
  showSource(reader, 1, p("A", 1).origin, false);
  showSource(reader, 1, p("B", 7).origin, false);
  showSource(reader, 7, p("B", 7).origin, true);
  assert.deepEqual(calls, [
    [9, { left: 10, top: 13 }, { behavior: "auto" }],
    [7, { behavior: "auto" }],
    [7, { behavior: "auto" }],
  ]);
});

test("回查页尾时下一页占屏更多，只要未滚动且原页仍可见，就返回原段落", () => {
  const place = { id: body.id, origin: body.origin, active: true, offset: 0.2 };
  const previous = { place, page: 9, top: 4300, left: 0 };
  const viewport = {
    scrollTop: 4300,
    scrollLeft: 0,
    getBoundingClientRect: () => ({ top: 0, bottom: 600, height: 600 }),
    querySelector: (selector) =>
      selector.includes('"9"')
        ? {
            getBoundingClientRect: () => ({ top: -580, bottom: 220 }),
          }
        : null,
  };
  assert.equal(enterDraft(viewport, 10, previous).resume, place);
  viewport.scrollTop += 80;
  assert.equal(enterDraft(viewport, 10, previous).resume, undefined);
});
