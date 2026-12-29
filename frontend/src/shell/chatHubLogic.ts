/**
 * 统一会话工作台（#15）的纯规则逻辑：
 * - 斜杠命令触发解析、路径/除号/页码边界隔离与草稿无损改写
 * - 按上下文可用性排序的命令清单与研究 Skill 过滤
 * - 键盘与中文输入法组合状态机
 * - 本轮冻结快照与下轮差异判定
 * - 空模型列表安全兜底（#54）与会话草稿隔离
 */
import type { ChatMode, ChatScope } from "@/api";
import type { Skill } from "./skillFile";
import { stripVisualFromMeta } from "./readingContext.ts";

/** 已提交的消息按落库顺序保留。重试仅移走同一条未保存的失败项，再排到末尾。 */
export function appendChatTurn<T extends { id: string; version: { reply: { status: string } } }>(
  thread: readonly T[],
  next: T,
): T[] {
  return [
    ...thread.filter((turn) => turn.id !== next.id || turn.version.reply.status !== "error"),
    next,
  ];
}

/** 重问只用原有快照。缺少阅读绑定时明确留空，不能借用当前页或再用一次性授权。 */
export function reaskMeta(meta: unknown): Record<string, unknown> {
  const original = stripVisualFromMeta(meta);
  return {
    fileId: null,
    readingBinding: null,
    ...(original && typeof original === "object" ? original : {}),
  };
}

export interface TurnSnapshotMeta {
  /** 当前 API 检索锁定文件：全项目范围时为 null，避免把活动文件锁成单篇过滤 */
  fileId?: string | null;
  /** 发问瞬间阅读器打开的活动文件 ID（全项目下同样保留，供界面呈现与后续 #13/#17 复用） */
  activeFileId?: string | null;
  /** 发问瞬间阅读器打开的活动文件名 */
  activeFileName?: string | null;
  scope?: ChatScope;
  mode?: ChatMode;
  savedEffort?: "fast" | "balanced" | "deep";
  team?: boolean;
}

export function createTurnSnapshot(input: {
  scope: ChatScope;
  mode: ChatMode;
  activeFileId: string | null;
  activeFileName: string | null;
  team: boolean;
}): TurnSnapshotMeta {
  return {
    fileId: input.scope === "project" ? null : input.activeFileId,
    activeFileId: input.activeFileId,
    activeFileName: input.activeFileName,
    scope: input.scope,
    mode: input.mode,
    ...(input.mode === "agent" && input.team ? { team: true } : {}),
  };
}

export function readTurnMeta(meta: unknown): TurnSnapshotMeta | null {
  if (!meta || typeof meta !== "object") return null;
  const record = meta as Record<string, unknown>;
  const parsed: TurnSnapshotMeta = {};
  if ("fileId" in record) {
    parsed.fileId = typeof record.fileId === "string" ? record.fileId : null;
  }
  if ("activeFileId" in record) {
    parsed.activeFileId = typeof record.activeFileId === "string" ? record.activeFileId : null;
  }
  if ("activeFileName" in record) {
    parsed.activeFileName =
      typeof record.activeFileName === "string" ? record.activeFileName : null;
  }
  if (record.scope === "file" || record.scope === "project") {
    parsed.scope = record.scope;
  }
  if (record.mode === "agent" || record.mode === "rag") {
    parsed.mode = record.mode;
  }
  if (
    record.savedEffort === "fast" ||
    record.savedEffort === "balanced" ||
    record.savedEffort === "deep"
  ) {
    parsed.savedEffort = record.savedEffort;
  }
  if (typeof record.team === "boolean") {
    parsed.team = record.team;
  }
  return parsed;
}

export interface SnapshotDiffResult {
  differs: boolean;
  lockedScope: ChatScope | null;
  lockedMode: ChatMode | null;
  lockedActiveFileId: string | null;
  lockedActiveFileName: string | null;
  reasons: string[];
}

