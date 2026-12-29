/** 后端接口封装，字段与 backend/src/quill_agent/main.py 一致；解析产物见 backend/src/quill_agent/blocks.py。 */

/** 研究项目，磁盘上对应 data/projects/<id>/ */
export interface Project {
  id: string;
  name: string;
  path: string;
  file_count: number;
  created_at: string;
}

/** 项目里的虚拟文件夹 */
export interface DirNode {
  id: string;
  name: string;
}

/** 解析状态：排队、解析中、已解析、补公式表格、失败、需重解析 */
export type ParseStatus = "pending" | "parsing" | "ready" | "enriching" | "failed" | "stale";

/** 有没有块产物可读。enriching 期间快通道那一版已经落盘，读者不必等补结构跑完 */
export function hasPayload(status: ParseStatus): boolean {
  return status === "ready" || status === "enriching";
}

/** 项目里的一份文件 */
export interface FileNode {
  id: string;
  name: string;
  dir_id: string | null;
  size_bytes: number;
  status: ParseStatus;
  progress: number;
  error: string;
  engine: string;
  created_at: string;
  parse_revision?: number;
  index_status?: string;
}

/** 触发单篇文献重新索引的回执 */
export interface ReindexResult {
  ok?: boolean;
  id?: string;
  file_id?: string;
  status?: ParseStatus;
  index_status?: string;
  parse_revision?: number;
}

/** 检索范围：单篇文献或全项目跨文献 */
export type ChatScope = "file" | "project";

/** 对话模式：快速单轮检索（rag）或研究 Agent 工具循环（agent） */
export type ChatMode = "rag" | "agent";

/** 整棵树一次拿全，前端自己拼层级 */
export interface Tree {
  dirs: DirNode[];
  files: FileNode[];
}

/** 块类型。前六种两路解析器都能出，其余来自版面识别或本地推断 */
export type BlockType =
  | "title"
  | "text"
  | "formula"
  | "table"
  | "figure"
  | "caption"
  | "reference"
  | "list"
  | "aside"
  | "footnote"
  | "header"
  | "page_number";

/** 一次解析用的引擎，融合产物单独记 */
export type Engine = "pymupdf" | "mineru" | "hybrid" | "markdown";

/** 单个块的内容与坐标来自哪一路，融合块两者可以不同 */
export type SourceEngine = "pymupdf" | "mineru" | "markdown";

/** markup 的写法：公式给 LaTeX，表格给 HTML */
export type MarkupFormat = "latex" | "html";

/** 类型是解析器给的还是本地推断的 */
export type BlockOrigin = "parser" | "inferred";

/** 所有坐标共用的坐标系：pt、左上原点、y 向下 */
export type CoordinateSpace = "page_pt_top_left";

/** 四元组框，顺序是左上右下 */
export type BBox = readonly [number, number, number, number];

/** 块内的一行，行框是引用落到具体行的唯一依据 */
export interface LineOut {
  bbox: BBox;
  text: string;
}

/** 一页的尺寸与朝向，坐标换算的前提。同一份产物里每页可能不同 */
export interface PageMeta {
  page: number;
  width: number;
  height: number;
  rotation: number;
  coordinate_space: CoordinateSpace;
}

/** PDF 自带大纲的一条，page 从 1 开始 */
export interface OutlineItem {
  level: number;
  title: string;
  page: number;
}

/** 一个内容块。id 是身份，source_order 是解析器原始顺序，reading_order 是合并后重算的阅读顺序 */
export interface BlockOut {
  id: string;
  page: number;
  source_order: number;
  reading_order: number;
  type: BlockType;
  level: number;
  bbox: BBox;
  rects: BBox[];
  lines: LineOut[];
  text: string;
  markup: string;
  markup_format: MarkupFormat | null;
  cells: string[][] | null;
  asset_ref: string | null;
  section_path: string[];
  content_source: SourceEngine;
  geometry_source: SourceEngine;
  type_source: BlockOrigin;
  replaced_block_ids: string[];
  parse_revision: number;
}

/** 解析产物：GET /api/files/{file_id}/blocks 原样返回，落盘结构即前端结构 */
export interface BlocksPayload {
  file_id: string;
  parse_revision: number;
  engine: Engine;
  page_count: number;
  pages: PageMeta[];
  outline: OutlineItem[];
  blocks: BlockOut[];
  elapsed_ms: number;
}

