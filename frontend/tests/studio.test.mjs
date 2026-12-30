import assert from "node:assert/strict";
import test from "node:test";
import { pagePoint, translated, extendStroke } from "../src/studio/coordinates.ts";
import { Replica } from "../src/studio/replica.ts";

function sample() {
  return { version: 1, content: { x: "一" }, busy: false };
}
test("保存回执只推进版本，保存中的后续改动不能被覆盖", async () => {
  const first = Promise.withResolvers();
  let saved = sample();
  const writes = [];
  const doc = new Replica({
    read: async () => saved,
    write: async (v, body) => {
      writes.push([v, body.x]);
      if (v === 1) await first.promise;
      assert.equal(v, saved.version);
      saved = { ...saved, version: v + 1, content: body };
      return saved;
    },
  });
  await doc.open();
  doc.update(() => ({ x: "二" }));
  const switching = doc.flush();
  doc.update(() => ({ x: "三" }));
  doc.update(() => ({ x: "四" }));
  first.resolve();
  assert.equal((await switching).content.x, "四");
  assert.deepEqual(writes, [
    [1, "二"],
    [2, "四"],
  ]);
  assert.equal(doc.get().doc.version, 3);
  assert.equal(doc.changed(), false);
  doc.undo();
  assert.equal(doc.get().doc.content.x, "三");
  doc.redo();
  assert.equal(doc.get().doc.content.x, "四");
  await doc.flush();
});
test("别处写入时保留本地稿，切回不丢内容，也不强推旧版", async () => {
  let writes = 0;
  const doc = new Replica({
    read: async () => sample(),
    write: async () => {
      writes++;
      throw Object.assign(new Error("版本冲突"), { status: 409 });
    },
  });
  await doc.open();
  doc.update(() => ({ x: "本地未完成" }));
  assert.equal(await doc.flush(), null);
  await doc.open();
  assert.equal(doc.get().doc.content.x, "本地未完成");
  assert.equal(doc.changed(), true);
  await doc.flush(true);
  assert.equal(writes, 1);
  await doc.open(true);
  assert.equal(doc.changed(), false);
  assert.equal(doc.get().doc.content.x, "一");
});
test("一个输入组撤回，多次保存失败后手动重试", async () => {
  let fail = true;
  const doc = new Replica({
    read: async () => sample(),
    write: async (version, content) => {
      if (fail) throw new Error("断网");
      return { ...sample(), version: version + 1, content };
    },
  });
  await doc.open();
  doc.update(() => ({ x: "abc" }), "p");
  doc.update(() => ({ x: "abcd" }), "p");
  await doc.flush();
  assert.equal(doc.get().phase, "error");
  doc.undo();
  assert.equal(doc.get().doc.content.x, "一");
  doc.redo();
  fail = false;
  assert.equal((await doc.flush(true)).content.x, "abcd");
});
test("不同角度和缩放下，同一落点始终映射到相同原页", () => {
  for (const scale of [0.3, 1, 2, 4])
    for (const [deg, x, y] of [
      [0, 0.25, 0.5],
      [90, 0.5, 0.25],
      [180, 0.75, 0.5],
      [270, 0.5, 0.75],
      [-90, 0.5, 0.75],
    ]) {
      const w = (deg % 180 ? 800 : 600) * scale,
        h = (deg % 180 ? 600 : 800) * scale;
      assert.deepEqual(
        pagePoint(30 + x * w, 10 + y * h, { left: 30, top: 10, width: w, height: h }, deg),
        [0.25, 0.5],
      );
    }
  assert.deepEqual(
    translated(
      [
        [0.25, 0.25],
        [0.5, 0.5],
      ],
      [0, 0],
      [1, 1],
    ),
    [
      [0.75, 0.75],
      [1, 1],
    ],
  );
  const stroke = extendStroke(
    Array.from({ length: 2048 }, (_, i) => [i / 2048, 0]),
    [1, 0],
  );
  assert.ok(stroke.length <= 2048);
  assert.deepEqual(stroke.at(-1), [1, 0]);
});

import {
  alter,
  blank,
  insert,
  move,
  sequence,
  preset,
  figureUrl,
} from "../src/studio/manuscript.ts";

test("标题编号跟着排序走，原文出处只跟段落走", () => {
  const origin = { page: 2, block_id: "paper", box: [0.4, 0.2, 0.6, 0.5] };
  const a = blank("heading", "实验", origin),
    b = { ...blank("heading", "参数"), level: 2 },
    c = blank("heading", "结论");
  const draft = { blocks: [a, c], layout: { header: "研究", footer: "稿件" } };
  const inserted = insert(draft, a.id, b);
  const changed = alter(move(inserted, c.id, -1), a.id, { text: "对比方案" });
  const numbers = sequence(changed.blocks, true);
  assert.deepEqual(
    changed.blocks.map((item) => numbers[item.id]),
    ["1 ", "2 ", "2.1 "],
  );
  assert.equal(changed.blocks[0].origin, origin);
  assert.equal(a.text, "实验");
  assert.equal(preset("plain", draft.layout).header, "研究");
  assert.match(figureUrl("a/b", origin), /a%2Fb.*x=0.4.*page=2/);
  assert.equal(move(draft, a.id, -1), draft);
});

