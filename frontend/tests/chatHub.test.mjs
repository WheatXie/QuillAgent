import assert from "node:assert/strict";
import test from "node:test";
import {
  applyDraftPrefix,
  buildSlashItems,
  canSendWithModels,
  createTurnSnapshot,
  filterAndSortSlashItems,
  filterResearchSkills,
  insertSkillMention,
  inspectTurnSnapshotDiff,
  parseSlashTrigger,
  promoteSessionDraft,
  readTurnMeta,
  resolveChatModel,
  resolveSlashKeyAction,
  stripLeadingSlashToken,
  switchSessionDraft,
} from "../src/shell/chatHubLogic.ts";

test("斜杠解析仅在开头命令词触发，不劫持路径、除号、页码和选区编辑", () => {
  assert.deepEqual(parseSlashTrigger("/", 1, 1), {
    tokenStart: 0,
    tokenEnd: 1,
    query: "",
    remainder: "",
  });
  assert.deepEqual(parseSlashTrigger("/研究 比较这两段", 3, 3), {
    tokenStart: 0,
    tokenEnd: 3,
    query: "研究",
    remainder: " 比较这两段",
  });
  // 光标已经移入正文，不劫持编辑
  assert.equal(parseSlashTrigger("/paper 解释第二段", 10, 10), null);
  // 存在选区时不劫持复制/替换操作
  assert.equal(parseSlashTrigger("/paper", 1, 4), null);
  // 路径、注释、扩展名、数学除号、PDF 页码不触发
  for (const sample of [
    "/Users/alice/paper.pdf",
    "/api/v1/sessions",
    "//comment",
    "/note.md",
    "/c:\\docs",
    "/12",
    "a / b",
    "10/2",
    "3/12",
    "第 2/5 页",
  ]) {
    assert.equal(parseSlashTrigger(sample, sample.length, sample.length), null, sample);
  }
});

test("选中命令后剥离开头斜杠词并无损保留正文、显式 Skill 点名与自然语言预填", () => {
  const trigger = parseSlashTrigger("/mem 解释实验结论\n第二行", 4, 4);
  assert.deepEqual(stripLeadingSlashToken("/mem 解释实验结论\n第二行", trigger), {
    text: "解释实验结论\n第二行",
    caret: 0,
  });
  // 无斜杠触发（经底部 / 按钮打开）时保留原草稿
  assert.deepEqual(stripLeadingSlashToken("原有问题", null), {
    text: "原有问题",
    caret: 4,
  });

  // 显式 @skill-name 不覆盖已有正文，也不重复插入
  assert.deepEqual(insertSkillMention("", "compare-papers"), {
    text: "@compare-papers ",
    caret: 16,
  });
  assert.deepEqual(insertSkillMention("对比表 2 的基线", "compare-papers"), {
    text: "@compare-papers 对比表 2 的基线",
    caret: 16,
  });
  assert.deepEqual(insertSkillMention("@compare-papers 对比表 2", "compare-papers"), {
    text: "@compare-papers 对比表 2",
    caret: 21,
  });

  // /批注 /绘画 /改稿 预填不覆盖原正文且幂等
  const emptyAnnotated = "请帮我批注当前论文：";
  assert.deepEqual(applyDraftPrefix("", "请帮我批注当前论文："), {
    text: emptyAnnotated,
    caret: emptyAnnotated.length,
  });
  const annotatedDraft = "请帮我批注当前论文：重点看图 3";
  assert.deepEqual(applyDraftPrefix("重点看图 3", "请帮我批注当前论文："), {
    text: annotatedDraft,
    caret: annotatedDraft.length,
  });
  assert.deepEqual(applyDraftPrefix(annotatedDraft, "请帮我批注当前论文："), {
    text: annotatedDraft,
    caret: annotatedDraft.length,
  });
  // 含 UTF-16 代理对字符时，光标位置按期望字符串自身 UTF-16 长度落在完整句尾
  const surrogateDraft = "请帮我批注当前论文：重点看图 3 🔬";
  assert.ok(surrogateDraft.length > Array.from(surrogateDraft).length);
  assert.deepEqual(applyDraftPrefix("重点看图 3 🔬", "请帮我批注当前论文："), {
    text: surrogateDraft,
    caret: surrogateDraft.length,
  });
  assert.deepEqual(applyDraftPrefix(surrogateDraft, "请帮我批注当前论文："), {
    text: surrogateDraft,
    caret: surrogateDraft.length,
  });
});