/** 按页码取页面尺寸。多页尺寸可能不同，任何一处取尺寸都要按页码查，不能拿首页顶替 */
export function pageMeta(doc: BlocksPayload, page: number): PageMeta | null {
  return doc.pages.find((meta) => meta.page === page) ?? null;
}

export interface MemorySettings {
  enabled: boolean;
  brief: string;
  strategy?: "local" | "model";
}

export interface PausedResearch {
  id: string;
  question: string;
  file_id: string | null;
  effort: "fast" | "balanced" | "deep";
  steps: number;
  evidence: number;
  resumable: boolean;
  limited?: boolean;
  action_unconfirmed?: boolean;
  team?: boolean;
  updated_at: string;
}

type HelperResult = "completed" | "failed" | "timeout" | "unverified" | "empty";

export interface ResearchContext {
  file_revision?: number;
  team?: {
    evidence_scout: HelperResult;
    claim_reviewer: HelperResult;
    registered: number;
    calls: number;
    tokens: number | null;
    searches: number;
    reads: number;
    tool_errors: number;
  };
  resumed_steps?: number;
  skills?: string[];
  skipped_skills?: string[];
  selection?: "model" | "fallback";
  selection_ms?: number;
  selection_tokens?: number;
  searches?: number;
  reads?: number;
  registered?: number;
  tool_errors?: number;
  enabled: boolean;
  used_brief: boolean;
  recent_ids: string[];
  recalled_ids: string[];
  history_chars: number;
  compressed_count: number;
  steps: number;
  total_tokens: number | null;
}

/** 一次与 AI 的对话，属于某个项目，消息单独按会话拉 */
export interface Session {
  id: string;
  project_id: string;
  title: string;
  memory?: MemorySettings;
  created_at: string;
  updated_at: string;
}

/** 消息的角色：本阶段只有用户与助手两种 */
export type MessageRole = "user" | "assistant";

/** 消息指向的一条来源。file 只记文件 id；evidence 记到块与可选精确行范围，locatable 为假表示编号不在本轮候选里 */
export interface MessageRef {
  evidence_ids?: string[];
  kind: "file" | "evidence";
  file_id?: string;
  parse_revision?: number;
  block_id?: string;
  page?: number;
  snippet?: string;
  locatable?: boolean;
  line_start?: number | null;
  line_end?: number | null;
  file_hash?: string | null;
}

/** 会话里的一条消息。refs 是这条消息指向的文件与文字块 */
export interface Message {
  id: string;
  session_id: string;
  role: MessageRole;
  content: string;
  refs: MessageRef[];
  research_context?: ResearchContext | null;
  created_at: string;
}

/** 一轮成功后的回执：会话、用户消息、助手消息 */
export interface Turn {
  session: Session;
  user: Message;
  assistant: Message;
}

/** 模型设置的读取结果，Key 只回是否已配置 */
export interface ModelSettings {
  base_url: string;
  model: string;
  has_api_key: boolean;
  supports_vision?: boolean;
}

/** 连接测试结果，latency_ms 是整条请求的墙钟毫秒 */
export interface ModelTest {
  ok: boolean;
  model: string;
  latency_ms: number;
  /** 这次测试拿回来的内容，截到前 200 字 */
  reply: string;
}

/** 保存设置的表单。api_key 缺席表示沿用旧 Key，空串表示清空 */
export interface ModelSettingsInput {
  base_url: string;
  model: string;
  api_key?: string;
  supports_vision?: boolean;
}

/** 向量模型设置的读取结果，Key 只回是否已配置 */
export interface EmbeddingSettings {
  base_url: string;
  model: string;
  dimensions: number;
  has_api_key: boolean;
  configured: boolean;
}

/** 重排模型设置的读取结果，Key 只回是否已配置 */
export interface RerankerSettings {
  enabled: boolean;
  base_url: string;
  model: string;
  has_api_key: boolean;
  configured: boolean;
}

/** 检索模型设置的读取结果 */
export interface RetrievalSettings {
  embedding: EmbeddingSettings;
  reranker: RerankerSettings;
}

/** 保存向量模型设置的表单 */
export interface EmbeddingSettingsInput {
  base_url: string;
  model: string;
  api_key?: string;
  dimensions: number;
}

/** 保存重排模型设置的表单 */
export interface RerankerSettingsInput {
  enabled: boolean;
  base_url: string;
  model: string;
  api_key?: string;
}

