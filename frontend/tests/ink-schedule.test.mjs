import { test } from "node:test";
import assert from "node:assert/strict";
import { canJoin, drawable, scheduleStrokes, timeForBatch } from "../src/studio/inkSchedule.ts";
import { inkBatch } from "../src/studio/inkPlayback.ts";

const view = { left: 0, top: 0, right: 1200, bottom: 800 };
const region = (key, x, y = 100) => ({
  keys: new Set([key]),
  page: 1,
  area: { left: x, right: x + 100, top: y, bottom: y + 90 },
});

test("一页最多三支笔，重叠、临近、视野外、跨页、共用一组或非绘画动作不并行", () => {
  const a = region("a", 10);
  const b = region("b", 160);
  const c = region("c", 320);
  assert.ok(canJoin([a], b, view));
  assert.ok(canJoin([a, b], c, view));
  assert.ok(!canJoin([a, b, c], region("d", 520), view));
  for (const other of [
    region("b", 60),
    region("b", 150),
    region("b", 10, 240),
    region("a", 220),
    region("b", 1110),
    { ...b, page: 2 },
  ])
    assert.equal(canJoin([a], other, view), false);
  assert.ok(canJoin([a], region("b", 10, 245), view));
  assert.equal(drawable({ operation: "illustrate" }), true);
  assert.equal(drawable({ operation: "reply" }), false);
});

function strokes(n, done) {
  return Array.from({ length: n }, (_, i) => ({
    length: 100,
    entry: { x: 0, y: 2 * i },
    exit: { x: 100, y: 2 * i },
    advance(p) {
      if (p === 1) done.push(i);
      return { x: 100 * p, y: 2 * i };
    },
    restore() {},
  }));
}

test("一组按笔顺显露，笔尖与进度一致，跨帧时不遗漏也不重复收笔", () => {
  const done = [];
  const marks = strokes(3, done);
  marks[2].exit = Object.create({ x: 100, y: 4 });
  const track = scheduleStrokes(marks, 4400);
  assert.equal(track.at(0).opacity, 0);
  const pos = track.at(240 + 84);
  assert.ok(Math.abs(pos.x - 50) < 1e-6);
  assert.equal(pos.y, 0);
  const end = track.at(track.duration);
  assert.equal(end.opacity, 0);
  assert.deepEqual([end.x, end.y], [100, 4]);
  track.at(track.duration + 800);
  assert.deepEqual(done, [0, 1, 2]);
});

test("长插画按同一个时间预算收笔，三个独立图共用四点四秒", () => {
  const batch = [36, 34, 32].map((n) => strokes(n, []));
  let serial = 0;
  batch.forEach((group, i) => {
    serial += scheduleStrokes(group, timeForBatch(batch.length - i, 1, serial)).duration;
  });
  const parallel = Math.max(
    ...batch.map((group) => scheduleStrokes(group, timeForBatch(3, 3, 0)).duration),
  );
  assert.equal(serial, 8400);
  assert.equal(parallel, 4400);
});

test("取消或跳过预演会清理临时遮罩，重入后收笔不残留投影", (t) => {
  const previous = Object.getOwnPropertyDescriptors(globalThis);
  t.after(() => {
    for (const name of ["SVGGElement", "SVGPathElement", "document"]) {
      if (previous[name]) Object.defineProperty(globalThis, name, previous[name]);
      else delete globalThis[name];
    }
  });
  class Element {
    attrs = new Map();
    style = {
      removeProperty(name) {
        delete this[name];
      },
    };
    children = new Set();
    setAttribute(key, value) {
      this.attrs.set(key, value);
    }
    getAttribute(key) {
      return this.attrs.get(key);
    }
    removeAttribute(key) {
      this.attrs.delete(key);
    }
    append(node) {
      node.parentNode = this;
      this.children.add(node);
    }
    remove() {
      this.parentNode?.children.delete(this);
      this.parentNode = null;
    }
  }
  globalThis.SVGPathElement = Element;
  globalThis.document = { createElementNS: () => new Element() };
  const svg = new Element();
  const face = new Element();
  face.setAttribute("stroke", "none");
  const center = Object.assign(new Element(), {
    dataset: { nib: "2" },
    ownerSVGElement: svg,
    nextElementSibling: face,
    getBBox: () => ({ x: 0, y: 0, width: 40, height: 10 }),
    getScreenCTM: () => ({ a: 2, b: 0 }),
    getTotalLength: () => 40,
    getPointAtLength: (distance) => ({ matrixTransform: (m) => ({ x: m.a * distance, y: 20 }) }),
  });
  globalThis.SVGGElement = class {
    dataset = { mark: "cat" };
    querySelectorAll() {
      return [center, face];
    }
  };
  const root = { querySelectorAll: () => [new SVGGElement()] };
  const plan = { steps: [{ ids: ["cat"], page: 1, operation: "illustrate" }] };
  const [drawing] = inkBatch(root, plan, 0);
  const [stroke] = drawing.strokes;
  assert.deepEqual(stroke.advance(0.5), { x: 40, y: 20 });
  assert.equal(svg.children.size, 1);
  assert.ok(face.getAttribute("mask"));
  drawing.clear();
  drawing.clear();
  assert.equal(svg.children.size, 0);
  assert.equal(face.getAttribute("mask"), undefined);
  assert.equal(face.style.visibility, undefined);
  stroke.advance(0.7);
  stroke.advance(1);
  assert.equal(svg.children.size, 0);
  assert.equal(face.style.visibility, "visible");
  drawing.clear();
  assert.equal(face.style.visibility, undefined);
});