test("项目技能仅保留已启用且适用研究的条目，中英文搜索、上下文排序与空清单提示准确", () => {
  const rawSkills = [
    {
      name: "compare-papers",
      description: "横向比较多篇论文的实验设计",
      instructions: "对比表格",
      enabled: true,
      scenes: ["research"],
      always: false,
      triggers: ["横向对比"],
    },
    {
      name: "disabled-research",
      description: "未启用",
      instructions: "x",
      enabled: false,
      scenes: ["research"],
      always: false,
      triggers: [],
    },
    {
      name: "notes-only",
      description: "仅批注",
      instructions: "x",
      enabled: true,
      scenes: ["notes"],
      always: false,
      triggers: [],
    },
  ];
  assert.deepEqual(
    filterResearchSkills(rawSkills).map((item) => item.name),
    ["compare-papers"],
  );

  // 未打开论文且有项目文件时，全项目应排在不可用的当前论文之前
  const items = buildSlashItems({
    scope: "file",
    mode: "agent",
    paperName: null,
    fileCount: 3,
    team: false,
    memoryEnabled: true,
    memoryHasBrief: false,
    skills: rawSkills,
    skillsStatus: "ready",
  });
  assert.equal(filterAndSortSlashItems(items, "paper")[0].action.kind, "scope");
  for (const cmd of ["papers", "mcp"]) {
    const item = filterAndSortSlashItems(items, cmd)[0];
    assert.deepEqual(item.action, { kind: "open-" + cmd });
    const draft = item.command + " 这是草稿";
    const pos = item.command.length;
    assert.equal(
      stripLeadingSlashToken(draft, parseSlashTrigger(draft, pos, pos)).text,
      "这是草稿",
    );
  }
  const defaultOrder = filterAndSortSlashItems(items, "");
  assert.ok(
    defaultOrder.findIndex((i) => i.id === "scope-project") <
      defaultOrder.findIndex((i) => i.id === "scope-paper"),
  );

  // 中英文搜索：研究、快速问答、记忆、协作核对、技能触发词、批注/绘画/改稿
  assert.equal(filterAndSortSlashItems(items, "快速问答")[0]?.id, "mode-quick");
  assert.equal(filterAndSortSlashItems(items, "quick")[0]?.id, "mode-quick");
  assert.equal(filterAndSortSlashItems(items, "记忆")[0]?.id, "capability-memory");
  assert.equal(filterAndSortSlashItems(items, "协作")[0]?.id, "capability-team");
  assert.equal(filterAndSortSlashItems(items, "横向对比")[0]?.id, "skill-compare-papers");
  assert.equal(filterAndSortSlashItems(items, "批注")[0]?.id, "action-annotate");
  assert.equal(filterAndSortSlashItems(items, "绘画")[0]?.id, "action-draw");
  assert.equal(filterAndSortSlashItems(items, "改稿")[0]?.id, "action-edit");

  // 未知命令返回空数组，供界面轻提示并允许原文发送
  assert.deepEqual(filterAndSortSlashItems(items, "does-not-exist"), []);

  // 无可用研究技能时给出真实配置引导项，不编造演示技能
  const emptySkillItems = buildSlashItems({
    scope: "project",
    mode: "agent",
    paperName: "demo.pdf",
    fileCount: 2,
    team: false,
    memoryEnabled: true,
    memoryHasBrief: true,
    skills: [],
    skillsStatus: "ready",
  });
  const setupItem = filterAndSortSlashItems(emptySkillItems, "技能")[0];
  assert.equal(setupItem?.id, "skill-setup");
  assert.equal(setupItem?.action.kind, "open-skill-settings");
  assert.match(setupItem?.description ?? "", /设置 → 项目 Skill/);
});