/** 保存检索模型设置的请求体 */
export interface RetrievalSettingsInput {
  embedding: EmbeddingSettingsInput;
  reranker?: RerankerSettingsInput;
}

/** 检索模型连通性测试的请求体，缺省字段由后端回落到已保存值 */
export interface ProbeRetrievalInput {
  embedding?: Partial<EmbeddingSettingsInput>;
  reranker?: Partial<RerankerSettingsInput>;
}

/** 向量模型连通性探针结果 */
export interface EmbeddingProbe {
  ok: boolean;
  model: string;
  dimensions: number;
  latency_ms: number;
}

/** 重排模型连通性探针结果 */
export interface RerankerProbe {
  ok: boolean;
  model: string;
  result_count: number;
  latency_ms: number;
}

/** 检索模型连通性测试结果 */
export interface RetrievalProbe {
  ok: boolean;
  embedding: EmbeddingProbe;
  reranker: RerankerProbe | null;
}

/** 审批裁决回执 */
export interface ApprovalDecisionResult {
  ok: boolean;
  approval_id: string;
  approved: boolean;
}

/** 运行摘要和步骤共用状态。审批拒绝与执行失败分开记。 */
export type RunStatus =
  | "running"
  | "completed"
  | "failed"
  | "cancelled"
  | "disconnected"
  | "interrupted"
  | "paused"
  | "rejected"
  | "skipped";

interface RunTiming {
  status: RunStatus;
  started_at: string;
  ended_at: string | null;
  duration_ms: number;
  reason: string | null;
}

export interface ResearchRun extends RunTiming {
  run_id: string;
  session_id: string;
  assistant_id: string | null;
  mode: "agent" | "rag" | "chat";
  truncated: boolean;
}

export interface CitationAudit {
  registered: number;
  cited: number;
  inline: number;
  unknown: number;
  retained: number;
  locators: number;
  evidence_scout: number[];
  claim_reviewer: number[];
  team_retained: number[];
  quantities?: { checked: number; missing: number; sources: number[] };
}

export interface RunNode extends RunTiming {
  node_id: string;
  parent_id: string | null;
  kind:
    | "run"
    | "prepare"
    | "model"
    | "tool"
    | "approval"
    | "compression"
    | "verification"
    | "retrieval"
    | "save"
    | "agent";
  name: string;
  tokens: number | null;
  citations?: CitationAudit;
}

export interface RunDetail extends ResearchRun {
  nodes: RunNode[];
}

export interface TraceEvent {
  type: "trace";
  run: ResearchRun;
  node: RunNode;
}

export interface StreamDelta {
  type: "reasoning" | "text";
  delta: string;
}

export interface ToolLocation {
  evidence_id: string;
  file_id: string;
  parse_revision?: number;
  page?: number;
  line_start?: number;
  line_end?: number;
}

/** 运行中纠偏回执状态：已接收待生效 / 已采用 / 本轮结束未采用 */
export type SteeringStatus = "received" | "applied" | "unapplied";

/** POST /runs/{run_id}/steer 返回结构 */
export interface SteeringReceipt {
  run_id: string;
  sequence: number;
  status: SteeringStatus;
  step: number | null;
}

/** GET /runs/{run_id}/steer 单条记录 */
export interface SteeringHistoryItem extends SteeringReceipt {
  client_id: string;
  content: string;
  received_at?: string;
  applied_at?: string | null;
}

/** SSE type: 'steering' 实时状态事件（不含用户原文） */
export interface SteeringEvent extends SteeringReceipt {
  type: "steering";
}

/** SSE event: stream_invalid 续接边界失效事件（不带 id，不建议自动重试） */
export interface StreamInvalidEvent {
  type: "stream_invalid";
  run_id: string;
  reason: string;
  status: string;
  node: string | null;
  message: string;
}

