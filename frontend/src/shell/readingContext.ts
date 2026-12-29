/**
 * 统一自然对话入口（#17）与局部读图授权（#52）的纯规则逻辑：
 * - 零运行时相对导入（仅 import type），可直接在 Node 测试中导入验证
 * - 仅构造后端真实需要的 active_file_id 与最小 reading_context（绝不发送整份批注图层或截图）
 * - 严格执行单框单轮读图门限：面积 ≤25%、单边 ≤1024px、PDF 原生旋转角、scale 0.5–3、模型能力按 (base_url, model) 绑定
 * - 校验并脱敏格式化 propose_studio 预演，且严格以 tool_result.ok 判定实际落盘状态
 */
import type {
  ChatMode,
  NormalizedBox,
  ReaderSelectionInput,
  ReadingContextInput,
  StudioPreview,
  StudioPreviewOperation,
  StudioPreviewStep,
} from "@/api";

export const MAX_VISUAL_AREA = 0.25;
export const MAX_VISUAL_SIDE = 1024;
export const MIN_VISUAL_SCALE = 0.5;
export const MAX_VISUAL_SCALE = 3;
export const MAX_SELECTED_MARKS = 8;
export const MAX_SELECTION_QUOTE = 600;
export const REVIEW_SELECTION_ERROR_CODE = 40970;

