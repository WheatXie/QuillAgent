import type { StreamTurnInput } from "@/api";

export function buildTurnRequestPayload(input: StreamTurnInput): Record<string, unknown> {
  const payloadBody: Record<string, unknown> = { content: input.content };
  if (input.effort) payloadBody.effort = input.effort;
  if (input.resume_id) payloadBody.resume_id = input.resume_id;
  if (input.show_reasoning !== undefined) payloadBody.show_reasoning = input.show_reasoning;
  if (input.model) payloadBody.model = input.model;
  if (input.file_id) payloadBody.file_id = input.file_id;
  if (input.scope) payloadBody.scope = input.scope;
  if (input.mode) payloadBody.mode = input.mode;
  if (input.team && input.mode === "agent" && !input.resume_id) {
    payloadBody.team = true;
    payloadBody.team_policy = "dynamic";
  }
  if (input.active_file_id) payloadBody.active_file_id = input.active_file_id;
  if (input.active_file_id && input.reading_context && input.mode !== "rag") {
    const rc = input.reading_context;
    const sanitizedContext: Record<string, unknown> = {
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
  return payloadBody;
}

export function buildStreamTurnUrl(
  sessionId: string,
  options: { trace?: boolean; resumable?: boolean; activity?: boolean },
): string {
  const base = `/api/sessions/${encodeURIComponent(sessionId)}/turns/stream`;
  const params = new URLSearchParams();
  if (options.resumable) params.set("resumable", "true");
  if (options.trace) params.set("trace", "true");
  if (options.activity) params.set("activity", "true");
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}