/** 对比正在执行的只读快照与下一轮配置，绝不修改原快照 */
export function inspectTurnSnapshotDiff(input: {
  activeSnap: TurnSnapshotMeta | null;
  nextScope: ChatScope;
  nextMode: ChatMode;
  nextFileId: string | null;
  nextFileName: string | null;
}): SnapshotDiffResult {
  const { activeSnap, nextScope, nextMode, nextFileId, nextFileName } = input;
  if (!activeSnap) {
    return {
      differs: false,
      lockedScope: null,
      lockedMode: null,
      lockedActiveFileId: null,
      lockedActiveFileName: null,
      reasons: [],
    };
  }
  const lockedScope: ChatScope | null = activeSnap.scope ?? (activeSnap.fileId ? "file" : null);
  const lockedMode: ChatMode | null = activeSnap.mode ?? null;
  const lockedActiveFileId: string | null =
    "activeFileId" in activeSnap
      ? (activeSnap.activeFileId ?? null)
      : "fileId" in activeSnap
        ? (activeSnap.fileId ?? null)
        : null;
  const lockedActiveFileName: string | null = activeSnap.activeFileName ?? null;

  const reasons: string[] = [];
  if (lockedScope !== null && lockedScope !== nextScope) {
    reasons.push(nextScope === "project" ? "全项目" : "当前论文");
  }
  if (lockedMode !== null && lockedMode !== nextMode) {
    reasons.push(nextMode === "rag" ? "快速问答" : "研究");
  }
  if (
    lockedScope === "file" &&
    "fileId" in activeSnap &&
    (activeSnap.fileId ?? null) !== nextFileId
  ) {
    reasons.push(nextFileName ? `切换到 ${nextFileName}` : "未打开文献");
  } else if (
    lockedScope === "project" &&
    "activeFileId" in activeSnap &&
    (activeSnap.activeFileId ?? null) !== nextFileId
  ) {
    reasons.push(nextFileName ? `活动文件 ${nextFileName}` : "取消活动文件");
  }

  return {
    differs: reasons.length > 0,
    lockedScope,
    lockedMode,
    lockedActiveFileId,
    lockedActiveFileName,
    reasons,
  };
}

/* ---------------------------------------------------------- slash parsing */

export interface SlashTrigger {
  tokenStart: number;
  tokenEnd: number;
  query: string;
  remainder: string;
}

/**
 * 仅在输入开头（索引 0）且光标位于首个命令词内时识别斜杠命令：
 * - 不劫持选区编辑（selectionStart !== selectionEnd）
 * - 不劫持路径（/Users/a.pdf、/api/v1、//comment、\、:、.）
 * - 不劫持普通数学除号（a / b、10/2）或 PDF 页码比（3/12、/12）
 */
export function parseSlashTrigger(
  value: string,
  selectionStart: number,
  selectionEnd: number,
): SlashTrigger | null {
  if (selectionStart !== selectionEnd) return null;
  if (!value.startsWith("/")) return null;
  const wsIndex = value.search(/\s/);
  const tokenEnd = wsIndex === -1 ? value.length : wsIndex;
  if (selectionStart < 1 || selectionStart > tokenEnd) return null;
  const query = value.slice(1, tokenEnd);
  if (query.includes("/") || /[\\:.]/.test(query)) return null;
  if (/^\d+$/.test(query)) return null;
  return {
    tokenStart: 0,
    tokenEnd,
    query,
    remainder: value.slice(tokenEnd),
  };
}

