import assert from "node:assert/strict";
import test from "node:test";
import { api } from "../src/api.ts";
import {
  buildApprovalDecisionPayload,
  buildManualAcceptPayload,
  buildReadingContextPayload,
  committedNoteSteps,
  evaluateVisualConsentGuard,
  formatStepNumbers,
  groupSteps,
  initialStepSelection,
  isRetryableSelectionError,
  linkedStepIndices,
  normalizeAcceptedSteps,
  parseAcceptedStepsReceipt,
  parseStudioPreview,
  resolveStudioApprovalOutcome,
  resolveVisionForModelForm,
  stripVisualFromMeta,
  studioPreviewTarget,
  supportsStepSelection,
  toggleAttachedMark,
  toggleStepSelection,
  validateReadingContextBinding,
  validateVisualBox,
} from "../src/shell/readingContext.ts";

const HASH = "a".repeat(64);
const PROPOSAL_ID = "0123456789abcdef0123456789abcdef";

function makeBinding(overrides = {}) {
  return {
    fileId: "f1",
    fileName: "synthetic-paper.pdf",
    isPdf: true,
    page: 2,
    sourceHash: HASH,
    notesVersion: 3,
    selection: null,
    selectedMarks: [],
    visualAllowOnce: false,
    ...overrides,
  };
}

test("#17 最小 reading_context 载荷：仅页码免版本，选区必传 source_hash，多选额外必传 notes_version", () => {
  // 1) 无选区、无多选时只传 page，不要求版本，支持直接自然语言读取批注层
  const autoRead = buildReadingContextPayload({
    binding: makeBinding({ sourceHash: null, notesVersion: null, page: 1 }),
    mode: "agent",
    modelSupportsVision: false,
  });
  assert.deepEqual(autoRead, {
    active_file_id: "f1",
    reading_context: { page: 1 },
  });

  // 2) 有选区但缺 source_hash 时不发送非法选区；有 source_hash 时带 source_hash 与 selection
  const missingHash = buildReadingContextPayload({
    binding: makeBinding({
      sourceHash: null,
      selection: {
        page: 2,
        quote: "threshold",
        box: [0.1, 0.2, 0.5, 0.4],
        nativeRotation: 0,
        pageWidth: 612,
        pageHeight: 792,
      },
    }),
    mode: "agent",
    modelSupportsVision: false,
  });
  assert.equal("selection" in missingHash.reading_context, false);

  const withSelection = buildReadingContextPayload({
    binding: makeBinding({
      notesVersion: null,
      selection: {
        page: 2,
        quote: "threshold",
        box: [0.1, 0.2, 0.5, 0.4],
        nativeRotation: 0,
        pageWidth: 612,
        pageHeight: 792,
      },
    }),
    mode: "agent",
    modelSupportsVision: false,
  });
  assert.deepEqual(withSelection, {
    active_file_id: "f1",
    reading_context: {
      page: 2,
      source_hash: HASH,
      selection: { page: 2, quote: "threshold", box: [0.1, 0.2, 0.5, 0.4] },
    },
  });

  // 3) 多选标注额外必传 notes_version，且去重、不传整份图层内容
  const withMarks = buildReadingContextPayload({
    binding: makeBinding({
      selectedMarks: [
        { id: "a", page: 1, kind: "ellipse", ink: "rose", label: "红圈" },
        { id: "b", page: 1, kind: "ellipse", ink: "azure", label: "蓝圈" },
        { id: "a", page: 1, kind: "ellipse", ink: "rose", label: "重复" },
      ],
    }),
    mode: "agent",
    modelSupportsVision: false,
  });
  assert.deepEqual(withMarks, {
    active_file_id: "f1",
    reading_context: {
      page: 2,
      source_hash: HASH,
      notes_version: 3,
      selected_ids: ["a", "b"],
    },
  });

  // 4) 显式 mode=rag 与 Markdown 文件均不附带 PDF reading_context
  assert.deepEqual(
    buildReadingContextPayload({
      binding: makeBinding(),
      mode: "rag",
      modelSupportsVision: true,
    }),
    {},
  );
  assert.deepEqual(
    buildReadingContextPayload({
      binding: makeBinding({ isPdf: false, fileName: "notes.md" }),
      mode: "agent",
      modelSupportsVision: true,
    }),
    {},
  );
});

