import { ApiFailure, send } from "../api.ts";

export interface Tool {
  name: string;
  parameters: {
    name: string;
    type: "string" | "integer" | "number" | "boolean";
    required: boolean;
  }[];
}

type Discovery = { discovery_id: string; tools: Tool[]; expires_in: number };
type Preview = {
  approval_id: string;
  tool: string;
  arguments: Record<string, unknown>;
  expires_in: number;
};

export type McpStep =
  | { kind: "start"; message?: string }
  | { kind: "edit"; catalog: Discovery }
  | { kind: "review"; preview: Preview }
  | { kind: "finished"; text: string | null };

export type McpRequest =
  | { kind: "discover" }
  | { kind: "preview"; discoveryId: string; tool: Tool; fields: FormData }
  | { kind: "decide"; approvalId: string; approve: boolean };

export function toolArguments(tool: Tool, fields: FormData) {
  const args: Record<string, string | number | boolean> = {};
  for (const { name, type, required } of tool.parameters) {
    const value = fields.get(name);
    if (value === null || value === "") {
      if (required) throw new Error("缺少必填参数");
      continue;
    }
    if (typeof value !== "string") throw new Error("参数格式错误");
    if (type === "string") args[name] = value;
    else if (type === "boolean") {
      if (value !== "true" && value !== "false") throw new Error("请选择是或否");
      args[name] = value === "true";
    } else {
      const n = Number(value);
      if (
        !value.trim() ||
        !Number.isFinite(n) ||
        Math.abs(n) > Number.MAX_SAFE_INTEGER ||
        (type === "integer" && !Number.isInteger(n))
      ) {
        throw new Error("请检查数字范围和类型");
      }
      args[name] = n;
    }
  }
  return args;
}

export async function requestMcp(
  projectId: string,
  sessionId: string,
  request: McpRequest,
  signal: AbortSignal,
): Promise<McpStep> {
  const url = `/api/projects/${projectId}/sessions/${sessionId}/mcp/${request.kind}`;
  const post = <T>(data: unknown) => send<T>("POST", url, data, signal);
  switch (request.kind) {
    case "discover": {
      const catalog = await post<Discovery>({ allow_external: true });
      if (!catalog.discovery_id || !Array.isArray(catalog.tools)) throw new Error();
      return catalog.tools.length
        ? { kind: "edit", catalog }
        : { kind: "start", message: "本机服务没有可用的白名单只读工具。" };
    }
    case "preview": {
      const preview = await post<Preview>({
        discovery_id: request.discoveryId,
        tool: request.tool.name,
        arguments: toolArguments(request.tool, request.fields),
      });
      if (!preview.approval_id || preview.tool !== request.tool.name || !preview.arguments)
        throw new Error();
      return { kind: "review", preview };
    }
    case "decide": {
      const { text } = await post<{ text: string | null }>({
        approval_id: request.approvalId,
        approve: request.approve,
      });
      if (request.approve ? typeof text !== "string" : text !== null) throw new Error();
      return { kind: "finished", text };
    }
  }
}

export function mcpError(error: unknown, request: McpRequest) {
  if (error instanceof ApiFailure) {
    if (error.code === 40405) return "会话不存在，请选择已有会话。";
    if (error.code === 40965) return "本机未启用此工具，请先配置 MCP 服务端口和只读白名单。";
    if (error.code === 40966) return "授权已失效或工具已变更，请重新发现并核对。";
    if (error.code === 40967) return "参数无效，请检查类型和内容。";
    if (error.code === 40968 || error.code === 40969) return error.message;
  }
  return request.kind === "decide"
    ? "未收到有效回执，决定不会重发。请先核对调用状态。"
    : "未收到有效回复，请检查连接和本机会话。";
}