/** 移除开头斜杠命令词，同时完整保留后续用户正文与换行 */
export function stripLeadingSlashToken(
  value: string,
  trigger: SlashTrigger | null,
): { text: string; caret: number } {
  if (!trigger) return { text: value, caret: value.length };
  const after = value.slice(trigger.tokenEnd);
  const trimmed = after.startsWith(" ") || after.startsWith("\t") ? after.slice(1) : after;
  return { text: trimmed, caret: 0 };
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** 按现有协议在草稿中加入显式 @skill-name，已有同名点名时不重复写入，且保留原有正文 */
export function insertSkillMention(
  body: string,
  skillName: string,
): { text: string; caret: number } {
  const cleanName = skillName.trim();
  if (!cleanName) return { text: body, caret: body.length };
  const mentionPattern = new RegExp(
    `(^|\\s)@${escapeRegExp(cleanName)}(?=$|\\s|[，。！？、：；,.!?;:])`,
    "i",
  );
  if (mentionPattern.test(body)) {
    return { text: body, caret: body.length };
  }
  const prefix = `@${cleanName} `;
  if (!body.trim()) {
    return { text: prefix, caret: prefix.length };
  }
  return {
    text: `${prefix}${body}`,
    caret: prefix.length,
  };
}

/** 为 /批注 /绘画 /改稿 预填自然语言前缀，绝不覆盖用户已写内容，重复选择幂等 */
export function applyDraftPrefix(body: string, prefix: string): { text: string; caret: number } {
  if (!body.trim()) {
    return { text: prefix, caret: prefix.length };
  }
  const lead = body.trimStart();
  if (lead.startsWith(prefix.trimEnd())) {
    return { text: body, caret: body.length };
  }
  const text = `${prefix}${body}`;
  return { text, caret: text.length };
}

/* --------------------------------------------------------- slash catalog */

export type SlashItemGroup = "scope" | "capability" | "skill" | "action";

export type SlashItemIcon =
  | "research"
  | "quick"
  | "paper"
  | "project"
  | "team"
  | "memory"
  | "mcp"
  | "papers"
  | "timeline"
  | "skill"
  | "annotate"
  | "draw"
  | "edit"
  | "settings";

export type SlashItemAction =
  | { kind: "mode"; mode: ChatMode }
  | { kind: "scope"; scope: ChatScope }
  | { kind: "toggle-team" }
  | { kind: "open-memory" | "open-mcp" | "open-papers" }
  | { kind: "open-timeline" }
  | { kind: "insert-skill"; name: string }
  | { kind: "open-skill-settings" }
  | { kind: "prefill"; prefix: string; keepMode?: boolean };

export interface SlashCommandItem {
  id: string;
  command: string;
  label: string;
  description: string;
  keywords: string[];
  group: SlashItemGroup;
  icon: SlashItemIcon;
  available: boolean;
  active?: boolean;
  badge?: string;
  action: SlashItemAction;
}

export type ProjectSkillsStatus = "idle" | "loading" | "ready" | "error";

export function isSlashItemDisabled(item: SlashCommandItem): boolean {
  return !item.available && item.action.kind === "prefill";
}

export interface SlashCatalogContext {
  scope: ChatScope;
  mode: ChatMode;
  paperName: string | null;
  fileCount: number;
  team: boolean;
  memoryEnabled: boolean;
  memoryHasBrief: boolean;
  /** 当前会话是否存在可打开的任务时间线记录 */
  hasTimeline?: boolean;
  /** 当前会话是否有进行中的运行 */
  timelineRunning?: boolean;
  skills: readonly Skill[];
  skillsStatus: ProjectSkillsStatus;
}

/** 仅保留当前项目中已启用且适用于研究场景的 Skill */
export function filterResearchSkills(skills: readonly Skill[]): Skill[] {
  return skills.filter((skill) => skill.enabled && skill.scenes.includes("research"));
}

export function buildSlashItems(ctx: SlashCatalogContext): SlashCommandItem[] {
  const hasPaper = Boolean(ctx.paperName);
  const researchSkills = filterResearchSkills(ctx.skills);

  const items: SlashCommandItem[] = [
    {
      id: "scope-paper",
      command: "/paper",
      label: "当前论文",
      description: ctx.paperName
        ? `只在《${ctx.paperName}》内检索作答`
        : "先在左侧打开文献，再切到单篇范围",
      keywords: ["paper", "file", "doc", "论文", "单篇", "当前论文"],
      group: "scope",
      icon: "paper",
      available: hasPaper,
      active: ctx.scope === "file",
      badge: ctx.scope === "file" ? "当前" : !hasPaper ? "未打开" : undefined,
      action: { kind: "scope", scope: "file" },
    },
    {
      id: "scope-project",
      command: "/project",
      label: "全项目",
      description:
        ctx.fileCount > 0
          ? `检索本项目的 ${ctx.fileCount} 篇文献，保留当前论文上下文`
          : "当前项目暂无文献，上传后可跨篇检索",
      keywords: ["project", "all", "项目", "全项目", "跨文献"],
      group: "scope",
      icon: "project",
      available: ctx.fileCount > 0,
      active: ctx.scope === "project",
      badge: ctx.scope === "project" ? "当前" : undefined,
      action: { kind: "scope", scope: "project" },
    },
    {
      id: "mode-research",
      command: "/research",
      label: "研究",
      description: "多步检索精读，支持记忆与项目技能",
      keywords: ["research", "agent", "研究", "研究模式", "多步", "深度"],
      group: "capability",
      icon: "research",
      available: true,
      active: ctx.mode === "agent",
      badge: ctx.mode === "agent" ? "当前" : undefined,
      action: { kind: "mode", mode: "agent" },
    },
    {
      id: "mode-quick",
      command: "/quick",
      label: "快速问答",
      description: "单轮直答，不调用工具与技能，适合快速查问",
      keywords: ["quick", "rag", "fast", "快速", "快速问答", "单轮", "问答"],
      group: "capability",
      icon: "quick",
      available: true,
      active: ctx.mode === "rag",
      badge: ctx.mode === "rag" ? "当前" : undefined,
      action: { kind: "mode", mode: "rag" },
    },
    {
      id: "capability-team",
      command: "/team",
      label: "协作核对",
      description: ctx.team ? "取消下轮协作核对" : "下轮按问题和预算分工核查依据与局限",
      keywords: ["team", "verify", "check", "协作", "核对", "协作核对", "双助手"],
      group: "capability",
      icon: "team",
      available: ctx.mode === "agent",
      active: ctx.team,
      badge: ctx.team ? "已开启" : ctx.mode === "rag" ? "切回研究" : undefined,
      action: { kind: "toggle-team" },
    },
    {
      id: "capability-memory",
      command: "/memory",
      label: "研究记忆",
      description: "管理会话记忆、项目约定与经验步骤",
      keywords: ["memory", "mem", "brief", "记忆", "会话记忆", "研究约定", "项目约定", "经验步骤"],
      group: "capability",
      icon: "memory",
      available: true,
      active: ctx.memoryEnabled && ctx.memoryHasBrief,
      badge: !ctx.memoryEnabled ? "已暂停" : ctx.memoryHasBrief ? "有约定" : undefined,
      action: { kind: "open-memory" },
    },
    {
      id: "capability-timeline",
      command: "/timeline",
      label: "任务时间线",
      description: ctx.timelineRunning
        ? "在独立浮窗查看当前进行中的逐步动作与耗时"
        : ctx.hasTimeline
          ? "打开最近一轮的独立任务时间线浮窗"
          : "当前会话暂无可查看的任务时间线记录",
      keywords: [
        "timeline",
        "trace",
        "steps",
        "log",
        "时间线",
        "任务时间线",
        "过程",
        "步骤",
        "耗时",
      ],
      group: "capability",
      icon: "timeline",
      available: Boolean(ctx.hasTimeline || ctx.timelineRunning),
      active: Boolean(ctx.timelineRunning),
      badge: ctx.timelineRunning ? "进行中" : ctx.hasTimeline ? "浮窗" : "暂无记录",
      action: { kind: "open-timeline" },
    },
    {
      id: "capability-mcp",
      command: "/mcp",
      label: "本机只读工具",
      description: "授权发现工具，核对参数后单次运行",
      keywords: ["mcp", "工具", "外部", "只读"],
      group: "capability",
      icon: "mcp",
      available: true,
      action: { kind: "open-mcp" },
    },
    {
      id: "capability-papers",
      command: "/papers",
      label: "检索 arXiv",
      description: "手动输入关键词，检索并导入论文书目",
      keywords: ["papers", "arxiv", "找论文", "检索文献"],
      group: "capability",
      icon: "papers",
      available: true,
      action: { kind: "open-papers" },
    },
  ];

  if (researchSkills.length > 0) {
    for (const skill of researchSkills) {
      items.push({
        id: `skill-${skill.name}`,
        command: `@${skill.name}`,
        label: skill.name,
        description: skill.description || "插入 @技能名，本轮按该技能指引执行",
        keywords: ["skill", "skills", "技能", "指引", "@", skill.name, ...skill.triggers],
        group: "skill",
        icon: "skill",
        available: ctx.mode === "agent",
        badge: ctx.mode === "rag" ? "切回研究" : skill.always ? "常驻技能" : "技能",
        action: { kind: "insert-skill", name: skill.name },
      });
    }
  } else {
    const emptyDesc =
      ctx.skillsStatus === "loading"
        ? "正在加载当前项目的研究技能…"
        : ctx.skillsStatus === "error"
          ? "加载失败，前往「设置 → 项目 Skill」查看"
          : "暂无已启用研究技能，前往「设置 → 项目 Skill」添加或启用";
    const emptyBadge =
      ctx.skillsStatus === "loading"
        ? "加载中"
        : ctx.skillsStatus === "error"
          ? "加载失败"
          : "去配置";
    items.push({
      id: "skill-setup",
      command: "/skill",
      label: "项目技能",
      description: emptyDesc,
      keywords: ["skill", "skills", "技能", "指引", "项目技能"],
      group: "skill",
      icon: "settings",
      available: ctx.skillsStatus !== "loading",
      badge: emptyBadge,
      action: { kind: "open-skill-settings" },
    });
  }

  items.push(
    {
      id: "action-annotate",
      command: "/annotate",
      label: "批注原文",
      description: "起草批注指令，可补充页码或段落后发送",
      keywords: ["annotate", "note", "批注", "标注", "批注原文"],
      group: "action",
      icon: "annotate",
      available: hasPaper,
      badge: !hasPaper ? "需打开论文" : undefined,
      action: { kind: "prefill", prefix: "请帮我批注当前论文：" },
    },
    {
      id: "action-draw",
      command: "/draw",
      label: "图上标注",
      description: "起草图表标注指令，可补充图号或区域后发送",
      keywords: ["draw", "figure", "plot", "绘画", "画圈", "图上标注", "框选"],
      group: "action",
      icon: "draw",
      available: hasPaper,
      badge: !hasPaper ? "需打开论文" : undefined,
      action: { kind: "prefill", prefix: "请结合当前论文图表说明需要标注的位置：" },
    },
    {
      id: "action-edit",
      command: "/edit",
      label: "改稿润色",
      description: "起草改稿润色指令，补充正文或修改要求后发送",
      keywords: ["edit", "draft", "polish", "rewrite", "改稿", "润色", "修改"],
      group: "action",
      icon: "edit",
      available: true,
      action: { kind: "prefill", prefix: "请帮我修改润色以下内容：" },
    },
  );

  const paperPrompts = [
    {
      key: "contributions",
      label: "提炼核心贡献",
      prompt: "这篇论文的核心贡献是什么？",
      keywords: ["contribution", "核心贡献", "贡献", "提炼核心贡献"],
    },
    {
      key: "method",
      label: "拆解研究方法",
      prompt: "把它的方法拆成几步讲清楚。",
      keywords: ["methodology", "方法拆解", "研究方法", "拆解研究方法"],
    },
    {
      key: "limits",
      label: "分析研究局限",
      prompt: "它有哪些局限和失败模式？",
      keywords: ["limitations", "局限", "失败模式", "分析研究局限"],
    },
  ] as const;

  for (const entry of paperPrompts) {
    items.push({
      id: `action-${entry.key}`,
      command: `/${entry.key}`,
      label: entry.label,
      description: entry.prompt,
      keywords: [entry.key, ...entry.keywords, "提问"],
      group: "action",
      icon: "paper",
      available: hasPaper,
      badge: !hasPaper ? "需打开论文" : undefined,
      action: { kind: "prefill", prefix: entry.prompt, keepMode: true },
    });
  }

  return items;
}

function matchScore(item: SlashCommandItem, query: string): number {
  const q = query.trim().toLowerCase();
  if (!q) return 1;
  const bareCommand = item.command.replace(/^[/ @]+/, "").toLowerCase();
  const label = item.label.toLowerCase();
  const desc = item.description.toLowerCase();
  const keys = item.keywords.map((k) => k.toLowerCase());

  if (bareCommand === q || label === q || keys.includes(q)) return 4;
  if (bareCommand.startsWith(q) || label.startsWith(q) || keys.some((k) => k.startsWith(q))) {
    return 3;
  }
  if (bareCommand.includes(q) || label.includes(q) || keys.some((k) => k.includes(q))) {
    return 2;
  }
  if (desc.includes(q)) return 1;
  return 0;
}

function availabilityWeight(item: SlashCommandItem): number {
  if (item.available && !item.active) return 3;
  if (item.available && item.active) return 2;
  if (!item.available && item.active) return 1;
  return 0;
}

/** 按匹配度与上下文可用性稳定排序；未知命令返回空数组以触发轻提示 */
export function filterAndSortSlashItems(
  items: readonly SlashCommandItem[],
  query: string,
): SlashCommandItem[] {
  const q = query.trim();
  const scored = items
    .map((item, index) => ({
      item,
      index,
      match: matchScore(item, q),
      contextRank: availabilityWeight(item),
    }))
    .filter((entry) => entry.match > 0);

  scored.sort((a, b) => {
    if (q && b.match !== a.match) return b.match - a.match;
    if (b.contextRank !== a.contextRank) return b.contextRank - a.contextRank;
    return a.index - b.index;
  });

  return scored.map((entry) => entry.item);
}

/* ----------------------------------------------------- keyboard + IME fsm */

export type SlashKeyAction =
  | { type: "ignore" }
  | { type: "move"; nextIndex: number }
  | { type: "select"; index: number }
  | { type: "dismiss" }
  | { type: "submit-plain" }
  | { type: "submit" }
  | { type: "steer" }
  | { type: "stop" }
  | { type: "passthrough" };

export function resolveSlashKeyAction(input: {
  key: string;
  shiftKey: boolean;
  isComposing: boolean;
  keyCode?: number;
  menuOpen: boolean;
  itemCount: number;
  activeIndex: number;
  busy: boolean;
  allowSteer?: boolean;
}): SlashKeyAction {
  if (input.isComposing || input.keyCode === 229) {
    return { type: "ignore" };
  }

  if (input.menuOpen) {
    if (input.key === "ArrowDown") {
      if (input.itemCount <= 0) return { type: "passthrough" };
      return { type: "move", nextIndex: (input.activeIndex + 1) % input.itemCount };
    }
    if (input.key === "ArrowUp") {
      if (input.itemCount <= 0) return { type: "passthrough" };
      return {
        type: "move",
        nextIndex: (input.activeIndex - 1 + input.itemCount) % input.itemCount,
      };
    }
    if (input.key === "Home" && input.itemCount > 0) {
      return { type: "move", nextIndex: 0 };
    }
    if (input.key === "End" && input.itemCount > 0) {
      return { type: "move", nextIndex: input.itemCount - 1 };
    }
    if (input.key === "Enter" && !input.shiftKey) {
      if (input.itemCount > 0) {
        const clamped = Math.max(0, Math.min(input.itemCount - 1, input.activeIndex));
        return { type: "select", index: clamped };
      }
      return input.busy ? { type: "dismiss" } : { type: "submit-plain" };
    }
    if (input.key === "Tab") {
      if (input.itemCount > 0) {
        const clamped = Math.max(0, Math.min(input.itemCount - 1, input.activeIndex));
        return { type: "select", index: clamped };
      }
      return { type: "dismiss" };
    }
    if (input.key === "Escape") {
      return { type: "dismiss" };
    }
    return { type: "passthrough" };
  }

  if (input.key === "Enter" && !input.shiftKey) {
    if (!input.busy) return { type: "submit" };
    return input.allowSteer ? { type: "steer" } : { type: "ignore" };
  }
  if (input.key === "Escape" && input.busy) {
    return { type: "stop" };
  }
  return { type: "passthrough" };
}

/* ----------------------------------------------------- #54 model fallback */

export interface BasicModel {
  id: string;
  name: string;
}

/** 历史回答只认记录的模型，缺失时也不能借用菜单首项。 */
export function resolveChatModel<T extends BasicModel>(
  id: string,
  models: readonly T[],
  fallbackFactory: (id: string) => T,
): T {
  const key = id.trim();
  if (!key) return fallbackFactory("");
  return models.find((item) => item.id === key) ?? fallbackFactory(key);
}

/** 发送时只能选用已配置的模型，原选择失效时沿用菜单的首项。 */
export function selectedChatModel<T extends BasicModel>(
  models: readonly T[],
  selectedModelId: string,
): T | undefined {
  return models.find((item) => item.id === selectedModelId) ?? models[0];
}

/* ------------------------------------------------ per-session draft store */

export function updateDraftText(drafts: Record<string, string>, id: string, text: string) {
  if ((drafts[id] ?? "") === text) return drafts;
  if (text) return { ...drafts, [id]: text };
  const next = { ...drafts };
  delete next[id];
  return next;
}

/** 首轮拿到正式会话 ID 后迁移未发送的追问，保留目标会话已有的草稿。 */
export function moveDraftText(drafts: Record<string, string>, from: string, to: string) {
  if (from === to || !drafts[from]) return drafts;
  const next = { ...drafts };
  if (!next[to]) next[to] = next[from];
  delete next[from];
  return next;
}