test("#52 单框单轮读图门限：面积 ≤25%、单边 ≤1024px、原生旋转角、未授权/无能力/歧义/续跑/重试均拦截", () => {
  const smallSelection = {
    page: 2,
    box: [0.1, 0.2, 0.4, 0.5],
    nativeRotation: 90,
    pageWidth: 612,
    pageHeight: 792,
  };

  // 面积 0.09 <= 0.25，90° 旋转后尺寸仍在 1024px 内
  const check = validateVisualBox(smallSelection);
  assert.equal(check.ok, true);
  assert.equal(check.rotation, 90);
  assert.equal(check.scale, 1);

  // 面积 > 25% 拒绝
  const huge = validateVisualBox({
    page: 1,
    box: [0.05, 0.05, 0.7, 0.7],
    nativeRotation: 0,
    pageWidth: 612,
    pageHeight: 792,
  });
  assert.equal(huge.ok, false);
  assert.equal(huge.reason, "too_large");

  // 超宽页面在 scale=1 超 1024px 但降到 [0.5, 1) 可满足时自动约束 scale
  const wideCheck = validateVisualBox({
    page: 1,
    box: [0.0, 0.0, 0.5, 0.2],
    nativeRotation: 0,
    pageWidth: 3000,
    pageHeight: 1000,
  });
  assert.equal(wideCheck.ok, true);
  assert.ok(wideCheck.scale >= 0.5 && wideCheck.scale < 1);

  // 模型未声明 supports_vision 时禁止授权
  const noCap = evaluateVisualConsentGuard({
    binding: makeBinding({ selection: smallSelection, visualAllowOnce: true }),
    modelSupportsVision: false,
    chatMode: "agent",
  });
  assert.equal(noCap.allowed, false);
  assert.equal(noCap.reason, "no_capability");

  // 多标注歧义时禁止授权
  const multi = evaluateVisualConsentGuard({
    binding: makeBinding({
      selection: smallSelection,
      selectedMarks: [
        { id: "m1", page: 2, kind: "box", ink: "azure", label: "一" },
        { id: "m2", page: 2, kind: "box", ink: "rose", label: "二" },
      ],
    }),
    modelSupportsVision: true,
    chatMode: "agent",
  });
  assert.equal(multi.allowed, false);
  assert.equal(multi.reason, "multiple_marks");

  // 授权完整满足时仅附带单框单轮 visual，并强制 page === selection.page
  const allowed = buildReadingContextPayload({
    binding: makeBinding({ page: 1, selection: smallSelection, visualAllowOnce: true }),
    mode: "agent",
    modelSupportsVision: true,
  });
  assert.equal(allowed.reading_context.page, 2);
  assert.deepEqual(allowed.reading_context.visual, {
    allow_once: true,
    rotation: 90,
    scale: 1,
  });

  // 续跑 resumeId 绝不携带 visual
  const resumed = buildReadingContextPayload({
    binding: makeBinding({ selection: smallSelection, visualAllowOnce: true }),
    mode: "agent",
    resumeId: "pause-1",
    modelSupportsVision: true,
  });
  assert.equal("visual" in resumed.reading_context, false);

  // 重试剥离一次性读图授权
  const stripped = stripVisualFromMeta({
    scope: "file",
    readingBinding: makeBinding({ selection: smallSelection, visualAllowOnce: true }),
    readingContext: { page: 2, visual: { allow_once: true, rotation: 90, scale: 1 } },
  });
  assert.equal(stripped.readingBinding.visualAllowOnce, false);
  assert.equal("visual" in stripped.readingContext, false);
});

test("#52 视觉设置按模型与地址绑定，绝不继承旧授权", () => {
  const base = {
    savedBaseUrl: "https://api.example.com/v1",
    savedModel: "vision-model",
    savedSupportsVision: true,
    explicitOverride: null,
  };
  assert.equal(
    resolveVisionForModelForm({
      ...base,
      currentBaseUrl: "https://api.example.com/v1",
      currentModel: "vision-model",
    }),
    true,
  );
  // 换模型默认关闭
  assert.equal(
    resolveVisionForModelForm({
      ...base,
      currentBaseUrl: "https://api.example.com/v1",
      currentModel: "text-only-model",
    }),
    false,
  );
  // 换接口地址默认关闭
  assert.equal(
    resolveVisionForModelForm({
      ...base,
      currentBaseUrl: "https://other.example.com/v1",
      currentModel: "vision-model",
    }),
    false,
  );
});