/** 流式回合的所有事件：追踪、正文、工具调用与结果、阶段说明、裁片回执、人工审批、运行中纠偏、失效边界、出错或完成落库 */
export type StreamEvent =
  | TraceEvent
  | StreamDelta
  | SteeringEvent
  | StreamInvalidEvent
  | {
      type: "progress";
      call_id: string;
      message: string;
    }
  | {
      type: "crop_response";
    }
  | {
      type: "tool_call";
      call_id: string;
      name: string;
      arguments: Record<string, unknown>;
      summary?: string;
      page_start?: number;
      page_end?: number;
    }
  | {
      type: "tool_result";
      call_id: string;
      name: string;
      ok: boolean;
      summary: string;
      output?: string;
      evidence_ids?: string[];
      locations?: ToolLocation[];
      duration_ms?: number;
      error?: string | null;
    }
  | {
      type: "approval_required";
      approval_id: string;
      call_id: string;
      tool: string;
      arguments: Record<string, unknown>;
      reason: string;
      preview?: unknown;
    }
  | {
      type: "approval_resolved";
      approval_id: string;
      call_id: string;
      tool: string;
      approved: boolean;
      accepted_steps?: number[];
    }
  | { type: "error"; message: string }
  | {
      type: "done";
      session: Session;
      user: Message;
      assistant: Message;
    };

/** 后端业务错误：code 说明产品上发生了什么（见 backend/src/quill_agent/errors.py），message 是给人看的一句话 */
export class ApiFailure extends Error {
  /** 业务码：前三位是 HTTP 状态码，后两位区分同一状态下的情况 */
  readonly code: number | null;
  readonly status: number;
  /** 后端补的具体位置，例如哪个名字重了 */
  readonly detail: string;

  constructor(message: string, code: number | null, status: number, detail = "") {
    super(message);
    this.name = "ApiFailure";
    this.code = code;
    this.status = status;
    this.detail = detail;
  }
}

/** 把失败响应读成 {code, message, detail}；非 JSON 或没这几个字段时退回原文 */
export async function failureOf(response: Response): Promise<ApiFailure> {
  const text = await response.text();
  let message = text;
  let detail = "";
  let code: number | null = null;
  try {
    const body: unknown = JSON.parse(text);
    if (body && typeof body === "object") {
      if ("message" in body && typeof body.message === "string") message = body.message;
      if ("detail" in body && typeof body.detail === "string") detail = body.detail;
      if ("code" in body && typeof body.code === "number") code = body.code;
    }
  } catch {
    // 不是 JSON 就用原文
  }
  return new ApiFailure(message || `请求失败（${response.status}）`, code, response.status, detail);
}

async function parse<T>(response: Response): Promise<T> {
  if (!response.ok) throw await failureOf(response);
  return response.json() as Promise<T>;
}

export async function send<T>(
  method: string,
  url: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  return parse<T>(response);
}

/** 未旋转原页左上归一化框 [x0, y0, x1, y1] */
export type NormalizedBox = readonly [number, number, number, number];

/** 单页临时选区，至少包含文字摘录或有效选框 */
export interface ReaderSelectionInput {
  page: number;
  quote?: string;
  box?: NormalizedBox;
}

/** 单框单轮局部读图授权：rotation 须等于 PDF 页内原生旋转角，scale 范围 0.5–3 像素/pt */
export interface VisualConsentInput {
  allow_once: true;
  rotation: 0 | 90 | 180 | 270;
  scale: number;
}

/** 客户端仅提交视口页码、来源版本、瞬时选区与已选标注 ID，不传整份图层或截图 */
export interface ReadingContextInput {
  source_hash?: string;
  notes_version?: number;
  page?: number;
  selection?: ReaderSelectionInput;
  visual?: VisualConsentInput;
  selected_ids?: string[];
}

export type StudioPreviewOperation =
  | "annotate"
  | "draw"
  | "illustrate"
  | "diagram"
  | "reply"
  | "replace"
  | "format"
  | "layout"
  | "insert_after";

/** propose_studio 审批事件里的单步预演明细 */
export interface StudioPreviewStep {
  /** 同组首项的 0 基索引；旧后端未提供时省略，沿用整批接口 */
  group?: number;
  operation: StudioPreviewOperation;
  ids: string[];
  page: number | null;
  before: string;
  after: string;
  box?: NormalizedBox | null;
  shape?: string | null;
  ink?: string | null;
}

/** propose_studio 审批事件里的受控业务预演载荷 */
export interface StudioPreview {
  proposal_id: string;
  file_id: string;
  kind: "notes" | "draft";
  version: number;
  expires_at: string;
  steps: StudioPreviewStep[];
}

