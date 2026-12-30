import assert from "node:assert/strict";
import test from "node:test";
import {
  appendChatTurn,
  applyDraftPrefix,
  buildSlashItems,
  createTurnSnapshot,
  filterAndSortSlashItems,
  filterResearchSkills,
  insertSkillMention,
  isSlashItemDisabled,
  inspectTurnSnapshotDiff,
  parseSlashTrigger,
  moveDraftText,
  readTurnMeta,
  reaskMeta,
  resolveChatModel,
  resolveSlashKeyAction,
  selectedChatModel,
  stripLeadingSlashToken,
  updateDraftText,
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
  const fallback = (id) => ({ id, name: id || "未记录模型" });
  const configured = { id: "qwen3-32b", name: "Qwen" };
  const sameId = { id: "claude-opus-5-5", name: "自定义模型" };

  assert.deepEqual(resolveChatModel("", [], fallback), { id: "", name: "未记录模型" });
  assert.deepEqual(resolveChatModel(sameId.id, [], fallback), { id: sameId.id, name: sameId.id });
  assert.equal(resolveChatModel(sameId.id, [configured, sameId], fallback), sameId);
  assert.deepEqual(resolveChatModel("", [configured], fallback), fallback(""));
  assert.equal(
    resolveChatModel("deepseek-reasoner", [configured], fallback).name,
    "deepseek-reasoner",
  );

  assert.equal(selectedChatModel([], ""), undefined);
  assert.equal(selectedChatModel([], sameId.id), undefined);
  assert.equal(selectedChatModel([configured], ""), configured);
  assert.equal(selectedChatModel([configured], "removed"), configured);
  assert.equal(selectedChatModel([configured, sameId], sameId.id), sameId);
});

test("会话草稿隔离，发送只清空当前会话，正文和空格原样保留", () => {
  const first = updateDraftText({}, "a", "  追问一\n");
  const both = updateDraftText(first, "b", "追问二");
  assert.equal(updateDraftText(both, "b", "追问二"), both);
  assert.deepEqual(updateDraftText(both, "b", ""), { a: "  追问一\n" });
  assert.equal(both.b, "追问二");
  assert.equal(updateDraftText(first, "b", ""), first);
});

test("首轮转正迁移追问，不覆盖正式会话草稿", () => {
  const drafts = { "chat-new": "追问", other: "已有草稿" };
  assert.deepEqual(moveDraftText(drafts, "chat-new", "real"), { real: "追问", other: "已有草稿" });
  assert.deepEqual(moveDraftText(drafts, "chat-new", "other"), { other: "已有草稿" });
  assert.equal(moveDraftText(drafts, "missing", "real"), drafts);
  assert.equal(moveDraftText(drafts, "other", "other"), drafts);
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

test("#138 编辑后重新提问追加到末尾，原回答、型号和来源不受新问题失败影响", () => {
  const turn = (id, model, status = "done") => ({
    id,
    version: { prompt: "同文问题", reply: { model, status, refs: [id] } },
  });
  const old = [turn("a", "glm"), turn("b", "hy"), turn("c", "glm")];
  const edited = turn("d", "hy", "thinking");
  const next = appendChatTurn(old, edited);
  edited.version.reply.status = "error";
  assert.deepEqual(
    next.map((row) => row.id),
    ["a", "b", "c", "d"],
  );
  assert.deepEqual(next.slice(0, 3), old);
  assert.equal(next[0], old[0]);
  assert.equal(next[0].version.reply.model, "glm");
  assert.deepEqual(next[0].version.reply.refs, ["a"]);
});

test("#138 重试移走原失败项，保留同文回答和其他错误，末尾再次重试不重复", () => {
  const turn = (id, status) => ({ id, version: { prompt: "相同", reply: { status } } });
  const old = [turn("a", "error"), turn("b", "done"), turn("c", "error")];
  const failedAgain = appendChatTurn(old, turn("a", "error"));
  assert.deepEqual(
    failedAgain.map((row) => row.id),
    ["b", "c", "a"],
  );
  const success = appendChatTurn(failedAgain, turn("a", "done"));
  assert.deepEqual(success, [old[1], old[2], turn("a", "done")]);
  assert.equal(old[0].version.reply.status, "error");
});

test("#138 重问不补当前 PDF，保留原文件和页码，单次图片授权不沿用", () => {
  assert.deepEqual(reaskMeta({ fileId: null }), { fileId: null, readingBinding: null });
  assert.deepEqual(reaskMeta({ fileId: "f" }), { fileId: "f", readingBinding: null });
  const binding = { fileId: "f", page: 4, visualAllowOnce: true };
  const snapshot = { fileId: null, scope: "project", mode: "agent", readingBinding: binding };
  assert.deepEqual(reaskMeta(snapshot), {
    ...snapshot,
    readingBinding: { ...binding, visualAllowOnce: false },
  });
  assert.equal(binding.visualAllowOnce, true);
});

test("论文提问斜杠项可搜索并保留模式与草稿", () => {
  const context = {
    scope: "file",
    mode: "rag",
    paperName: "paper.pdf",
    fileCount: 1,
    team: false,
    memoryEnabled: false,
    memoryHasBrief: false,
    skills: [],
    skillsStatus: "ready",
  };
  const items = buildSlashItems(context);
  const questions = filterAndSortSlashItems(items, "提问");
  const original = "重点说明训练数据。";
  assert.equal(questions.length, 3);
  for (const [term, command] of [
    ["核心贡献", "/contributions"],
    ["方法拆解", "/method"],
    ["局限", "/limits"],
  ]) {
    const [item] = filterAndSortSlashItems(questions, term);
    assert.equal(item.command, command);
    assert.equal(isSlashItemDisabled(item), false);
    assert.equal(item.action.kind, "prefill");
    assert.equal(item.action.keepMode, true);
    const { prefix } = item.action;
    const { text } = applyDraftPrefix(original, prefix);
    assert.ok(prefix && text.endsWith(original));
    assert.equal(applyDraftPrefix(text, prefix).text, text);
  }
  const noPaper = buildSlashItems({ ...context, paperName: null });
  const disabled = filterAndSortSlashItems(noPaper, "提问");
  assert.equal(disabled.length, 3);
  assert.ok(disabled.every(isSlashItemDisabled));
});