test("#150 仅定位明确的图示轮廓，其他预演沿用页码和范围", () => {
  const preview = { file_id: "f2", kind: "notes" };
  const box = [0.1, 0.2, 0.4, 0.3];
  const step = { operation: "draw", page: 2, box, shape: "ellipse", ink: "rose", after: "备注" };
  for (const shape of ["ellipse", "box"]) {
    assert.deepEqual(studioPreviewTarget(preview, { ...step, shape }), {
      fileId: "f2",
      kind: "notes",
      page: 2,
      box,
      outline: { shape, ink: "rose" },
    });
  }
  for (const patch of [
    { operation: "annotate" },
    { shape: "arrow" },
    { page: null },
    { box: null },
    { box: [0, 0, 0, 1] },
  ]) {
    assert.equal(studioPreviewTarget(preview, { ...step, ...patch }).outline, undefined);
  }
  assert.equal(studioPreviewTarget({ ...preview, kind: "draft" }, step).outline, undefined);
});

test("#17 propose_studio 预演安全校验与审批终态严格以 tool_result.ok 为准", () => {
  const valid = parseStudioPreview({
    proposal_id: PROPOSAL_ID,
    file_id: "f1",
    kind: "notes",
    version: 3,
    expires_at: "2026-12-29T12:00:00+00:00",
    steps: [
      {
        operation: "draw",
        ids: ["m1"],
        page: 1,
        before: "",
        after: "box",
        box: [0.1, 0.2, 0.4, 0.3],
        shape: "box",
        ink: "rose",
      },
    ],
  });
  assert.ok(valid);
  assert.equal(valid.steps[0].shape, "box");

  // 含凭据、路径或推理标记的不安全预演整份拒收
  assert.equal(
    parseStudioPreview({
      proposal_id: PROPOSAL_ID,
      file_id: "f1",
      kind: "notes",
      version: 3,
      expires_at: "2026-12-29T12:00:00+00:00",
      steps: [
        {
          operation: "annotate",
          ids: ["m1"],
          page: 1,
          before: "",
          after: "leak sk-1234567890abcdef",
        },
      ],
    }),
    null,
  );

  // approved 尚未收到 tool_result 不能写为已采纳
  const waiting = resolveStudioApprovalOutcome({ status: "approved", expired: false });
  assert.equal(waiting.tone, "waiting_receipt");
  assert.doesNotMatch(waiting.message, /已采纳|已写入/);

  // tool_result.ok === true 才确认写入
  const applied = resolveStudioApprovalOutcome({
    status: "approved",
    expired: false,
    result: { ok: true },
  });
  assert.equal(applied.tone, "success");
  assert.equal(applied.badge, "已采纳");

  // 版本冲突返回可重载恢复指引
  const conflict = resolveStudioApprovalOutcome({
    status: "approved",
    expired: false,
    result: { ok: false, error: "studio_conflict" },
  });
  assert.equal(conflict.tone, "danger");
  assert.equal(conflict.canReloadLayer, true);

  // 过期拦截
  const expired = resolveStudioApprovalOutcome({ status: "pending", expired: true });
  assert.equal(expired.tone, "warning");
  assert.equal(expired.badge, "已过期");

  // 多标注切换上限与去重
  let marks = [];
  marks = toggleAttachedMark(marks, { id: "a", page: 1, kind: "box", ink: "rose", label: "一" });
  marks = toggleAttachedMark(marks, { id: "b", page: 1, kind: "box", ink: "azure", label: "二" });
  assert.deepEqual(
    marks.map((m) => m.id),
    ["a", "b"],
  );
  marks = toggleAttachedMark(marks, { id: "a", page: 1, kind: "box", ink: "rose", label: "一" });
  assert.deepEqual(
    marks.map((m) => m.id),
    ["b"],
  );
});

test("#17/#52 streamTurn 线协议透传 active_file_id 与 reading_context，rag/resume 剥离 visual", async (t) => {
  const sent = [];
  t.mock.method(globalThis, "fetch", async (_path, init) => {
    sent.push(JSON.parse(init.body));
    return new Response(
      new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode('data: {"type":"text","delta":"ok"}\n\n'));
          controller.close();
        },
      }),
    );
  });

  const rc = {
    source_hash: HASH,
    notes_version: 3,
    page: 2,
    selection: { page: 2, quote: "threshold", box: [0.1, 0.2, 0.5, 0.4] },
    selected_ids: ["a", "b"],
    visual: { allow_once: true, rotation: 0, scale: 1 },
  };

  await Array.fromAsync(
    api.streamTurn("sid", {
      content: "解释这两处批注",
      scope: "project",
      mode: "agent",
      active_file_id: "f1",
      reading_context: rc,
    }),
  );
  assert.equal(sent[0].active_file_id, "f1");
  assert.deepEqual(sent[0].reading_context, rc);
  assert.equal("file_id" in sent[0], false);

  await Array.fromAsync(
    api.streamTurn("sid", {
      content: "继续",
      scope: "project",
      mode: "agent",
      resume_id: "p1",
      active_file_id: "f1",
      reading_context: rc,
    }),
  );
  assert.equal("visual" in sent[1].reading_context, false);

  await Array.fromAsync(
    api.streamTurn("sid", {
      content: "快速查一下",
      scope: "project",
      mode: "rag",
      active_file_id: "f1",
      reading_context: rc,
    }),
  );
  assert.equal("reading_context" in sent[2], false);
});

