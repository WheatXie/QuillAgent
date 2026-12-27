import { test } from "node:test";
import assert from "node:assert/strict";
import { exportCopy, openProof } from "../src/studio/proof.ts";
import { Replica } from "../src/studio/replica.ts";

const layout = { paper: "A4", header: "综述", footer: "供审阅", paragraph_gap: 4 };
const base = { version: 7, page_count: 207, content: { kind: "draft", layout } };
const path = "/studio/draft";
const pdf = new Blob(["%PDF-1.7\nproof"], { type: "application/pdf" });
const signal = () => new AbortController().signal;
const task = (value) => ({ toPromise: () => Promise.resolve(value) });
const pages = [0, 1, 2].map((index) => ({ index, size: { width: 595, height: 842 } }));

function engine() {
  const calls = [];
  const closed = [];
  return {
    calls,
    closed,
    openDocumentBuffer({ id, content }) {
      assert.match(id, /^proof-/);
      assert.equal(content.byteLength, pdf.size);
      return task({ id, pages });
    },
    renderPage(doc, page, options) {
      const { width, height } = page.size;
      assert.ok(width * height * (options.scaleFactor * options.dpr) ** 2 <= 3_200_001);
      calls.push(page.index);
      return task(new Blob([String(page.index)]));
    },
    closeDocument(doc) {
      closed.push(doc.id);
      return task(true);
    },
  };
}

test("只导出本次保存队列确认的快照，不追加历史，下载复用打开 PDF 的同一份文件", async (t) => {
  const wait = Promise.withResolvers();
  const writes = [];
  const doc = new Replica({
    write: async (version, content) => {
      writes.push(version);
      await wait.promise;
      return { ...base, version: version + 1, content };
    },
  });
  doc.replace(base);
  const requests = t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, path + "/export/pdf");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), { version: 9 });
    return { ok: true, blob: async () => pdf };
  });
  doc.update((d) => ({ ...d, layout: { ...layout, paper: "Letter" } }));
  const exporting = exportCopy(doc, path, "pdf", signal());
  doc.update((d) => ({ ...d, layout: { ...d.layout, header: "修订版" } }));
  assert.equal(requests.mock.callCount(), 0);
  wait.resolve();
  const copy = await exporting;
  assert.equal(copy.blob, pdf);
  assert.equal(copy.version, 9);
  assert.equal(copy.layout.header, "修订版");
  assert.equal(copy.layout.paper, "Letter");
  const controller = new AbortController();
  const proof = await openProof(engine(), copy.blob, controller.signal);
  assert.equal(proof.count, 3);
  controller.abort();
  assert.equal(requests.mock.callCount(), 1);
  assert.deepEqual(writes, [7, 8]);
  assert.equal(doc.get().undo, true);
});

test("已有保存失败、版本冲突、编辑接管时都不会默默导出旧版", async (t) => {
  const requests = t.mock.method(globalThis, "fetch", () => assert.fail());
  for (const status of [409, 500]) {
    const doc = new Replica({
      write: async () => {
        throw Object.assign(Error(), { status });
      },
    });
    doc.replace(base);
    doc.update((d) => ({ ...d, layout: { ...layout, header: "修改中" } }));
    await assert.rejects(exportCopy(doc, path, "pdf"), status === 409 ? /冲突/ : /尚未保存/);
    assert.equal(doc.changed(), true);
    assert.equal(doc.get().doc.content.layout.header, "修改中");
  }
  const busy = new Replica({});
  busy.replace({ ...base, busy: true });
  await assert.rejects(exportCopy(busy, path, "pdf"), /正在进行/);
  assert.equal(requests.mock.callCount(), 0);
});

test("编辑稿预览关闭时停止后续导出，保存仍可正常完成", async (t) => {
  const wait = Promise.withResolvers();
  const doc = new Replica({ write: () => wait.promise });
  doc.replace(base);
  doc.update((d) => ({ ...d, layout: { ...layout, header: "已改" } }));
  const requests = t.mock.method(globalThis, "fetch", () => assert.fail());
  const controller = new AbortController();
  const pending = exportCopy(doc, path, "pdf", controller.signal);
  controller.abort();
  wait.resolve({ ...base, version: 8, content: doc.get().doc.content });
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(requests.mock.callCount(), 0);
  assert.equal(doc.get().doc.version, 8);
  assert.equal(doc.changed(), false);
});