test("键盘导航与中文输入法组合：组合期不误发不截字，未知命令 Enter 原文发送", () => {
  // 中文输入法组合期拦截 Enter/Tab/Escape/方向键
  for (const key of ["Enter", "Tab", "Escape", "ArrowDown", "ArrowUp"]) {
    assert.deepEqual(
      resolveSlashKeyAction({
        key,
        shiftKey: false,
        isComposing: true,
        menuOpen: true,
        itemCount: 5,
        activeIndex: 0,
        busy: false,
      }),
      { type: "ignore" },
    );
  }
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Enter",
      shiftKey: false,
      isComposing: false,
      keyCode: 229,
      menuOpen: false,
      itemCount: 0,
      activeIndex: 0,
      busy: false,
    }),
    { type: "ignore" },
  );

  // 菜单打开时上下循环、Enter/Tab 选中、Esc 仅关闭菜单不停止流
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "ArrowUp",
      shiftKey: false,
      isComposing: false,
      menuOpen: true,
      itemCount: 3,
      activeIndex: 0,
      busy: false,
    }),
    { type: "move", nextIndex: 2 },
  );
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Tab",
      shiftKey: false,
      isComposing: false,
      menuOpen: true,
      itemCount: 3,
      activeIndex: 1,
      busy: false,
    }),
    { type: "select", index: 1 },
  );
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Escape",
      shiftKey: false,
      isComposing: false,
      menuOpen: true,
      itemCount: 3,
      activeIndex: 1,
      busy: true,
    }),
    { type: "dismiss" },
  );

  // 未知命令（菜单开但 0 匹配）：Enter 作为普通文本提交，不吞掉
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Enter",
      shiftKey: false,
      isComposing: false,
      menuOpen: true,
      itemCount: 0,
      activeIndex: 0,
      busy: false,
    }),
    { type: "submit-plain" },
  );

  // 菜单关闭：普通 Enter 发送，Shift+Enter 换行，运行中 Esc 停止
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Enter",
      shiftKey: false,
      isComposing: false,
      menuOpen: false,
      itemCount: 0,
      activeIndex: 0,
      busy: false,
    }),
    { type: "submit" },
  );
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Enter",
      shiftKey: true,
      isComposing: false,
      menuOpen: false,
      itemCount: 0,
      activeIndex: 0,
      busy: false,
    }),
    { type: "passthrough" },
  );
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Escape",
      shiftKey: false,
      isComposing: false,
      menuOpen: false,
      itemCount: 0,
      activeIndex: 0,
      busy: true,
    }),
    { type: "stop" },
  );
});

test("本轮只读快照隔离：全项目保留活动文件但不锁死单篇，执行中切换只标下轮生效", () => {
  const projectSnap = createTurnSnapshot({
    scope: "project",
    mode: "agent",
    activeFileId: "f1",
    activeFileName: "heatmaps.pdf",
    team: true,
  });
  assert.equal(projectSnap.fileId, null);
  assert.equal(projectSnap.activeFileId, "f1");
  assert.equal(projectSnap.activeFileName, "heatmaps.pdf");
  assert.equal(projectSnap.team, true);

  const fileSnap = createTurnSnapshot({
    scope: "file",
    mode: "agent",
    activeFileId: "f1",
    activeFileName: "paper-a.pdf",
    team: false,
  });
  const parsed = readTurnMeta(fileSnap);
  assert.equal(parsed?.fileId, "f1");
  assert.equal(parsed?.activeFileId, "f1");

  // 运行中从当前论文切到全项目：原快照不变，仅报告下轮生效
  const diff = inspectTurnSnapshotDiff({
    activeSnap: parsed,
    nextScope: "project",
    nextMode: "agent",
    nextFileId: "f1",
    nextFileName: "paper-a.pdf",
  });
  assert.equal(diff.differs, true);
  assert.equal(diff.lockedScope, "file");
  assert.deepEqual(diff.reasons, ["全项目"]);
  assert.equal(parsed?.scope, "file");

  // 未改动时无差异
  const same = inspectTurnSnapshotDiff({
    activeSnap: parsed,
    nextScope: "file",
    nextMode: "agent",
    nextFileId: "f1",
    nextFileName: "paper-a.pdf",
  });
  assert.equal(same.differs, false);
});

