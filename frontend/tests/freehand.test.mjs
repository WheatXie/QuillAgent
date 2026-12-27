import { test } from "node:test";
import assert from "node:assert/strict";
import { pressureAt, recordSample, smoothStroke, outline } from "../src/studio/freehand.ts";

const paper = { width: 600, height: 800 };
const mouse = { pointerType: "mouse", pressure: 0.5, timeStamp: 20 };

test("触笔取真实压力，鼠标慢画较重，合并事件不重复落点", () => {
  assert.equal(pressureAt({ ...mouse, pointerType: "pen", pressure: 0.72 }), 0.72);
  assert.ok(pressureAt(mouse, 0.45, 2, 20) > pressureAt(mouse, 0.45, 30, 20));
  const trail = { points: [[0, 0]], pressures: [0.45] };
  let time = recordSample(trail, [0.012, 0], mouse, 0, paper);
  time = recordSample(trail, [0.012, 0], mouse, time, paper);
  assert.equal(time, 20);
  assert.equal(trail.points.length, 2);
  assert.equal(trail.pressures.length, 2);
});

test("长笔迹抽稀和平滑时，压力仍跟随采样点并保留首尾", () => {
  const points = Array.from({ length: 2048 }, (_, i) => [i / 2048, 0.4 + Math.sin(i / 7) * 0.3]);
  const trail = { points, pressures: points.map(([x]) => x) };
  recordSample(trail, [1, 0.35], { ...mouse, pointerType: "pen", pressure: 1 }, 10, paper);
  assert.ok(trail.points.length < 2048);
  const saved = smoothStroke(trail, paper);
  assert.equal(saved.points.length, 2048);
  assert.equal(saved.points.length, saved.pressures.length);
  assert.deepEqual(saved.points[0], [0, 0.4]);
  assert.deepEqual(saved.points.at(-1), [1, 0.35]);
  saved.points.forEach(([x], i) => assert.ok(Math.abs(saved.pressures[i] - x) < 0.00051));
  assert.equal(smoothStroke({ points }, paper, "precise").pressures, undefined);
});

test("同一路径的深浅压力产生不同轮廓，旧稿与重开一致，短线、折返和闭合不出现非法值", () => {
  const points = Array.from({ length: 26 }, (_, i) => [i * 2, 8]);
  const stroke = (n) =>
    outline(
      points,
      4,
      points.map(() => n),
    );
  const height = (d) => {
    const ys = d
      .match(/-?[\d.]+/g)
      .map(Number)
      .filter((_, i) => i % 2 === 1);
    return Math.max(...ys) - Math.min(...ys);
  };
  assert.ok(height(stroke(0.95)) > 2 * height(stroke(0.1)));
  for (const path of [
    points,
    [
      [1, 4],
      [12, 7],
    ],
    [
      [2, 1],
      [6, 17],
      [2, 1],
    ],
    [
      [0, 0],
      [0, 5],
      [9, 8],
      [0, 0],
    ],
  ]) {
    const d = outline(path, 3);
    assert.match(d, /^M .* Q .* Z$/);
    assert.doesNotMatch(d, /NaN|Infinity/);
    assert.equal(d, outline(JSON.parse(JSON.stringify(path)), 3, null));
  }
});