test("#17/#52 显式选区或标记缺失来源哈希/版本时明确拦停提示，绝不悄悄丢弃选区", () => {
  const boxSelection = {
    page: 1,
    box: [0.1, 0.2, 0.3, 0.4],
    nativeRotation: 0,
    pageWidth: 612,
    pageHeight: 792,
  };
  // 未选区也未选标记时允许免哈希直接发问
  assert.deepEqual(
    validateReadingContextBinding({
      binding: makeBinding({ sourceHash: null, notesVersion: null }),
      mode: "agent",
    }),
    { ok: true },
  );

  // 选了框但缺 source_hash 必须报错提示，不能静默忽略
  const noHash = validateReadingContextBinding({
    binding: makeBinding({ sourceHash: null, selection: boxSelection }),
    mode: "agent",
  });
  assert.equal(noHash.ok, false);
  assert.match(noHash.message, /重新/);

  // 选了多处标记但缺 notesVersion 必须报错提示
  const noVersion = validateReadingContextBinding({
    binding: makeBinding({
      notesVersion: null,
      selectedMarks: [{ id: "m1", page: 1, kind: "box", ink: "rose", label: "红框" }],
    }),
    mode: "agent",
  });
  assert.equal(noVersion.ok, false);
  assert.match(noVersion.message, /重新选择|同步/);

  // 齐备时放行
  assert.deepEqual(
    validateReadingContextBinding({
      binding: makeBinding({
        selection: boxSelection,
        selectedMarks: [{ id: "m1", page: 1, kind: "box", ink: "rose", label: "红框" }],
      }),
      mode: "agent",
    }),
    { ok: true },
  );
});