test("#54 空模型列表兜底：不返回 undefined、不回落 demo 模型、历史回答安全展示", () => {
  const demo = [{ id: "claude-opus-5-5", name: "Claude Opus 5.5" }];
  const fallback = (id) => ({ id, name: id || "未配置模型" });

  // 真实模式下空模型列表不会崩溃，也不会错用 demo 模型
  const emptyResolved = resolveChatModel("", [], fallback, {
    simulated: false,
    sampleModels: demo,
  });
  assert.deepEqual(emptyResolved, { id: "", name: "未配置模型" });

  // 即使历史消息 id 碰巧撞名 demo 模型，真实模式下仍走中性兜底而非 demo
  const noDemo = resolveChatModel("claude-opus-5-5", [], fallback, {
    simulated: false,
    sampleModels: demo,
  });
  assert.deepEqual(noDemo, { id: "claude-opus-5-5", name: "claude-opus-5-5" });

  // 历史回答携带已移除的模型 id，仍保留模型名不崩
  const historic = resolveChatModel("deepseek-reasoner", [], fallback, {
    simulated: false,
    sampleModels: demo,
  });
  assert.equal(historic.name, "deepseek-reasoner");

  // 无可用模型时阻断伪发送；正常配置单模型时不拦截
  assert.equal(canSendWithModels({ simulated: false, models: [], selectedModelId: "" }), false);
  assert.equal(
    canSendWithModels({
      simulated: false,
      models: [{ id: "qwen3-32b", name: "qwen3-32b" }],
      selectedModelId: "qwen3-32b",
    }),
    true,
  );
  assert.equal(
    canSendWithModels({
      simulated: false,
      models: [{ id: "qwen3-32b", name: "qwen3-32b" }],
      selectedModelId: "",
    }),
    true,
  );
});

test("会话草稿隔离：切会话不串写正文与附件，首轮转正不丢草稿", () => {
  const store = new Map();
  const s2 = switchSessionDraft(store, "s1", "s2", {
    text: "会话一草稿",
    attachments: [{ id: "a1" }],
  });
  assert.deepEqual(s2, { text: "", attachments: [] });

  const backToS1 = switchSessionDraft(store, "s2", "s1", {
    text: "会话二草稿",
    attachments: [],
  });
  assert.deepEqual(backToS1, {
    text: "会话一草稿",
    attachments: [{ id: "a1" }],
  });

  // 草稿会话转正为服务端 sessionId 时保留原草稿
  store.set("chat-new", { text: "追问草稿", attachments: [] });
  promoteSessionDraft(store, "chat-new", "sess-real-1");
  assert.equal(store.has("chat-new"), false);
  assert.deepEqual(store.get("sess-real-1"), { text: "追问草稿", attachments: [] });
});

test("斜杠 /timeline 定位任务时间线，中英文匹配、状态徽标与未发草稿无损保留", () => {
  const idleItems = buildSlashItems({
    scope: "file",
    mode: "agent",
    paperName: "paper.pdf",
    fileCount: 2,
    team: false,
    memoryEnabled: true,
    memoryHasBrief: false,
    hasTimeline: false,
    timelineRunning: false,
    skills: [],
    skillsStatus: "ready",
  });
  const idleEntry = filterAndSortSlashItems(idleItems, "timeline")[0];
  assert.equal(idleEntry?.id, "capability-timeline");
  assert.equal(idleEntry?.action.kind, "open-timeline");
  assert.equal(idleEntry?.available, false);
  assert.equal(idleEntry?.badge, "暂无记录");

  const activeItems = buildSlashItems({
    scope: "project",
    mode: "agent",
    paperName: "paper.pdf",
    fileCount: 2,
    team: false,
    memoryEnabled: true,
    memoryHasBrief: false,
    hasTimeline: true,
    timelineRunning: true,
    skills: [],
    skillsStatus: "ready",
  });
  for (const query of ["timeline", "时间线", "过程", "trace"]) {
    const matched = filterAndSortSlashItems(activeItems, query)[0];
    assert.equal(matched?.id, "capability-timeline", query);
    assert.equal(matched?.available, true, query);
    assert.equal(matched?.badge, "进行中", query);
  }

  // 输入 /timeline 后仍保留后面未发草稿；通过 / 按钮打开时也完整保留草稿
  const draft = "/timeline 保留这段未发草稿\n第二行";
  const trigger = parseSlashTrigger(draft, 9, 9);
  assert.deepEqual(stripLeadingSlashToken(draft, trigger), {
    text: "保留这段未发草稿\n第二行",
    caret: 0,
  });
  assert.deepEqual(stripLeadingSlashToken("已有草稿内容", null), {
    text: "已有草稿内容",
    caret: 6,
  });
});
