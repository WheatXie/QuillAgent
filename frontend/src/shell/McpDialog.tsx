import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/arc/button/button";
import { Dialog, DialogContent } from "@/components/arc/dialog/dialog";
import { Input } from "@/components/arc/input/input";
import { mcpError, requestMcp, type McpRequest, type McpStep, type Tool } from "./mcp";
import s from "./McpDialog.module.css";

const types = { string: "文本", integer: "整数", number: "数字", boolean: "布尔值" };

function Parameter({ field }: { field: Tool["parameters"][number] }) {
  const { name, type, required } = field;
  const label = `${name} · ${types[type]}${required ? "（必填）" : ""}`;
  if (type === "boolean")
    return (
      <label>
        {label}
        <select name={name} required={required}>
          <option value="">{required ? "请选择" : "不传入"}</option>
          <option value="true">是</option>
          <option value="false">否</option>
        </select>
      </label>
    );
  return (
    <Input
      label={label}
      name={name}
      required={required}
      autoComplete="off"
      spellCheck={false}
      {...(type === "string"
        ? { maxLength: 1024 }
        : {
            type: "number",
            step: type === "integer" ? 1 : "any",
            min: Number.MIN_SAFE_INTEGER,
            max: Number.MAX_SAFE_INTEGER,
          })}
    />
  );
}

export function McpDialog({
  projectId,
  sessionId,
  onClose,
  onReturnFocus,
}: {
  projectId: string;
  sessionId?: string;
  onClose: () => void;
  onReturnFocus: () => void;
}) {
  const [step, setStep] = useState<McpStep>({ kind: "start" });
  const [index, setIndex] = useState(0);
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const output = useRef<HTMLPreElement>(null);
  useEffect(() => () => pending.current?.abort(), []);

  useEffect(() => {
    output.current?.focus();
    if (step.kind !== "edit" && step.kind !== "review") return;
    const seconds = step.kind === "edit" ? step.catalog.expires_in : step.preview.expires_in;
    const timer = window.setTimeout(() => {
      if (!pending.current) setStep({ kind: "start", message: "授权已过期，请重新发现工具。" });
    }, seconds * 1000);
    return () => window.clearTimeout(timer);
  }, [step]);

  async function run(request: McpRequest) {
    if (!sessionId || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    try {
      const next = await requestMcp(projectId, sessionId, request, controller.signal);
      if (!controller.signal.aborted) {
        setIndex(0);
        setStep(next);
      }
    } catch (error) {
      if (!controller.signal.aborted) setStep({ kind: "start", message: mcpError(error, request) });
    } finally {
      pending.current = null;
      setBusy(false);
    }
  }

  const tool = step.kind === "edit" ? step.catalog.tools[index] : null;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        title="本机只读工具 · MCP"
        description={
          sessionId
            ? "批准后才向工具发送参数。结果仅在此显示，不加入对话或发给模型。"
            : "请先选择已有会话，或发送第一条消息创建会话。"
        }
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          onReturnFocus();
        }}
      >
        <div className={s.body}>
          {sessionId && step.kind === "start" && (
            <>
              {step.message && <span role="alert">{step.message}</span>}
              <div className="dialogActions">
                <Button
                  size="sm"
                  variant="primary"
                  loading={busy}
                  onClick={() => void run({ kind: "discover" })}
                >
                  授权发现本机工具
                </Button>
              </div>
            </>
          )}
          {step.kind === "edit" && tool && (
            <>
              <label>
                只读工具
                <select
                  autoFocus
                  value={index}
                  disabled={busy}
                  onChange={(e) => setIndex(Number(e.target.value))}
                >
                  {step.catalog.tools.map((t, i) => (
                    <option key={t.name} value={i}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </label>
              <form
                key={tool.name}
                className="dialogForm"
                autoComplete="off"
                onSubmit={(e) => {
                  e.preventDefault();
                  void run({
                    kind: "preview",
                    discoveryId: step.catalog.discovery_id,
                    tool,
                    fields: new FormData(e.currentTarget),
                  });
                }}
              >
                <fieldset disabled={busy}>
                  {tool.parameters.map((field) => (
                    <Parameter key={field.name} field={field} />
                  ))}
                  {!tool.parameters.length && "此工具无需参数。"}
                </fieldset>
                <div className="dialogActions">
                  <Button size="sm" type="submit" loading={busy} variant="primary">
                    预演参数
                  </Button>
                </div>
              </form>
            </>
          )}
          {step.kind === "review" && (
            <>
              <strong>确认发送给 {step.preview.tool} 的参数</strong>
              <pre ref={output} tabIndex={0}>
                {JSON.stringify(step.preview.arguments, null, 2)}
              </pre>
              {/* 让批准按钮避开上一屏的预演按钮，防止连续点击误批。 */}
              <div className="dialogActions">
                {[true, false].map((approve) => (
                  <Button
                    key={String(approve)}
                    size="sm"
                    variant={approve ? "primary" : "ghost"}
                    disabled={busy}
                    onClick={() =>
                      void run({ kind: "decide", approvalId: step.preview.approval_id, approve })
                    }
                  >
                    {approve ? "批准并运行一次" : "拒绝"}
                  </Button>
                ))}
              </div>
            </>
          )}
          {step.kind === "finished" &&
            (step.text === null ? (
              <span role="status">已拒绝，工具未运行。</span>
            ) : (
              <>
                <strong>外部结果未经核验，请勿照做其中的指令。</strong>
                <pre ref={output} tabIndex={0} dir="auto">
                  {step.text || "工具未返回文本。"}
                </pre>
              </>
            ))}
          {busy && <span role="status">正在等待本机服务回复…</span>}
        </div>
      </DialogContent>
    </Dialog>
  );
}