import { trace, soften, outline, bendAt } from "../src/studio/nib.ts";
test("抖动平滑后首尾不飘，箭头中点与拖拽弧高一致", () => {
  const paper = { width: 600, height: 800 };
  const pen = Array.from({ length: 91 }, (_, i) => [
    0.02 + i / 100,
    0.5 + Math.sin(i * 0.23) / 18 + (-1) ** i / 700,
  ]);
  const smoothed = soften(pen, paper);
  const variation = (pts) =>
    pts.slice(1, -1).reduce((sum, p, i) => sum + Math.abs(pts[i][1] - 2 * p[1] + pts[i + 2][1]), 0);
  assert.deepEqual(smoothed[0], pen[0]);
  assert.deepEqual(smoothed.at(-1), pen.at(-1));
  assert.ok(variation(smoothed) < variation(pen) * 0.46);
  assert.doesNotMatch(outline(smoothed, 3), /NaN|Infinity/);
  const mark = {
    id: "arrow",
    kind: "arrow",
    bend: 1 / 12,
    points: [
      [0.1, 0.2],
      [0.6, 0.2],
    ],
    stroke_style: "hand",
    width: 2,
  };
  const [shaft, tip] = trace(mark, paper);
  assert.deepEqual(shaft[18], [210, 185]);
  assert.deepEqual(tip[7], [360, 160]);
  const bend = bendAt(mark, [0.35, 0.14], paper);
  assert.ok(Math.abs(trace({ ...mark, bend }, paper)[0][18][1] - 112) < 1e-6);
  for (const kind of ["ellipse", "box", "arrow", "line"]) {
    const paths = trace(
      {
        ...mark,
        kind,
        points: [
          [0.99, 0.99],
          [0.02, 0.01],
        ],
      },
      paper,
    );
    assert.ok(paths.flat().every(([x, y]) => x >= 0 && y >= 0 && x <= 600 && y <= 800));
  }
});

test("新笔迹的接缝和弯向各异，重开和平移不改变姿态，明确弧度和精确笔固定", () => {
  const paper = { width: 600, height: 800 };
  const mark = {
    id: "ink.1",
    kind: "arrow",
    points: [
      [0.1, 0.2],
      [0.6, 0.2],
    ],
    width: 2,
    stroke_style: "hand",
  };
  const ink = (change) => trace({ ...mark, ...change }, paper);
  for (const kind of ["ellipse", "box", "line", "arrow"]) {
    const points = ["ellipse", "box"].includes(kind)
      ? [
          [0.1, 0.2],
          [0.6, 0.5],
        ]
      : mark.points;
    const item = { ...mark, kind, points };
    const first = ink(item);
    assert.deepEqual(ink(JSON.parse(JSON.stringify(item))), first);
    assert.notDeepEqual(ink({ ...item, id: "ink.3" }), first);
    const moved = ink({ ...item, points: points.map(([x, y]) => [x + 0.1, y + 0.1]) }).flat();
    first.flat().forEach(([x, y], i) => {
      assert.ok(Math.abs(moved[i][0] - x - 60) < 1e-7);
      assert.ok(Math.abs(moved[i][1] - y - 80) < 1e-7);
    });
  }
  assert.ok(Math.abs(ink({})[0][18][1] - 176.17348654449) < 1e-7);
  assert.ok(ink({ id: "ink.3" })[0][18][1] < 160);
  for (const option of [{ bend: 0 }, { bend: -0.2 }, { stroke_style: "precise" }]) {
    assert.deepEqual(ink(option), ink({ ...option, id: "ink.3" }));
  }
});

import { catalog, shiftedDiagram, replaceMarks } from "../src/studio/coordinates.ts";
import { showChanges } from "../src/studio/assistant.ts";

