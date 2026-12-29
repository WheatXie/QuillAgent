import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test, { after } from "node:test";

const hooks = registerHooks({
  resolve(name, context, next) {
    return next(["./geometry", "./markdownSource"].includes(name) ? name + ".ts" : name, context);
  },
});
const { pdfOutlineKey } = await import("../src/shell/useOutlineSpy.ts");
const { buildOutline, outlineRows } = await import("../src/shell/outline.ts");
hooks.deregister();

// 139% 缩放下的实测位置。只挂载当前页，模拟虚拟滚动。
globalThis.window = { innerHeight: 910 };
after(() => {
  delete globalThis.window;
});
const payload = {
  pages: [2, 3, 6, 7, 8].map((page) => ({ page, width: 612, height: 792 })),
  outline: [2, 3, 6, 7, 8].map((page) => ({
    page,
    level: 1,
    title: page === 7 ? "跨行 长标题" : String(page),
  })),
  blocks: [2, 3, 6, 7].map((page) => ({
    id: String(page),
    page,
    type: "title",
    text: page === 7 ? "跨行\n长标题" : String(page),
    bbox: [50, 63.000008, 515, page === 7 ? 114 : 88],
  })),
};
const rows = outlineRows(buildOutline(payload));
function key(page, top, entries = rows, height = 1098.5, bottom = 901) {
  const host = {
    getBoundingClientRect: () => ({ top: 55, bottom }),
    querySelector: (selector) =>
      selector === `[data-pdf-viewer-page="${page}"]` && height
        ? { getBoundingClientRect: () => ({ top, width: (height * 612) / 792, height }) }
        : null,
  };
  return pdfOutlineKey(host, payload, entries, page);
}

test("跨页跳到换行标题，视口变矮后仍认当前页首个标题", () => {
  assert.equal(rows[3].entry.topPt, 63.000008);
  assert.equal(key(3, 179.06), "bm-3-1");
  assert.equal(key(7, 179.22), "bm-7-3");
  assert.equal(key(3, 133.5, rows, 693, 478), "bm-3-1");
  assert.equal(key(7, 179.22, rows, 0), null);
});

test("只有页码时跟随阅读器，不让无坐标书签覆盖同页坐标", () => {
  assert.equal(key(8, 55), "bm-8-4");
  const mixed = [...rows, { entry: { page: 7, key: "unknown", topPt: null } }];
  assert.equal(key(7, 55, mixed), "bm-7-3");
});

test("同页后续标题容忍亚像素误差，手动滚动时仍按四分之一参考线切换", () => {
  const mixed = [...rows, { entry: { page: 7, key: "second", topPt: 250 } }];
  assert.equal(key(7, 55, mixed), "bm-7-3");
  assert.equal(key(7, -80, mixed), "second");
  assert.equal(key(7, -78, mixed), "bm-7-3");
});