test("#24 逐条分组校验、联选切换、部分采纳回执与旧后端兼容", () => {
  const groupedPreview = parseStudioPreview({
    proposal_id: PROPOSAL_ID,
    file_id: "f1",
    kind: "notes",
    version: 4,
    expires_at: "2026-12-29T12:00:00+00:00",
    steps: [
      {
        group: 0,
        operation: "annotate",
        ids: ["m1"],
        page: 1,
        before: "",
        after: "第一项高亮",
        shape: "highlight",
        ink: "azure",
      },
      {
        group: 0,
        operation: "reply",
        ids: ["m1"],
        page: 1,
        before: "原批注",
        after: "原批注\n\nAgent · 补充",
        shape: "note",
        ink: "azure",
      },
      {
        group: 2,
        operation: "draw",
        ids: ["m2"],
        page: 2,
        before: "",
        after: "box",
        box: [0.2, 0.2, 0.5, 0.4],
        shape: "box",
        ink: "rose",
      },
    ],
  });
  assert.ok(groupedPreview);
  assert.equal(supportsStepSelection(groupedPreview.steps), true);
  assert.deepEqual(
    groupSteps(groupedPreview.steps).map((g) => ({
      group: g.group,
      indices: g.indices,
      linked: g.linked,
    })),
    [
      { group: 0, indices: [0, 1], linked: true },
      { group: 2, indices: [2], linked: false },
    ],
  );
  assert.deepEqual(linkedStepIndices(groupedPreview.steps, 1), [0, 1]);
  assert.deepEqual(initialStepSelection(groupedPreview.steps), [0, 1, 2]);

  // 取消组内任意一项，整组 {0, 1} 联动取消，只保留第 3 项（0 基索引 2）
  const onlyThird = toggleStepSelection(groupedPreview.steps, [0, 1, 2], 1);
  assert.deepEqual(onlyThird, [2]);
  assert.equal(formatStepNumbers(onlyThird), "第 3 项");

  // 再次点组内 0 号项，整组 {0, 1} 联动恢复
  const backAll = toggleStepSelection(groupedPreview.steps, onlyThird, 0);
  assert.deepEqual(backAll, [0, 1, 2]);

  // 拆组、空集、重复、越界全部拒绝
  assert.equal(normalizeAcceptedSteps(groupedPreview.steps, [0]), null);
  assert.equal(normalizeAcceptedSteps(groupedPreview.steps, []), null);
  assert.equal(normalizeAcceptedSteps(groupedPreview.steps, [2, 2]), null);
  assert.equal(normalizeAcceptedSteps(groupedPreview.steps, [5]), null);
  assert.deepEqual(normalizeAcceptedSteps(groupedPreview.steps, [2]), [2]);

  // 非法 group 预演整份拒收（混用有/无 group 或指向非首项）
  assert.equal(
    parseStudioPreview({
      proposal_id: PROPOSAL_ID,
      file_id: "f1",
      kind: "notes",
      version: 4,
      expires_at: "2026-12-29T12:00:00+00:00",
      steps: [
        { group: 0, operation: "annotate", ids: ["m1"], page: 1, before: "", after: "a" },
        { operation: "draw", ids: ["m2"], page: 1, before: "", after: "b" },
      ],
    }),
    null,
  );
  assert.equal(
    parseStudioPreview({
      proposal_id: PROPOSAL_ID,
      file_id: "f1",
      kind: "notes",
      version: 4,
      expires_at: "2026-12-29T12:00:00+00:00",
      steps: [
        { group: 0, operation: "annotate", ids: ["m1"], page: 1, before: "", after: "a" },
        { group: 1, operation: "draw", ids: ["m2"], page: 1, before: "", after: "b" },
        { group: 1, operation: "draw", ids: ["m3"], page: 1, before: "", after: "c" },
      ],
    })?.steps[2].group,
    1,
  );

  // 旧后端无 group 时保持原整批接口（省略 accepted_steps）
  const legacyPreview = parseStudioPreview({
    proposal_id: PROPOSAL_ID,
    file_id: "f1",
    kind: "notes",
    version: 2,
    expires_at: "2026-12-29T12:00:00+00:00",
    steps: [
      { operation: "annotate", ids: ["m1"], page: 1, before: "", after: "旧版一" },
      { operation: "draw", ids: ["m2"], page: 1, before: "", after: "旧版二" },
    ],
  });
  assert.ok(legacyPreview);
  assert.equal(supportsStepSelection(legacyPreview.steps), false);
  assert.deepEqual(
    buildApprovalDecisionPayload({
      approved: true,
      steps: legacyPreview.steps,
      selectedSteps: [1],
    }),
    { approved: true },
  );
  assert.deepEqual(
    buildManualAcceptPayload({
      version: 2,
      lease: "lease-1",
      proposal_id: PROPOSAL_ID,
      steps: legacyPreview.steps,
      selectedSteps: [1],
    }),
    { version: 2, lease: "lease-1", proposal_id: PROPOSAL_ID },
  );

  // 新后端载荷构造：approved:false 绝不带 accepted_steps；拆组直接抛错不发包
  assert.deepEqual(
    buildApprovalDecisionPayload({
      approved: false,
      steps: groupedPreview.steps,
      selectedSteps: [2],
    }),
    { approved: false },
  );
  assert.deepEqual(
    buildApprovalDecisionPayload({
      approved: true,
      steps: groupedPreview.steps,
      selectedSteps: [2],
    }),
    { approved: true, accepted_steps: [2] },
  );
  assert.throws(() =>
    buildApprovalDecisionPayload({
      approved: true,
      steps: groupedPreview.steps,
      selectedSteps: [0],
    }),
  );
  assert.deepEqual(
    buildManualAcceptPayload({
      version: 4,
      lease: "lease-2",
      proposal_id: PROPOSAL_ID,
      steps: groupedPreview.steps,
      selectedSteps: [2],
    }),
    { version: 4, lease: "lease-2", proposal_id: PROPOSAL_ID, accepted_steps: [2] },
  );

  // 40970 可重选，其他 409 冲突不可重选
  assert.equal(isRetryableSelectionError({ code: 40970 }), true);
  assert.equal(isRetryableSelectionError({ code: 40915 }), false);
  assert.equal(isRetryableSelectionError(null), false);

  // approval_resolved 回执序号校验与部分采纳结果展示
  assert.deepEqual(parseAcceptedStepsReceipt([2], 3), [2]);
  assert.equal(parseAcceptedStepsReceipt([], 3), undefined);
  assert.equal(parseAcceptedStepsReceipt([1, 1], 3), undefined);
  assert.equal(parseAcceptedStepsReceipt([3], 3), undefined);

  const partialOutcome = resolveStudioApprovalOutcome({
    status: "approved",
    expired: false,
    acceptedSteps: [1],
    totalSteps: 2,
    result: { ok: true, summary: "已采纳第 2 项（1/2），原 PDF 保持不变。" },
  });
  assert.equal(partialOutcome.tone, "success");
  assert.equal(partialOutcome.badge, "部分采纳");
  assert.equal(partialOutcome.message, "已采纳第 2 项（1/2），原 PDF 保持不变。");
});

