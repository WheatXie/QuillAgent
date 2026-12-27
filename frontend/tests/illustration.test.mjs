import assert from "node:assert/strict";
import { test } from "node:test";
import { artRequest, subjectLimit } from "../src/studio/assistant.ts";
import { catalog, replaceMarks, shiftedDiagram } from "../src/studio/coordinates.ts";
import {
  artBounds,
  artHistory,
  copyArt,
  corners,
  illustration,
  resizeArt,
  scaleArt,
} from "../src/studio/illustration.ts";
import { Replica } from "../src/studio/replica.ts";

const pen = {
  id: "a",
  group_id: "a",
  page: 1,
  kind: "pen",
  author: "agent",
  points: [
    [0.1, 0.2],
    [0.4, 0.6],
  ],
  width: 2,
  pressures: [0.3, 0.8],
  ink: "midnight",
};
const sketch = [
  pen,
  {
    ...pen,
    id: "b",
    ink: "coral",
    points: [
      [0.2, 0.4],
      [0.35, 0.5],
    ],
  },
];
const note = {
  id: "n",
  kind: "highlight",
  page: 1,
  points: [
    [0.45, 0.7],
    [0.6, 0.8],
  ],
  text: "原话",
};
const paper = { width: 612, height: 792 };
const close = (a, b) => assert.ok(Math.abs(a - b) < 1e-9);
const visible = (group) => {
  for (const { points, width } of group) {
    assert.ok(points.flat().every((v) => v >= 0 && v <= 1));
    assert.ok(width >= 0.5 && width <= 12);
  }
};

test("自由手绘把多处题材保留在一个请求中，提示词与正文共同遵守长度限制", () => {
  const task = "左侧画一幢钟楼，右侧画一艘飞艇。";
  assert.ok(artRequest("  " + task + " ").endsWith(task));
  assert.ok(artRequest("画".repeat(subjectLimit)).length <= 2400);
});

test("只为自由笔整组展示插画操作，普通笔迹、跨页同名组和带锚点图解保持原交互", () => {
  const items = [...sketch, { ...pen, id: "far", page: 2 }, note];
  assert.deepEqual(illustration(items, pen), sketch);
  assert.equal(illustration(items, { ...pen, group_id: null }), null);
  assert.equal(illustration([...sketch, { ...note, group_id: "a" }], pen), null);
  assert.equal(catalog(items)[0].label, "手绘插画 · 2 笔");
  const single = shiftedDiagram([pen], pen, [0, 0], [1, 1]);
  assert.deepEqual(single[0].points.at(-1), [1, 1]);
});

test("拖动任意角时对角不动，等比缩放保留压力和笔宽比例，越过纸边也不拉伸", () => {
  const original = artBounds(sketch);
  for (const corner of corners) {
    const west = corner.endsWith("w");
    const north = corner.startsWith("n");
    const pinX = west ? "r" : "x";
    const pinY = north ? "b" : "y";
    const start = [west ? original.x : original.r, north ? original.y : original.b];
    const scaled = resizeArt(sketch, corner, start, [west ? 0 : 1, north ? 0 : 1], paper);
    const area = artBounds(scaled);
    visible(scaled);
    close(area[pinX], original[pinX]);
    close(area[pinY], original[pinY]);
    const ratio = (area.r - area.x) / (original.r - original.x);
    close((area.b - area.y) / (original.b - original.y), ratio);
    close(scaled[1].width, sketch[1].width * ratio);
    assert.deepEqual(scaled[0].pressures, pen.pressures);
  }
  assert.equal(scaleArt(sketch, 1), sketch);
  const tiny = scaleArt(sketch, -20);
  const huge = scaleArt(tiny, 1e6);
  visible(tiny);
  visible(huge);
  assert.ok(artBounds(tiny).b - artBounds(tiny).y > 0.024);
  assert.deepEqual(artBounds(sketch), original);
});

test("复制靠边插画时独立分组、向内错开，移除原组不影响副本和旧批注", () => {
  const moved = shiftedDiagram(sketch, pen, [0, 0], [1, 1]);
  const blocked = shiftedDiagram(moved, moved[0], [0, 0], [1, 1]);
  blocked.forEach((mark, index) => assert.equal(mark, moved[index]));
  const copy = copyArt(moved);
  visible(copy);
  assert.equal(copy[0].id, copy[1].group_id);
  assert.equal(new Set([...copy, ...moved].map((m) => m.id)).size, 4);
  assert.equal(copy[0].author, "user");
  assert.deepEqual(copy[0].pressures, pen.pressures);
  assert.ok(artBounds(copy).r < artBounds(moved).r);
  const changed = replaceMarks([note, ...sketch, ...copy], moved);
  assert.equal(changed[0], note);
  assert.deepEqual(
    changed.filter((m) => m.group_id !== pen.group_id),
    [note, ...copy],
  );
});

test("逐幅撤销采纳、整组缩放和重做，保留同批文字批注与之前已有插画", async () => {
  const old = copyArt(sketch);
  const second = copyArt(sketch);
  const before = { kind: "notes", format: 1, items: old };
  const saved = { ...before, items: [...old, ...sketch, note, ...second] };
  const doc = new Replica({
    write: async (version, content) => ({ version: version + 1, content }),
  });
  doc.replace({ content: saved, version: 2 }, artHistory(before, saved));
  const items = () => doc.get().doc.content.items;
  doc.update((notes) => ({ ...notes, items: replaceMarks(notes.items, scaleArt(second, 1.15)) }));
  doc.undo();
  assert.deepEqual(items(), saved.items);
  doc.undo();
  assert.deepEqual(items(), [...old, ...sketch, note]);
  doc.undo();
  assert.deepEqual(items(), [...old, note]);
  doc.redo();
  doc.redo();
  assert.deepEqual(items(), saved.items);
  await doc.flush();
  assert.equal(doc.changed(), false);
  doc.replace({ content: before, version: 4 });
  assert.equal(doc.get().undo, false);
});