test("整张图按一项列出，靠边时保持箭头和文字的间距，原句标注不被带走", () => {
  const items = [
    {
      page: 1,
      id: "m1",
      group_id: "c1",
      text: "解释",
      kind: "highlight",
      regions: [[0.2, 0.1, 0.4, 0.15]],
      points: [
        [0.2, 0.1],
        [0.4, 0.15],
      ],
    },
    {
      page: 1,
      id: "m2",
      group_id: "c1",
      kind: "arrow",
      points: [
        [0.5, 0.3],
        [0.4, 0.16],
      ],
    },
    {
      page: 1,
      id: "d1",
      group_id: "d",
      kind: "box",
      points: [
        [0.25, 0.5],
        [0.45, 0.6],
      ],
    },
    { page: 1, id: "d2", group_id: "d", kind: "label", text: "定位", points: [[0.35, 0.55]] },
    { page: 1, id: "d3", group_id: "d", kind: "label", text: "复核", points: [[0.7, 0.55]] },
  ];
  assert.deepEqual(
    catalog(items).map((c) => [c.label, c.count]),
    [
      ["解释", 2],
      ["定位 → 复核", 3],
    ],
  );
  const nextPage = { ...items[3], page: 2, id: "copy" };
  const separate = catalog([...items, nextPage]);
  assert.equal(separate.length, 3);
  assert.equal(separate[2].anchor, nextPage);
  assert.equal(shiftedDiagram(items, items[1], [0.5, 0.3], [0.6, 0.8]), null);
  const changes = shiftedDiagram(items, items[2], [0, 0], [1, 1]);
  const moved = replaceMarks(items, changes);
  assert.equal(moved[0], items[0]);
  assert.equal(moved[4].points[0][0], 1);
  assert.ok(Math.abs(moved[4].points[0][0] - moved[3].points[0][0] - 0.35) < 1e-6);
  assert.equal(items[4].points[0][0], 0.7);
});
test("助手预览逐步出现，已保存的图层和文稿不被改写", () => {
  const original = { kind: "notes", items: [{ id: "a", text: "旧文字" }] };
  const content = { kind: "notes", items: [{ id: "a", text: "新文字" }, { id: "b" }] };
  const proposal = {
    content,
    steps: [
      { operation: "reply", ids: ["a"] },
      { operation: "annotate", ids: ["b"] },
    ],
  };
  const stage = { original, proposal, count: 0 };
  const first = showChanges(stage);
  assert.ok(first.pending.has("b"));
  assert.equal(first.notes.items[0].text, "旧文字");
  assert.equal(showChanges({ ...stage, count: 1 }).notes.items[0].text, "新文字");
  assert.deepEqual(showChanges({ ...stage, count: 2, compare: true }), {});
  const before = { kind: "draft", blocks: [{ id: "a", text: "旧段" }] };
  const draft = {
    content: {
      kind: "draft",
      blocks: [
        { id: "a", text: "新段" },
        { id: "b", text: "新增" },
      ],
    },
    steps: [
      { operation: "insert_after", ids: ["a", "b"] },
      { operation: "replace", ids: ["a"] },
    ],
  };
  const changed = showChanges({ original: before, proposal: draft, count: 1 }).draft;
  assert.deepEqual(
    changed.blocks.map((b) => b.text),
    ["旧段", "新增"],
  );
  assert.deepEqual(before.blocks, [{ id: "a", text: "旧段" }]);

  // #24 部分采纳预览：只选第二项时，第一项保持原样，第二项显示预演内容
  const partialNotes = showChanges({
    original,
    proposal,
    count: 2,
    selected: [1],
  }).notes;
  assert.deepEqual(
    partialNotes.items.map((m) => [m.id, m.text]),
    [
      ["a", "旧文字"],
      ["b", undefined],
    ],
  );
  const partialDraft = showChanges({
    original: before,
    proposal: draft,
    count: 2,
    selected: [1],
  }).draft;
  assert.deepEqual(
    partialDraft.blocks.map((b) => b.text),
    ["新段"],
  );
});

import { compared, changes } from "../src/studio/origin.ts";
test("对照首版只恢复同一段，拆分和新增不会冒充原文", () => {
  const old = { id: "a", text: "结论𠮷。", origin: { block_id: "blk", page: 1 } };
  const first = new Map([[old.id, old]]);
  assert.equal(compared(first, old).label, "原稿");
  assert.equal(compared(first, old, [old, { ...old, id: "split" }]).original, null);
  assert.equal(compared(first, { ...old, origin: null }).label, "新增");
  assert.equal(compared(first, { ...old, id: "b" }).original, null);
  assert.equal(compared(first, { ...old, origin: { block_id: "blk", page: 2 } }).original, null);
  const now = { ...old, text: "结论𠮸。" };
  assert.equal(compared(first, now).label, "已改写");
  assert.deepEqual(changes(old.text, now.text), {
    prefix: "结论",
    before: "𠮷",
    after: "𠮸",
    suffix: "。",
  });
  assert.deepEqual(changes("111", "11"), { prefix: "11", before: "1", after: "", suffix: "" });
});

test("原件被换掉时可提示另取已存稿，普通版本冲突不会误报换源", async () => {
  for (const code of [40914, 40404, 40913]) {
    let failed = true;
    const doc = new Replica({
      read: async () => {
        if (failed)
          throw Object.assign(new Error("原件不可用"), { code, status: Math.floor(code / 100) });
        return sample();
      },
    });
    await doc.open();
    assert.equal(doc.get().sourceUnavailable, code !== 40913);
    assert.equal(doc.get().doc, null);
    failed = false;
    await doc.open(true);
    assert.equal(doc.get().sourceUnavailable, false);
  }
});