test("#24 decideApproval 线协议：批准可传 accepted_steps，省略走整批，拒绝绝不传", async (t) => {
  const sent = [];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    sent.push({ url, body: JSON.parse(init.body) });
    return new Response(JSON.stringify({ ok: true, approval_id: "apr_1", approved: true }), {
      headers: { "content-type": "application/json" },
    });
  });

  await api.decideApproval("sid", "apr_1", true, [1]);
  await api.decideApproval("sid", "apr_1", true);
  await api.decideApproval("sid", "apr_1", false, [1]);

  assert.deepEqual(sent[0], {
    url: "/api/sessions/sid/approvals/apr_1",
    body: { approved: true, accepted_steps: [1] },
  });
  assert.deepEqual(sent[1], {
    url: "/api/sessions/sid/approvals/apr_1",
    body: { approved: true },
  });
  assert.deepEqual(sent[2], {
    url: "/api/sessions/sid/approvals/apr_1",
    body: { approved: false },
  });
});

test("#247 仅返回已采纳的第二条 notes 操作及同页 Agent 标注", () => {
  const preview = parseStudioPreview({
    proposal_id: PROPOSAL_ID,
    file_id: "f1",
    kind: "notes",
    version: 4,
    expires_at: "2026-12-29T12:00:00+00:00",
    steps: [
      { operation: "annotate", ids: ["m1"], page: 1, before: "", after: "未采纳" },
      {
        operation: "draw",
        ids: ["agent-2", "cross-page", "user-2", "old-layer"],
        page: 2,
        before: "",
        after: "box",
        box: [0.1, 0.2, 0.5, 0.6],
        shape: "box",
        ink: "rose",
      },
      { operation: "reply", ids: ["m3"], page: 2, before: "", after: "非绘图动作" },
    ],
  });
  assert.ok(preview);
  const marks = [
    { id: "agent-2", page: 2, author: "agent" },
    { id: "cross-page", page: 1, author: "agent" },
    { id: "user-2", page: 2, author: "user" },
  ];
  const steps = committedNoteSteps(preview, [1], marks);
  assert.deepEqual(
    steps.map((step) => [step.operation, step.page, step.ids]),
    [["draw", 2, ["agent-2"]]],
  );
});

test("#247 无效框、错页/用户来源与非 annotate/draw 不进入已落盘步骤", () => {
  const preview = parseStudioPreview({
    proposal_id: PROPOSAL_ID,
    file_id: "f1",
    kind: "notes",
    version: 4,
    expires_at: "2026-12-29T12:00:00+00:00",
    steps: [
      { operation: "annotate", ids: ["user-1", "cross-page"], page: 1, before: "", after: "" },
      {
        operation: "draw",
        ids: ["agent-2"],
        page: 2,
        before: "",
        after: "box",
        box: [0.1, 0.2, 0.5, 0.6],
        shape: "box",
        ink: "rose",
      },
      { operation: "reply", ids: ["agent-3"], page: 2, before: "", after: "reply" },
    ],
  });
  // 无效框不能由 parser 生成，但调用边界仍须防御不可信对象。
  const untrusted = {
    ...preview,
    steps: preview.steps.map((step, index) =>
      index === 1 ? { ...step, box: [0.8, 0.2, 0.1, 0.6] } : { ...step },
    ),
  };
  assert.deepEqual(
    committedNoteSteps(
      untrusted,
      [0, 1, 2],
      [
        { id: "user-1", page: 1, author: "user" },
        { id: "cross-page", page: 2, author: "agent" },
        { id: "agent-2", page: 2, author: "agent" },
        { id: "agent-3", page: 2, author: "agent" },
      ],
    ),
    [],
  );
  assert.deepEqual(committedNoteSteps({ ...preview, kind: "draft" }, [0, 1, 2], []), []);
});