/** 流式回合请求载荷 */
export interface StreamTurnInput {
  resume_id?: string;
  trace?: boolean;
  resumable?: boolean;
  activity?: boolean;
  team?: boolean;
  content: string;
  effort?: "fast" | "balanced" | "deep";
  show_reasoning?: boolean;
  model?: string;
  file_id?: string;
  scope?: ChatScope;
  mode?: ChatMode;
  active_file_id?: string;
  reading_context?: ReadingContextInput;
}

async function* streamTurnRequest(
  sessionId: string,
  input: StreamTurnInput,
  signal?: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const payloadBody: Record<string, unknown> = { content: input.content };
  if (input.effort) payloadBody.effort = input.effort;
  if (input.resume_id) payloadBody.resume_id = input.resume_id;
  if (input.show_reasoning !== undefined) payloadBody.show_reasoning = input.show_reasoning;
  if (input.model) payloadBody.model = input.model;
  if (input.file_id) payloadBody.file_id = input.file_id;
  if (input.scope) payloadBody.scope = input.scope;
  if (input.mode) payloadBody.mode = input.mode;
  if (input.team && input.mode === "agent" && !input.resume_id) payloadBody.team = true;
  if (input.active_file_id) payloadBody.active_file_id = input.active_file_id;
  if (input.active_file_id && input.reading_context && input.mode !== "rag") {
    const rc = input.reading_context;
    const sanitizedContext: ReadingContextInput = {
      ...(rc.source_hash ? { source_hash: rc.source_hash } : {}),
      ...(rc.notes_version !== undefined ? { notes_version: rc.notes_version } : {}),
      ...(rc.page !== undefined ? { page: rc.page } : {}),
      ...(rc.selection ? { selection: rc.selection } : {}),
      ...(rc.selected_ids?.length ? { selected_ids: rc.selected_ids } : {}),
      ...(!input.resume_id && rc.visual?.allow_once ? { visual: rc.visual } : {}),
    };
    if (Object.keys(sanitizedContext).length > 0) {
      payloadBody.reading_context = sanitizedContext;
    }
  }

  const basePath = `/api/sessions/${encodeURIComponent(sessionId)}/turns/stream`;
  const params = new URLSearchParams();
  if (input.resumable) params.set("resumable", "true");
  if (input.trace) params.set("trace", "true");
  if (input.activity) params.set("activity", "true");
  const qs = params.toString();
  const response = await fetch(qs ? `${basePath}?${qs}` : basePath, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payloadBody),
    signal,
  });
  if (!response.ok) throw await failureOf(response);
  if (!response.body) throw new ApiFailure("这一轮没有返回内容", null, response.status);
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let pendingText = "";
  let pendingCR = false;
  let frameData: string[] = [];

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      let chunk = decoder.decode(value, { stream: true });
      if (pendingCR) {
        pendingCR = false;
        if (chunk.startsWith("\n")) chunk = chunk.slice(1);
      }
      pendingText += chunk;
      let start = 0;
      for (let i = 0; i < pendingText.length; i += 1) {
        const ch = pendingText[i];
        if (ch !== "\n" && ch !== "\r") continue;
        const line = pendingText.slice(start, i);
        if (ch === "\r") {
          if (i + 1 < pendingText.length) {
            if (pendingText[i + 1] === "\n") i += 1;
          } else {
            pendingCR = true;
          }
        }
        start = i + 1;

        if (line === "") {
          if (frameData.length > 0) {
            const payload = frameData.join("\n").trim();
            frameData = [];
            if (payload) yield JSON.parse(payload) as StreamEvent;
          }
        } else if (line.startsWith("data:")) {
          const val = line.slice(5);
          frameData.push(val.startsWith(" ") ? val.slice(1) : val);
        }
      }
      pendingText = pendingText.slice(start);
    }
  } finally {
    try {
      decoder.decode();
    } catch {
      // 丢弃截断的多字节 UTF-8 与未闭合半帧
    }
    reader.releaseLock();
  }
}

/** 发一轮对话，按 SSE 流式返回事件；支持 model、fileId、scope 与 mode */
export async function* streamTurn(
  sessionId: string,
  content: string,
  signal?: AbortSignal,
  model?: string,
  fileId?: string | null,
  scope?: ChatScope | null,
  mode?: ChatMode | null,
): AsyncGenerator<StreamEvent> {
  yield* streamTurnRequest(
    sessionId,
    {
      content,
      ...(model ? { model } : {}),
      ...(fileId ? { file_id: fileId } : {}),
      ...(scope ? { scope } : {}),
      ...(mode ? { mode } : {}),
    },
    signal,
  );
}