test("仅缓存两页，翻回前一页不重画，关闭释放所有图片和本次 PDF", async (t) => {
  const worker = engine();
  const controller = new AbortController();
  const release = t.mock.method(URL, "revokeObjectURL");
  const proof = await openProof(worker, pdf, controller.signal);
  const first = await proof.render(0, signal());
  const second = await proof.render(1, signal());
  assert.equal(await proof.render(0, signal()), first);
  const third = await proof.render(2, signal());
  assert.deepEqual(worker.calls, [0, 1, 2]);
  assert.deepEqual(
    release.mock.calls.map((c) => c.arguments[0]),
    [second],
  );
  await assert.rejects(proof.render(3, signal()), /页码/);
  controller.abort();
  assert.deepEqual(
    release.mock.calls.map((c) => c.arguments[0]),
    [second, first, third],
  );
  await assert.rejects(proof.render(0, signal()), { name: "AbortError" });
  assert.equal(worker.closed.length, 1);
});

test("退出时若引擎尚未打开文件，拿到迟到的文档句柄仍会关闭", async () => {
  const worker = engine();
  const opened = Promise.withResolvers();
  const wait = Promise.withResolvers();
  worker.openDocumentBuffer = () => {
    opened.resolve();
    return task(wait.promise);
  };
  const controller = new AbortController();
  const pending = openProof(worker, pdf, controller.signal);
  await opened.promise;
  controller.abort();
  wait.resolve({ id: "late", pages });
  await assert.rejects(pending, { name: "AbortError" });
  assert.deepEqual(worker.closed, ["late"]);
});

test("连续切页和退出取消正在绘制的页，迟到的栅格图不会覆盖当前页", async (t) => {
  const worker = engine();
  const controller = new AbortController();
  const create = t.mock.method(URL, "createObjectURL");
  const proof = await openProof(worker, pdf, controller.signal);
  const cancel = t.mock.fn();
  worker.renderPage = () => ({ ...task(new Blob(["late"])), abort: cancel });
  const page = new AbortController();
  const one = proof.render(0, page.signal);
  page.abort();
  const two = proof.render(1, signal());
  controller.abort();
  await assert.rejects(one, { name: "AbortError" });
  await assert.rejects(two, { name: "AbortError" });
  assert.equal(cancel.mock.callCount(), 2);
  assert.equal(create.mock.callCount(), 0);
  assert.equal(worker.closed.length, 1);
});

test("单页解码失败后，重试丢弃损坏的内容并重绘这一页", async () => {
  const worker = engine();
  const controller = new AbortController();
  const proof = await openProof(worker, pdf, controller.signal);
  const first = await proof.render(0, signal());
  const bad = await proof.render(1, signal());
  proof.discard(1);
  assert.notEqual(await proof.render(1, signal()), bad);
  assert.equal(await proof.render(0, signal()), first);
  assert.deepEqual(worker.calls, [0, 1, 1]);
  controller.abort();
});

test("导出中的请求收到关闭信号，批注副本仍沿用原路由", async (t) => {
  const waiting = Promise.withResolvers();
  const controller = new AbortController();
  const doc = new Replica({});
  doc.replace(base);
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (url === path + "/export/pdf") {
      assert.equal(options.signal, controller.signal);
      waiting.resolve();
      return new Promise((_, reject) => {
        options.signal.addEventListener("abort", () => reject(options.signal.reason));
      });
    }
    assert.equal(url, "/studio/notes/pdf");
    assert.deepEqual(JSON.parse(options.body), { version: 7 });
    return { ok: true, blob: async () => pdf };
  });
  const pending = exportCopy(doc, path, "pdf", controller.signal);
  await waiting.promise;
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
  doc.replace({ ...base, content: { kind: "notes", marks: [] } });
  const copy = await exportCopy(doc, "/studio/notes", "pdf");
  assert.equal(copy.layout, null);
  assert.equal(copy.blob, pdf);
});