const SHA256_HEX = /^[0-9a-f]{64}$/;
const PROPOSAL_ID_HEX = /^[a-f0-9]{32}$/;
const KEY_PATTERN = /^[a-zA-Z0-9_.:-]{1,96}$/;
const ISO_STAMP = /^[0-9T:.+Z-]{16,40}$/;
const PRESET_INKS = new Set(["azure", "jade", "iris", "ochre", "rose", "sea", "midnight", "coral"]);
const RGB_INK = /^#[0-9A-Fa-f]{6}$/;
const VALID_SHAPES = new Set([
  "note",
  "highlight",
  "box",
  "ellipse",
  "arrow",
  "pen",
  "line",
  "label",
]);
const VALID_OPERATIONS = new Set<StudioPreviewOperation>([
  "annotate",
  "draw",
  "illustrate",
  "diagram",
  "reply",
  "replace",
  "format",
  "layout",
  "insert_after",
]);
const UNSAFE_PREVIEW_TEXT =
  /(?:https?:\/\/|[A-Za-z]:[\\/]|(?:^|\s)[~/\\]|(?:\/[^ /]+){2,}|<think>|reasoning_content|sk-[\w-]{6,}|bearer\s+\S+|(?:api[_-]?key|password|access_token|secret)["']?\s*[:=]\s*\S+|data:image\/)/i;

export type NativeRotation = 0 | 90 | 180 | 270;

export interface AttachedMark {
  id: string;
  page: number;
  kind: string;
  ink: string;
  label: string;
  quote?: string;
  box?: NormalizedBox;
}

export interface AttachedSelection {
  page: number;
  quote?: string;
  box?: NormalizedBox;
  /** PDF 文件该页的原生旋转角（非阅读器临时旋转），供后端裁剪校验 */
  nativeRotation: NativeRotation;
  /** PDF 未旋转原页尺寸（pt） */
  pageWidth: number;
  pageHeight: number;
}

export interface ReaderBinding {
  fileId: string;
  fileName: string;
  isPdf: boolean;
  page: number;
  sourceHash: string | null;
  notesVersion: number | null;
  selection: AttachedSelection | null;
  selectedMarks: readonly AttachedMark[];
  visualAllowOnce: boolean;
}

export interface VisualBoxCheck {
  ok: boolean;
  scale?: number;
  rotation?: NativeRotation;
  areaRatio?: number;
  reason?: "no_box" | "invalid_box" | "too_large" | "too_small";
  message?: string;
}

export interface VisualConsentGuard {
  allowed: boolean;
  reason?:
    | "not_pdf"
    | "rag_mode"
    | "no_box"
    | "multiple_marks"
    | "no_capability"
    | "too_large"
    | "too_small"
    | "invalid_box";
  message?: string;
  scale?: number;
  rotation?: NativeRotation;
}

export function normalizeNativeRotation(degrees: number): NativeRotation {
  if (!Number.isFinite(degrees)) return 0;
  const wrapped = (((Math.round(degrees / 90) * 90) % 360) + 360) % 360;
  if (wrapped === 90) return 90;
  if (wrapped === 180) return 180;
  if (wrapped === 270) return 270;
  return 0;
}

function isUnknownArray(value: unknown): value is readonly unknown[] {
  return Array.isArray(value);
}

export function isValidBox(box: unknown): box is NormalizedBox {
  if (!isUnknownArray(box) || box.length !== 4) return false;
  const [x0, y0, x1, y1] = box;
  if (
    typeof x0 !== "number" ||
    typeof y0 !== "number" ||
    typeof x1 !== "number" ||
    typeof y1 !== "number" ||
    !Number.isFinite(x0) ||
    !Number.isFinite(y0) ||
    !Number.isFinite(x1) ||
    !Number.isFinite(y1)
  ) {
    return false;
  }
  return x0 >= 0 && y0 >= 0 && x1 <= 1 && y1 <= 1 && x0 < x1 && y0 < y1;
}

export function roundBox(box: NormalizedBox): NormalizedBox {
  const clamp = (v: number) => Math.round(Math.min(1, Math.max(0, v)) * 100000) / 100000;
  const x0 = clamp(Math.min(box[0], box[2]));
  const y0 = clamp(Math.min(box[1], box[3]));
  const x1 = clamp(Math.max(box[0], box[2]));
  const y1 = clamp(Math.max(box[1], box[3]));
  return [x0, y0, x1, y1];
}

/**
 * 校验单框是否满足后端局部读图约束（vision.py）：
 * - 框面积 ≤ 25%
 * - 旋转后的裁剪像素尺寸单边 ≤ 1024px 且非空
 * - scale 落在 [0.5, 3] 像素/pt
 */
export function validateVisualBox(selection: AttachedSelection | null): VisualBoxCheck {
  if (!selection?.box) {
    return { ok: false, reason: "no_box", message: "请先在当前页框选一个具体区域" };
  }
  if (!isValidBox(selection.box)) {
    return { ok: false, reason: "invalid_box", message: "选区需要有效面积，请重新框选" };
  }
  const [x0, y0, x1, y1] = selection.box;
  const areaRatio = (x1 - x0) * (y1 - y0);
  if (areaRatio > MAX_VISUAL_AREA) {
    return {
      ok: false,
      areaRatio,
      reason: "too_large",
      message: "框选面积超过页面 25%，请缩小选区后再允许读图",
    };
  }
  const pageWidth =
    Number.isFinite(selection.pageWidth) && selection.pageWidth > 0 ? selection.pageWidth : 612;
  const pageHeight =
    Number.isFinite(selection.pageHeight) && selection.pageHeight > 0 ? selection.pageHeight : 792;
  const rotation = normalizeNativeRotation(selection.nativeRotation);
  // 与后端 paper.rotated_box 对齐：90° / 270° 时宽高互换
  const clipX0 =
    rotation === 90
      ? (1 - y1) * pageHeight
      : rotation === 180
        ? (1 - x1) * pageWidth
        : rotation === 270
          ? y0 * pageHeight
          : x0 * pageWidth;
  const clipX1 =
    rotation === 90
      ? (1 - y0) * pageHeight
      : rotation === 180
        ? (1 - x0) * pageWidth
        : rotation === 270
          ? y1 * pageHeight
          : x1 * pageWidth;
  const clipY0 =
    rotation === 90
      ? x0 * pageWidth
      : rotation === 180
        ? (1 - y1) * pageHeight
        : rotation === 270
          ? (1 - x1) * pageWidth
          : y0 * pageHeight;
  const clipY1 =
    rotation === 90
      ? x1 * pageWidth
      : rotation === 180
        ? (1 - y0) * pageHeight
        : rotation === 270
          ? (1 - x0) * pageWidth
          : y1 * pageHeight;

  const widthPt = Math.max(0, clipX1 - clipX0);
  const heightPt = Math.max(0, clipY1 - clipY0);
  const maxSidePt = Math.max(widthPt, heightPt);
  if (maxSidePt <= 0) {
    return { ok: false, reason: "too_small", message: "选区过小，请重新框选" };
  }

  let scale = 1;
  if (maxSidePt * scale > MAX_VISUAL_SIDE) {
    scale = Math.floor((MAX_VISUAL_SIDE / maxSidePt) * 100) / 100;
  }
  if (scale < MIN_VISUAL_SCALE) {
    return {
      ok: false,
      areaRatio,
      reason: "too_large",
      message: "选区单边超出 1024px 限制，请缩小选区",
    };
  }
  scale = Math.min(MAX_VISUAL_SCALE, Math.max(MIN_VISUAL_SCALE, scale));

  const pxWidth = Math.floor(clipX1 * scale) - Math.ceil(clipX0 * scale);
  const pxHeight = Math.floor(clipY1 * scale) - Math.ceil(clipY0 * scale);
  if (pxWidth <= 0 || pxHeight <= 0) {
    return { ok: false, areaRatio, reason: "too_small", message: "选区过小，请重新框选" };
  }
  if (Math.max(pxWidth, pxHeight) > MAX_VISUAL_SIDE) {
    return {
      ok: false,
      areaRatio,
      reason: "too_large",
      message: "选区单边超出 1024px 限制，请缩小选区",
    };
  }
  return { ok: true, scale, rotation, areaRatio };
}

/** 评估当前上下文是否允许打开单框单轮局部读图授权 */
export function evaluateVisualConsentGuard(input: {
  binding: ReaderBinding | null;
  modelSupportsVision: boolean;
  chatMode: ChatMode;
}): VisualConsentGuard {
  const { binding, modelSupportsVision, chatMode } = input;
  if (!binding || !binding.isPdf) {
    return { allowed: false, reason: "not_pdf", message: "仅支持在 PDF 阅读区局部读图" };
  }
  if (chatMode === "rag") {
    return {
      allowed: false,
      reason: "rag_mode",
      message: "快速问答不支持局部读图，请切回研究模式",
    };
  }
  if (!binding.selection?.box) {
    return { allowed: false, reason: "no_box", message: "请先框选当前页的单个区域" };
  }
  if (binding.selectedMarks.length > 1) {
    return {
      allowed: false,
      reason: "multiple_marks",
      message: "同时选中了多处标记，局部读图仅支持单个明确选框",
    };
  }
  if (!modelSupportsVision) {
    return {
      allowed: false,
      reason: "no_capability",
      message: "当前模型未声明视觉能力，未发送图像；可在模型设置中开启",
    };
  }
  const boxCheck = validateVisualBox(binding.selection);
  if (!boxCheck.ok) {
    return {
      allowed: false,
      reason: boxCheck.reason ?? "invalid_box",
      message: boxCheck.message,
    };
  }
  return {
    allowed: true,
    scale: boxCheck.scale,
    rotation: boxCheck.rotation,
  };
}

/**
 * 校验用户显式附加的选区或多选标记是否具备完整版本绑定：
 * 绝不悄悄丢弃用户选区后继续发送消息，缺失时返回明确重选提示。
 */
export function validateReadingContextBinding(input: {
  binding: ReaderBinding | null;
  mode: ChatMode;
}): { ok: true } | { ok: false; message: string } {
  const { binding, mode } = input;
  if (!binding || !binding.isPdf || mode === "rag") {
    return { ok: true };
  }
  const hasSelection = Boolean(binding.selection);
  const hasMarks = binding.selectedMarks.length > 0;
  if (!hasSelection && !hasMarks) {
    return { ok: true };
  }
  const hasValidHash = Boolean(binding.sourceHash && SHA256_HEX.test(binding.sourceHash));
  if (!hasValidHash) {
    return {
      ok: false,
      message: "未能读取当前文献的版本哈希，暂未发送。请重新载入或重新选择选区/标记后再试。",
    };
  }
  if (hasMarks) {
    const hasValidNotesVersion =
      typeof binding.notesVersion === "number" &&
      Number.isInteger(binding.notesVersion) &&
      binding.notesVersion >= 1;
    if (!hasValidNotesVersion) {
      return {
        ok: false,
        message: "批注图层尚未同步完成，暂未发送。请等待同步或重新选择标记后再试。",
      };
    }
  }
  if (binding.selection) {
    const cleanQuote = (binding.selection.quote ?? "").trim();
    const validBox = Boolean(binding.selection.box && isValidBox(binding.selection.box));
    if (
      !Number.isInteger(binding.selection.page) ||
      binding.selection.page < 1 ||
      (!cleanQuote && !validBox)
    ) {
      return {
        ok: false,
        message: "当前选区无效，暂未发送。请重新框选后再试。",
      };
    }
  }
  return { ok: true };
}

/**
 * 构造发送给 POST /api/sessions/{sid}/turns/stream 的最小活动文件与阅读上下文载荷：
 * - Markdown 或无活动文件不附带 PDF reading_context
 * - 显式 mode=rag 不启用 reading_context
 * - 仅为定位传 page 时无需版本（source_hash / notes_version）
 * - 选区必传 source_hash；多选额外必传 notes_version
 * - 局部读图授权仅在单框、非续跑、非 rag、模型支持且用户本轮显式开启时附带，且确保 page === selection.page
 */
export function buildReadingContextPayload(input: {
  binding: ReaderBinding | null;
  mode: ChatMode;
  resumeId?: string;
  modelSupportsVision: boolean;
}): {
  active_file_id?: string;
  reading_context?: ReadingContextInput;
} {
  const { binding, mode, resumeId, modelSupportsVision } = input;
  if (!binding || !binding.isPdf || !binding.fileId.trim()) {
    return {};
  }
  if (mode === "rag") {
    return {};
  }

  const hasValidHash = Boolean(binding.sourceHash && SHA256_HEX.test(binding.sourceHash));
  const hasValidNotesVersion =
    typeof binding.notesVersion === "number" &&
    Number.isInteger(binding.notesVersion) &&
    binding.notesVersion >= 1;

  // 选区必传 source_hash
  let selectionPayload: ReaderSelectionInput | undefined;
  if (binding.selection && hasValidHash) {
    const cleanQuote = (binding.selection.quote ?? "").trim().slice(0, MAX_SELECTION_QUOTE);
    const validBox =
      binding.selection.box && isValidBox(binding.selection.box)
        ? roundBox(binding.selection.box)
        : undefined;
    if (
      Number.isInteger(binding.selection.page) &&
      binding.selection.page >= 1 &&
      (cleanQuote.length > 0 || validBox)
    ) {
      selectionPayload = {
        page: binding.selection.page,
        ...(cleanQuote ? { quote: cleanQuote } : {}),
        ...(validBox ? { box: validBox } : {}),
      };
    }
  }

  // 多选额外必传 source_hash + notes_version，去重且上限 8
  const selectedIds: string[] = [];
  if (hasValidHash && hasValidNotesVersion && binding.selectedMarks.length > 0) {
    const seen = new Set<string>();
    for (const mark of binding.selectedMarks) {
      if (KEY_PATTERN.test(mark.id) && !seen.has(mark.id)) {
        seen.add(mark.id);
        selectedIds.push(mark.id);
        if (selectedIds.length >= MAX_SELECTED_MARKS) break;
      }
    }
  }

  const pageCandidate = selectionPayload?.page ?? binding.page;
  const page = Number.isInteger(pageCandidate) && pageCandidate >= 1 ? pageCandidate : 1;

  const readingContext: ReadingContextInput = { page };
  if (selectionPayload) {
    readingContext.source_hash = binding.sourceHash!;
    readingContext.selection = selectionPayload;
  }
  if (selectedIds.length > 0) {
    readingContext.source_hash = binding.sourceHash!;
    readingContext.notes_version = binding.notesVersion!;
    readingContext.selected_ids = selectedIds;
  }

  if (!resumeId && binding.visualAllowOnce && selectionPayload?.box) {
    const guard = evaluateVisualConsentGuard({
      binding,
      modelSupportsVision,
      chatMode: mode,
    });
    if (guard.allowed && guard.scale !== undefined && guard.rotation !== undefined) {
      readingContext.page = selectionPayload.page;
      readingContext.visual = {
        allow_once: true,
        rotation: guard.rotation,
        scale: guard.scale,
      };
    }
  }

  return {
    active_file_id: binding.fileId,
    reading_context: readingContext,
  };
}

/** 重试或编辑旧回合时，剥离一次性局部读图授权，防止历史回合静默复用旧授权 */
export function stripVisualFromMeta(meta: unknown): unknown {
  if (!meta || typeof meta !== "object") return meta;
  const rec = meta as Record<string, unknown>;
  let next: Record<string, unknown> = rec;
  if (rec.readingContext && typeof rec.readingContext === "object") {
    const rc = rec.readingContext as Record<string, unknown>;
    if ("visual" in rc) {
      const rest = { ...rc };
      delete rest.visual;
      next = { ...next, readingContext: rest };
    }
  }
  if (rec.readingBinding && typeof rec.readingBinding === "object") {
    const rb = rec.readingBinding as Record<string, unknown>;
    if (rb.visualAllowOnce) {
      next = { ...next, readingBinding: { ...rb, visualAllowOnce: false } };
    }
  }
  return next;
}

/** 视觉设置按 (base_url, model) 绑定：换模型或换地址时绝不继承旧勾选 */
export function resolveVisionForModelForm(input: {
  savedBaseUrl: string;
  savedModel: string;
  savedSupportsVision: boolean;
  currentBaseUrl: string;
  currentModel: string;
  explicitOverride: { key: string; value: boolean } | null;
}): boolean {
  const savedKey = `${input.savedBaseUrl.trim()}|${input.savedModel.trim()}`;
  const currentKey = `${input.currentBaseUrl.trim()}|${input.currentModel.trim()}`;
  if (input.explicitOverride && input.explicitOverride.key === currentKey) {
    return input.explicitOverride.value;
  }
  return currentKey === savedKey ? input.savedSupportsVision : false;
}

/** 在多标注选择列表中添加或移除指定标记，保持选择顺序且不超过 8 项 */
export function toggleAttachedMark(
  list: readonly AttachedMark[],
  mark: AttachedMark,
  max = MAX_SELECTED_MARKS,
): AttachedMark[] {
  const exists = list.some((item) => item.id === mark.id);
  if (exists) {
    return list.filter((item) => item.id !== mark.id);
  }
  if (list.length >= max) {
    return [...list.slice(1), mark];
  }
  return [...list, mark];
}

/* ------------------------------------------- propose_studio preview parser */

const OPERATION_LABELS: Record<StudioPreviewOperation, string> = {
  annotate: "标注原文",
  reply: "回复批注",
  draw: "添加图示",
  diagram: "绘制关系图",
  illustrate: "手绘插画",
  replace: "修改原句",
  insert_after: "插入段落",
  format: "设置段落",
  layout: "调整版式",
};

const WORD_LABELS: Record<string, string> = {
  header: "页眉",
  footer: "页脚",
  line_height: "行距",
  spacing: "字距",
  indent: "首行缩进",
  paragraph_gap: "段后距",
  size: "字号",
  numbering: "页码",
  heading_numbers: "标题编号",
  font: "字体",
  paper: "纸张",
  preset: "模板",
  top: "上边距",
  bottom: "下边距",
  left: "左边距",
  right: "右边距",
  True: "开",
  False: "关",
  thesis: "论文",
  journal: "期刊",
  plain: "简洁",
  serif: "宋体",
  sans: "黑体",
  kai: "楷体",
  heading: "标题",
  text: "正文",
  list: "列表",
  title: "题目",
  arrow: "箭头",
  ellipse: "椭圆",
  box: "方框",
  line: "连线",
  pen: "手绘笔迹",
  note: "文字批注",
  highlight: "高亮",
  label: "行内文字",
};

export interface StudioPreviewTarget {
  fileId: string;
  kind: StudioPreview["kind"];
  page: number;
  box?: NormalizedBox | null;
  outline?: { shape: "ellipse" | "box"; ink?: string | null };
}

export function committedNoteSteps(
  preview: StudioPreview,
  accepted: number[] | undefined,
  marks: readonly { id: string; page: number; author: string }[],
): StudioPreviewStep[] {
  if (preview.kind !== "notes" || preview.steps.length === 0) return [];
  const allowed = accepted ? new Set(accepted) : null;
  const committed = new Set<string>();
  for (const mark of marks) {
    if (mark.author === "agent") committed.add(`${mark.page}:${mark.id}`);
  }
  const result: StudioPreviewStep[] = [];
  for (let i = 0; i < preview.steps.length; i++) {
    if (allowed && !allowed.has(i)) continue;
    const step = preview.steps[i];
    if (step.operation !== "annotate" && step.operation !== "draw") continue;
    if (typeof step.page !== "number" || !Number.isInteger(step.page) || step.page < 1) continue;
    if (!isValidBox(step.box) || step.ids.length === 0) continue;
    const ids = step.ids.filter((id) => committed.has(`${step.page}:${id}`));
    if (ids.length === 0) continue;
    result.push(ids.length === step.ids.length ? step : { ...step, ids });
  }
  return result;
}

export function studioPreviewTarget(
  preview: StudioPreview,
  step: StudioPreviewStep,
): StudioPreviewTarget {
  const { page, box, shape, ink } = step;
  const target: StudioPreviewTarget = {
    fileId: preview.file_id,
    kind: preview.kind,
    page: page ?? 1,
    box,
  };
  if (
    preview.kind === "notes" &&
    step.operation === "draw" &&
    page !== null &&
    isValidBox(box) &&
    (shape === "ellipse" || shape === "box")
  ) {
    target.outline = { shape, ink };
  }
  return target;
}

export function studioOperationLabel(op: StudioPreviewOperation): string {
  return OPERATION_LABELS[op] ?? "预演改动";
}

export function studioShapeLabel(shape: string | null | undefined): string | null {
  if (!shape) return null;
  return WORD_LABELS[shape] ?? null;
}

export function describeStudioDiffText(step: StudioPreviewStep, text: string): string {
  if (!text) return "";
  if (step.operation === "layout" || step.operation === "format") {
    return text.replace(/[a-zA-Z_]+/g, (word) => WORD_LABELS[word] ?? word);
  }
  if (step.operation === "draw") {
    return WORD_LABELS[text] ?? text;
  }
  return text;
}

function isSafePreviewString(raw: unknown, maxLen = 280): raw is string {
  if (typeof raw !== "string" || raw.length > maxLen) return false;
  return !UNSAFE_PREVIEW_TEXT.test(raw);
}

/** 严格校验 propose_studio 预演载荷；不安全或格式异常的预演整份拒收 */
export function parseStudioPreview(raw: unknown): StudioPreview | null {
  if (!raw || typeof raw !== "object") return null;
  const rec = raw as Record<string, unknown>;
  const proposalId = typeof rec.proposal_id === "string" ? rec.proposal_id : "";
  const fileId = typeof rec.file_id === "string" ? rec.file_id : "";
  const kind = rec.kind === "notes" || rec.kind === "draft" ? rec.kind : null;
  const version =
    typeof rec.version === "number" && Number.isInteger(rec.version) ? rec.version : 0;
  const expiresAt = typeof rec.expires_at === "string" ? rec.expires_at : "";

  if (
    !PROPOSAL_ID_HEX.test(proposalId) ||
    !KEY_PATTERN.test(fileId) ||
    !kind ||
    version < 1 ||
    !ISO_STAMP.test(expiresAt) ||
    !isUnknownArray(rec.steps) ||
    rec.steps.length === 0 ||
    rec.steps.length > 8
  ) {
    return null;
  }

  const stepCount = rec.steps.length;
  let hasGroupFlag: boolean | null = null;
  const steps: StudioPreviewStep[] = [];
  for (let index = 0; index < stepCount; index += 1) {
    const item = rec.steps[index];
    if (!item || typeof item !== "object") return null;
    const step = item as Record<string, unknown>;

    let group: number | undefined;
    if (step.group !== undefined) {
      if (hasGroupFlag === false) return null;
      hasGroupFlag = true;
      if (
        typeof step.group !== "number" ||
        !Number.isInteger(step.group) ||
        step.group < 0 ||
        step.group > index ||
        step.group >= stepCount
      ) {
        return null;
      }
      group = step.group;
    } else {
      if (hasGroupFlag === true) return null;
      hasGroupFlag = false;
    }

    const operation =
      typeof step.operation === "string" &&
      VALID_OPERATIONS.has(step.operation as StudioPreviewOperation)
        ? (step.operation as StudioPreviewOperation)
        : null;
    if (!operation) return null;
    if (!isUnknownArray(step.ids) || step.ids.length > 8) {
      return null;
    }
    const ids: string[] = [];
    for (const rawId of step.ids) {
      if (typeof rawId !== "string" || !KEY_PATTERN.test(rawId)) return null;
      ids.push(rawId);
    }
    const page =
      step.page === null || step.page === undefined
        ? null
        : typeof step.page === "number" && Number.isInteger(step.page) && step.page >= 1
          ? step.page
          : -1;
    if (page === -1) return null;
    if (!isSafePreviewString(step.before) || !isSafePreviewString(step.after)) {
      return null;
    }
    const box =
      step.box === null || step.box === undefined
        ? null
        : isValidBox(step.box)
          ? roundBox(step.box)
          : "invalid";
    if (box === "invalid") return null;
    const shape =
      step.shape === null || step.shape === undefined
        ? null
        : typeof step.shape === "string" && VALID_SHAPES.has(step.shape)
          ? step.shape
          : "invalid";
    if (shape === "invalid") return null;
    const ink =
      step.ink === null || step.ink === undefined
        ? null
        : typeof step.ink === "string" && (PRESET_INKS.has(step.ink) || RGB_INK.test(step.ink))
          ? step.ink
          : "invalid";
    if (ink === "invalid") return null;

    steps.push({
      ...(group !== undefined ? { group } : {}),
      operation,
      ids,
      page,
      before: step.before,
      after: step.after,
      box,
      shape,
      ink,
    });
  }

  if (
    hasGroupFlag === true &&
    !steps.every((step) => step.group !== undefined && steps[step.group]?.group === step.group)
  ) {
    return null;
  }

  return {
    proposal_id: proposalId,
    file_id: fileId,
    kind,
    version,
    expires_at: expiresAt,
    steps,
  };
}

/* ------------------------------------------- #24 grouped step selection */

export interface StepGroupInfo {
  group: number;
  indices: number[];
  linked: boolean;
}

/** 仅当全部步骤均携带合法 0 基 group 时启用逐条筛选；旧后端缺省 group 沿用整批接口 */
export function supportsStepSelection(steps: readonly { group?: number }[]): boolean {
  if (steps.length === 0) return false;
  return steps.every(
    (step) =>
      typeof step.group === "number" &&
      Number.isInteger(step.group) &&
      step.group >= 0 &&
      step.group < steps.length &&
      steps[step.group]?.group === step.group,
  );
}

/** 按 group 聚合 0 基步骤序号，保持首次出现顺序 */
export function groupSteps(steps: readonly { group?: number }[]): StepGroupInfo[] {
  const grouped = supportsStepSelection(steps);
  const byLeader = new Map<number, number[]>();
  for (let i = 0; i < steps.length; i += 1) {
    const rawGroup = steps[i].group;
    const leader = grouped && typeof rawGroup === "number" ? rawGroup : i;
    const list = byLeader.get(leader);
    if (list) list.push(i);
    else byLeader.set(leader, [i]);
  }
  return [...byLeader.entries()].map(([group, indices]) => ({
    group,
    indices,
    linked: indices.length > 1,
  }));
}

/** 返回与指定 0 基步骤同组的全部 0 基序号（升序） */
export function linkedStepIndices(steps: readonly { group?: number }[], index: number): number[] {
  if (index < 0 || index >= steps.length) return [];
  if (!supportsStepSelection(steps)) return [index];
  const leader = steps[index].group;
  const out: number[] = [];
  for (let i = 0; i < steps.length; i += 1) {
    if (steps[i].group === leader) out.push(i);
  }
  return out;
}

/** 初始全选所有步骤 */
export function initialStepSelection(steps: readonly { group?: number }[]): number[] {
  return steps.map((_, index) => index);
}

/** 切换某条步骤及其同组关联项的选中态，返回严格升序无重复 0 基索引 */
export function toggleStepSelection(
  steps: readonly { group?: number }[],
  selected: readonly number[],
  index: number,
): number[] {
  const validCurrent = new Set(
    selected.filter((i) => Number.isInteger(i) && i >= 0 && i < steps.length),
  );
  if (!supportsStepSelection(steps) || index < 0 || index >= steps.length) {
    return [...validCurrent].sort((a, b) => a - b);
  }
  const members = linkedStepIndices(steps, index);
  const active = validCurrent.has(index);
  for (const member of members) {
    if (active) validCurrent.delete(member);
    else validCurrent.add(member);
  }
  return [...validCurrent].sort((a, b) => a - b);
}

/**
 * 校验并规范化待提交的 accepted_steps（对齐后端 revisions.validate_selection）：
 * - 非空、严格无重复、全部位于 [0, steps.length - 1]
 * - 不允许拆开同一 group
 */
export function normalizeAcceptedSteps(
  steps: readonly { group?: number }[],
  selected: readonly number[] | null | undefined,
): number[] | null {
  if (!selected || selected.length === 0 || steps.length === 0) return null;
  const seen = new Set<number>();
  for (const item of selected) {
    if (typeof item !== "number" || !Number.isInteger(item) || item < 0 || item >= steps.length) {
      return null;
    }
    if (seen.has(item)) return null;
    seen.add(item);
  }
  if (supportsStepSelection(steps)) {
    for (let i = 0; i < steps.length; i += 1) {
      const leader = steps[i].group;
      if (typeof leader === "number" && seen.has(i) !== seen.has(leader)) return null;
    }
  }
  return [...seen].sort((a, b) => a - b);
}

/** 构造对话审批 POST /approvals/{id} 请求体：拒绝绝不传 accepted_steps，旧后端省略该字段 */
export function buildApprovalDecisionPayload(input: {
  approved: boolean;
  steps?: readonly { group?: number }[];
  selectedSteps?: readonly number[];
}): { approved: boolean; accepted_steps?: number[] } {
  if (!input.approved) {
    return { approved: false };
  }
  if (!input.steps || !supportsStepSelection(input.steps) || input.selectedSteps === undefined) {
    return { approved: true };
  }
  const normalized = normalizeAcceptedSteps(input.steps, input.selectedSteps);
  if (!normalized) {
    throw new Error("请至少选择完整的一组修订项，或点击拒绝");
  }
  return { approved: true, accepted_steps: normalized };
}

/** 构造手工 /accept 请求体：旧后端无 group 或未传 selectedSteps 时省略 accepted_steps */
export function buildManualAcceptPayload(input: {
  version: number;
  lease: string;
  proposal_id: string;
  steps?: readonly { group?: number }[];
  selectedSteps?: readonly number[];
}): { version: number; lease: string; proposal_id: string; accepted_steps?: number[] } {
  const base = {
    version: input.version,
    lease: input.lease,
    proposal_id: input.proposal_id,
  };
  if (!input.steps || !supportsStepSelection(input.steps) || input.selectedSteps === undefined) {
    return base;
  }
  const normalized = normalizeAcceptedSteps(input.steps, input.selectedSteps);
  if (!normalized) {
    throw new Error("请至少选择完整的一组修订项，或取消本次提议");
  }
  return { ...base, accepted_steps: normalized };
}

/** 40970 表示拆组或越界，后端保留待审租约允许用户调整后重新提交 */
export function isRetryableSelectionError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  return "code" in error && (error as { code?: unknown }).code === REVIEW_SELECTION_ERROR_CODE;
}

/** 校验 approval_resolved 事件回传的 accepted_steps */
export function parseAcceptedStepsReceipt(raw: unknown, totalSteps: number): number[] | undefined {
  if (!isUnknownArray(raw) || raw.length === 0 || totalSteps < 1) return undefined;
  const seen = new Set<number>();
  for (const item of raw) {
    if (typeof item !== "number" || !Number.isInteger(item) || item < 0 || item >= totalSteps) {
      return undefined;
    }
    if (seen.has(item)) return undefined;
    seen.add(item);
  }
  return [...seen].sort((a, b) => a - b);
}

/** 将 0 基索引转为给人读的 1 基序号文案，例如 [1] -> "第 2 项" */
export function formatStepNumbers(indices: readonly number[]): string {
  if (indices.length === 0) return "";
  return `第 ${indices.map((i) => i + 1).join("、")} 项`;
}

export interface StudioOutcomeView {
  tone: "pending" | "waiting_receipt" | "success" | "warning" | "danger" | "neutral";
  badge: string;
  message: string;
  canReloadLayer?: boolean;
}

const STUDIO_ERROR_MESSAGES: Record<string, { text: string; reload?: boolean }> = {
  studio_conflict: {
    text: "原件、图层或审批版本已变化，未写入。请重新载入图层后再预演。",
    reload: true,
  },
  studio_revoked: {
    text: "已收到追加要求，旧预演已撤销、未写入。请按最新要求重新预演。",
  },
  studio_invalid: {
    text: "无法核对这次改动，未写入。请缩小范围或重新选择目标。",
  },
  studio_ambiguous: {
    text: "目标不够明确，未写入。请说明页码或直接点选具体标记后重试。",
  },
  studio_unsafe: {
    text: "无法安全展示全部差异，未写入。请缩短内容或移除敏感信息后重试。",
  },
  studio_busy: {
    text: "当前文件正在编辑，未写入。请稍后重试。",
    reload: true,
  },
  studio_failed: {
    text: "未能应用预演，未写入。请检查模型或连接后重试。",
  },
  user_rejected: {
    text: "未采纳，原有内容保持不变。",
  },
};

/** 严格区分“提交批准”与“tool_result.ok 证实落盘”，支持逐条/部分采纳回执与可恢复指引 */
export function resolveStudioApprovalOutcome(input: {
  status: "pending" | "approved" | "rejected" | "cancelled";
  expired: boolean;
  result?: { ok: boolean; error?: string | null; summary?: string };
  acceptedSteps?: readonly number[];
  totalSteps?: number;
}): StudioOutcomeView {
  const { status, expired, result, acceptedSteps, totalSteps } = input;
  if (result) {
    if (result.ok) {
      const isPartial =
        acceptedSteps !== undefined &&
        totalSteps !== undefined &&
        acceptedSteps.length > 0 &&
        acceptedSteps.length < totalSteps;
      const receiptText = result.summary?.trim();
      const defaultMsg = isPartial
        ? `已采纳${formatStepNumbers(acceptedSteps)}（${acceptedSteps.length}/${totalSteps}），其余保持不变`
        : "已采纳并写入工作副本，原 PDF 保持不变";
      return {
        tone: "success",
        badge: isPartial ? "部分采纳" : "已采纳",
        message: receiptText || defaultMsg,
      };
    }
    const code = result.error ?? "";
    if (code === "user_rejected" || status === "rejected") {
      return {
        tone: "neutral",
        badge: "已拒绝",
        message: "已拒绝 · 原有内容保持不变",
      };
    }
    const known = STUDIO_ERROR_MESSAGES[code];
    return {
      tone: code === "studio_revoked" ? "warning" : "danger",
      badge:
        code === "studio_conflict" ? "版本冲突" : code === "studio_revoked" ? "已撤销" : "未写入",
      message: known?.text ?? (result.summary || "未能写入工作副本，原件保持不变。"),
      canReloadLayer: known?.reload,
    };
  }
  if (status === "approved") {
    return {
      tone: "waiting_receipt",
      badge: "待回执",
      message: "已提交确认，正在等待写入回执…",
    };
  }
  if (status === "rejected") {
    return {
      tone: "neutral",
      badge: "已拒绝",
      message: "已拒绝 · 原有内容保持不变",
    };
  }
  if (status === "cancelled") {
    return {
      tone: "neutral",
      badge: "已停止",
      message: "已停止 · 原有内容保持不变",
    };
  }
  if (expired) {
    return {
      tone: "warning",
      badge: "已过期",
      message: "该预演已过期，原件未修改。请重新发送或重试以生成最新预演。",
    };
  }
  return {
    tone: "pending",
    badge: "待确认",
    message: "确认前原件与已有批注保持零修改",
  };
}

/* ------------------------------------------- visual re-consent prompt */

const VISUAL_INTENT_PATTERN =
  /(?:看图|读图|看下.{0,4}图|查看.{0,4}图|局部图|局部裁片|截图|热图|图表|图像|图示|图例|颜色|色阶|色块|配色|图中|画的是|看清.{0,4}(?:图|区|框|色)|视觉|heatmap|figure|plot|chart|color|legend|crop)/i;

export interface VisualIntentPrompt {
  /** 是否可以直接点击授权本次读图 */
  canAuthorize: boolean;
  /** 当模型未声明视觉能力时提示去设置 */
  openSettings?: boolean;
  /** 上次同一选区授权是否已自动复位 */
  wasReset?: boolean;
  message: string;
}

/**
 * 同一选区二次读图授权自动复位后，若用户主动请求读取局部图但尚未授权，
 * 给出非阻塞的明确授权入口提示；绝不拦截普通文字/批注自动读取，也绝不偷发截图。
 */
export function detectVisualIntentWithoutConsent(input: {
  text: string;
  binding: ReaderBinding | null;
  visualConsent: boolean;
  guard: VisualConsentGuard;
  wasResetOnSameSelection?: boolean;
}): VisualIntentPrompt | null {
  const { text, binding, visualConsent, guard, wasResetOnSameSelection = false } = input;
  if (!binding?.isPdf || visualConsent) return null;
  if (!text.trim() || !VISUAL_INTENT_PATTERN.test(text)) return null;

  if (guard.allowed) {
    return {
      canAuthorize: true,
      wasReset: wasResetOnSameSelection,
      message: wasResetOnSameSelection
        ? "上次读图授权已自动复位；直接发送仅自动读取文字与批注，如需看局部图请先授权本次读图。"
        : "本次未授权读图；直接发送仍会自动读取文字与批注，如需查看局部图请先允许本次读图。",
    };
  }
  if (guard.reason === "no_capability") {
    return {
      canAuthorize: false,
      openSettings: true,
      message: "当前模型未声明视觉能力，发送后仅读取文字与批注，不会发送截图。",
    };
  }
  if (guard.reason === "no_box") {
    return {
      canAuthorize: false,
      message:
        "如需查看局部图，请先在 PDF 页面框选单个区域并允许本次读图；直接发送仅读文字与批注。",
    };
  }
  if (guard.message) {
    return {
      canAuthorize: false,
      message: `${guard.message}（直接发送仍会自动读取文字与批注）`,
    };
  }
  return null;
}