/** 提交研究 Agent 高风险工具的人工审批裁决；拒绝时绝不发送 accepted_steps */
export async function decideApproval(
  sessionId: string,
  approvalId: string,
  approved: boolean,
  acceptedSteps?: number[],
): Promise<ApprovalDecisionResult> {
  const payload: { approved: boolean; accepted_steps?: number[] } = { approved };
  if (approved && acceptedSteps !== undefined) {
    payload.accepted_steps = acceptedSteps;
  }
  return send<ApprovalDecisionResult>(
    "POST",
    `/api/sessions/${encodeURIComponent(sessionId)}/approvals/${encodeURIComponent(approvalId)}`,
    payload,
  );
}

export const api = {
  /** 项目列表 */
  listProjects: () => send<Project[]>("GET", "/api/projects"),

  /** 新建项目，后端同时在磁盘上建目录 */
  createProject: (name: string) => send<Project>("POST", "/api/projects", { name }),

  /** 改项目名 */
  renameProject: (id: string, name: string) =>
    send<Project>("PATCH", `/api/projects/${id}`, { name }),

  /** 删项目，磁盘目录与解析产物一起删 */
  deleteProject: (id: string) => send<{ ok: boolean }>("DELETE", `/api/projects/${id}`),

  /** 一次拿全整棵树 */
  tree: (projectId: string) => send<Tree>("GET", `/api/projects/${projectId}/tree`),

  /** 新建文件夹 */
  createDir: (projectId: string, name: string) =>
    send<DirNode>("POST", `/api/projects/${projectId}/dirs`, { name }),

  /** 改文件夹名 */
  renameDir: (id: string, name: string) => send<DirNode>("PATCH", `/api/dirs/${id}`, { name }),

  /** 删文件夹，非空会被拒 */
  deleteDir: (id: string) => send<{ ok: boolean }>("DELETE", `/api/dirs/${id}`),

  /** 上传 PDF 或 Markdown，返回登记后的文件行 */
  upload: async (projectId: string, dirId: string | null, file: File): Promise<FileNode> => {
    const form = new FormData();
    if (dirId) form.append("dir_id", dirId);
    form.append("file", file);
    const response = await fetch(`/api/projects/${projectId}/files`, {
      method: "POST",
      body: form,
    });
    return parse<FileNode>(response);
  },

  /** 改名或换文件夹 */
  updateFile: (id: string, patch: { name?: string; dir_id?: string | null }) =>
    send<FileNode>("PATCH", `/api/files/${id}`, patch),

  /** 删除文件，五秒内可撤回 */
  deleteFile: (id: string) => send<{ ok: boolean; id: string }>("DELETE", `/api/files/${id}`),

  /** 撤回删除 */
  restoreFile: (id: string) => send<FileNode>("POST", `/api/files/${id}/restore`),

  /** 重新解析缺失的阅读产物。有正文时，后台只补公式和表格。 */
  reparseFile: (id: string) => send<FileNode>("POST", `/api/files/${id}/parse`),

  /** 触发文件重新索引 */
  reindexFile: (fileId: string, signal?: AbortSignal) =>
    send<ReindexResult>("POST", `/api/files/${fileId}/reindex`, undefined, signal),

  /** 原文件地址，阅读器直接加载 */
  fileUrl: (id: string) => `/api/files/${id}/raw`,

  /** 解析产物。点引用时跳过 HTTP 缓存重新拉一次，按最新快照核对版本与块 */
  blocks: async (id: string, signal?: AbortSignal) => {
    const response = await fetch(`/api/files/${id}/blocks`, { cache: "no-store", signal });
    return parse<BlocksPayload>(response);
  },

  /** 项目下的会话，最近用过的在前 */
  listSessions: (projectId: string, signal?: AbortSignal) =>
    send<Session[]>("GET", `/api/projects/${projectId}/sessions`, undefined, signal),

  /** 首问前也可以先写研究约定，与空会话一起创建。 */
  createSession: (projectId: string, memory?: MemorySettings) =>
    send<Session>("POST", `/api/projects/${projectId}/sessions`, memory),

  paused: (sid: string, signal?: AbortSignal) =>
    send<PausedResearch[]>("GET", `/api/sessions/${sid}/paused`, undefined, signal),
  discardPause: (sid: string, id: string) =>
    send<{ ok: boolean }>("DELETE", `/api/sessions/${sid}/paused/${id}`),

  saveMemory: (sessionId: string, memory: MemorySettings) =>
    send<Session>("PUT", `/api/sessions/${sessionId}/memory`, memory),

  /** 会话的完整消息历史，按写入顺序 */
  listMessages: (sessionId: string, signal?: AbortSignal) =>
    send<Message[]>("GET", `/api/sessions/${sessionId}/messages`, undefined, signal),

  listRuns: (sid: string, signal?: AbortSignal) =>
    send<ResearchRun[]>("GET", `/api/sessions/${sid}/runs`, undefined, signal),

  runDetail: (sid: string, id: string, signal?: AbortSignal) =>
    send<RunDetail>("GET", `/api/sessions/${sid}/runs/${id}`, undefined, signal),

  clearRun: (sid: string, id: string) =>
    send<{ ok: boolean }>("DELETE", `/api/sessions/${sid}/runs/${id}`),

  cancelRun: (sid: string, id: string, signal?: AbortSignal) =>
    send<{ ok: boolean }>(
      "POST",
      `/api/sessions/${encodeURIComponent(sid)}/runs/${encodeURIComponent(id)}/cancel`,
      undefined,
      signal,
    ),

  /** 向活跃研究轮投递幂等运行中追加指令 */
  steerRun: (
    sid: string,
    runId: string,
    form: { client_id: string; content: string },
    signal?: AbortSignal,
  ) =>
    send<SteeringReceipt>(
      "POST",
      `/api/sessions/${encodeURIComponent(sid)}/runs/${encodeURIComponent(runId)}/steer`,
      form,
      signal,
    ),

  /** 读取本轮持久化的纠偏记录（含 client_id、content 与真实状态） */
  listSteering: (sid: string, runId: string, signal?: AbortSignal) =>
    send<SteeringHistoryItem[]>(
      "GET",
      `/api/sessions/${encodeURIComponent(sid)}/runs/${encodeURIComponent(runId)}/steer`,
      undefined,
      signal,
    ),

  /** 发一轮对话，等模型完整回复后一次拿回两条消息 */
  sendTurn: (sessionId: string, content: string, signal?: AbortSignal) =>
    send<Turn>("POST", `/api/sessions/${sessionId}/turns`, { content }, signal),

  /** 发一轮对话，按 SSE 一段段读回来。signal 一断上游也停。带 file_id 即问这篇文献，scope="project" 为跨全项目检索，mode 区分 rag / agent */
  streamTurn: streamTurnRequest,

  /** 提交人工审批裁决（批准或拒绝） */
  decideApproval,

  /** 拉上游模型列表。给了地址与 Key 就试这对，否则用已保存的 */
  listModels: (form: { base_url?: string; api_key?: string } = {}) => {
    const query = new URLSearchParams();
    if (form.base_url) query.set("base_url", form.base_url);
    if (form.api_key) query.set("api_key", form.api_key);
    const search = query.toString();
    return send<string[]>("GET", `/api/model-settings/models${search ? `?${search}` : ""}`);
  },

  /** 读模型设置，Key 不回传 */
  getModelSettings: (signal?: AbortSignal) =>
    send<ModelSettings>("GET", "/api/model-settings", undefined, signal),

  /** 保存模型设置；不带 api_key 时后端按同源规则决定是否沿用旧 Key */
  saveModelSettings: (form: ModelSettingsInput) =>
    send<ModelSettings>("PUT", "/api/model-settings", form),

  /** 用表单当前值发一条短消息，确认推理通路 */
  testModelSettings: (form: Partial<ModelSettingsInput> = {}) =>
    send<ModelTest>("POST", "/api/model-settings/test", form),

  /** 读检索模型设置，Key 不回传 */
  getRetrievalSettings: (signal?: AbortSignal) =>
    send<RetrievalSettings>("GET", "/api/retrieval-settings", undefined, signal),

  /** 保存检索模型设置，不覆盖对话模型设置 */
  saveRetrievalSettings: (form: RetrievalSettingsInput) =>
    send<RetrievalSettings>("PUT", "/api/retrieval-settings", form),

  /** 探测向量模型及可选重排模型连通性 */
  testRetrievalSettings: (form: ProbeRetrievalInput = {}) =>
    send<RetrievalProbe>("POST", "/api/retrieval-settings/test", form),
};
