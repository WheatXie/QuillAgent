/** 模型连接：地址、Key、拉取可用模型、挑一个默认模型，保存与连接测试都在这里给结果 */
import { useEffect, useMemo, useState } from "react";
import { Check, RefreshCw } from "lucide-react";
import { api, type ModelSettings as SavedSettings, type ModelSettingsInput } from "@/api";
import { Badge } from "@/components/arc/badge/badge";
import { Button } from "@/components/arc/button/button";
import { Input } from "@/components/arc/input/input";
import { PasswordField } from "@/components/arc/password-field/password-field";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import { IconAction } from "./IconAction";
import { ModelLogo } from "./ModelLogo";
import { providerLabel } from "./modelMarks";
import { resolveVisionForModelForm } from "./readingContext";
import { SettingsSaveButton } from "./SettingsSaveButton";

interface FormResult {
  tone: "success" | "danger";
  text: string;
}

/** 一次连接测试的返回，够填一条投递记录 */
interface Probe {
  id: number;
  ok: boolean;
  model: string;
  latency: number;
  message: string;
  /** 模型这次回了什么，取前 200 字 */
  reply: string;
  at: string;
}

const PROBE_LIMIT = 3;

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "请求失败";
}

/** 只留时分秒，测试间隔通常很短 */
function clockOf(date: Date): string {
  return date.toLocaleTimeString("zh-CN", { hour12: false });
}

export interface ModelConnectProps {
  /** 当前会话在用的模型 id */
  modelId: string;
  /** 选中的模型回写到会话 */
  onModelId: (id: string) => void;
}

/** 进来先读一次已保存的设置，Key 只显示「有没有」 */
export function ModelConnect({ modelId, onModelId }: ModelConnectProps) {
  const [saved, setSaved] = useState<SavedSettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  // undefined = 还没拉过（等于加载中），null = 拉过但没有结果
  const [models, setModels] = useState<string[] | null | undefined>(undefined);
  const [listing, setListing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedSeq, setSavedSeq] = useState(0);
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<FormResult | null>(null);
  const [probes, setProbes] = useState<Probe[]>([]);
  // 视觉能力严格按 (base_url, model) 绑定，切换模型或地址绝不继承旧勾选
  const [visionOverride, setVisionOverride] = useState<{ key: string; value: boolean } | null>(
    null,
  );

  const visionKey = `${baseUrl.trim()}|${modelId.trim()}`;
  const supportsVision = resolveVisionForModelForm({
    savedBaseUrl: saved?.base_url ?? "",
    savedModel: saved?.model ?? "",
    savedSupportsVision: Boolean(saved?.supports_vision),
    currentBaseUrl: baseUrl,
    currentModel: modelId,
    explicitOverride: visionOverride,
  });

  useEffect(() => {
    const controller = new AbortController();
    api
      .getModelSettings(controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setSaved(next);
        setBaseUrl(next.base_url);
        setLoadError(null);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(messageOf(error));
      });
    return () => controller.abort();
  }, []);

  // 打开设置就把模型列出来：这不改变任何设置，只是让「文件里已配好」时不用再点一次刷新
  useEffect(() => {
    if (!saved?.base_url) return;
    let live = true;
    void api
      .listModels({ base_url: saved.base_url })
      .then((ids) => {
        if (live) setModels(ids);
      })
      .catch(() => {
        if (live) setModels(null);
      });
    return () => {
      live = false;
    };
  }, [saved?.base_url]);

  // 换了主机就不该再指望旧 Key，提示一句，省得保存后才发现调用失败
  const originChanged = useMemo(() => {
    if (!saved?.base_url || !baseUrl.trim()) return false;
    try {
      return new URL(saved.base_url).origin !== new URL(baseUrl.trim()).origin;
    } catch {
      return false;
    }
  }, [saved?.base_url, baseUrl]);

  const keyHint = originChanged
    ? "需填写新地址的 Key"
    : saved?.has_api_key
      ? "留空沿用已保存的 Key"
      : "仅保存在本机";

  /** 按当前表单去问上游要模型列表；Key 留空时用已存的那把 */
  async function detect() {
    setListing(true);
    setResult(null);
    try {
      const form: { base_url?: string; api_key?: string } = {};
      if (baseUrl.trim()) form.base_url = baseUrl.trim();
      if (apiKey.trim()) form.api_key = apiKey.trim();
      const ids = await api.listModels(form);
      setModels(ids);
      setResult({
        tone: "success",
        text: ids.length ? `${ids.length} 个模型` : "未返回模型",
      });
    } catch (error) {
      setModels(null);
      setResult({ tone: "danger", text: messageOf(error) });
    } finally {
      setListing(false);
    }
  }

  /** 按当前表单发一条测试消息，把每次返回按时间倒序记下来 */
  async function test() {
    const form: Partial<ModelSettingsInput> = {};
    if (baseUrl.trim()) form.base_url = baseUrl.trim();
    if (modelId.trim()) form.model = modelId.trim();
    if (apiKey.trim()) form.api_key = apiKey.trim();
    setTesting(true);
    try {
      const hit = await api.testModelSettings(form);
      const probe: Probe = {
        id: Date.now(),
        ok: hit.ok,
        model: hit.model,
        latency: hit.latency_ms,
        message: hit.ok ? "模型已响应" : "模型未响应",
        reply: hit.reply ?? "",
        at: clockOf(new Date()),
      };
      setProbes((current) => [probe, ...current].slice(0, PROBE_LIMIT));
    } catch (error) {
      const probe: Probe = {
        id: Date.now(),
        ok: false,
        model: modelId || "未选择模型",
        latency: 0,
        message: messageOf(error),
        reply: "",
        at: clockOf(new Date()),
      };
      setProbes((current) => [probe, ...current].slice(0, PROBE_LIMIT));
    } finally {
      setTesting(false);
    }
  }

  async function save() {
    const url = baseUrl.trim();
    const name = modelId.trim();
    if (!url || !name) {
      setResult({ tone: "danger", text: "地址与模型 ID 必填" });
      return;
    }
    const form: ModelSettingsInput = {
      base_url: url,
      model: name,
      supports_vision: supportsVision,
    };
    if (apiKey.trim()) form.api_key = apiKey.trim();
    setSaving(true);
    setResult(null);
    try {
      const next = await api.saveModelSettings(form);
      setSaved(next);
      setBaseUrl(next.base_url);
      setApiKey("");
      setVisionOverride(null);
      setSavedSeq((count) => count + 1);
    } catch (error) {
      setResult({ tone: "danger", text: messageOf(error) });
    } finally {
      setSaving(false);
    }
  }

  if (loadError) {
    return (
      <div className="settingsBody">
        <p className="settingsAlert" role="alert">
          {loadError}
        </p>
      </div>
    );
  }

  return (
    <div className="settingsSection">
      <div className="settingsBody">
        <div className="settingsSurface">
          <div className="settingsGroup">
            <div className="settingRow">
              <span className="settingLabel">接口连接</span>
              {saved && !saved.has_api_key ? (
                <Badge tone="warning" size="sm">
                  还没有 Key
                </Badge>
              ) : null}
            </div>

            <Input
              label="基础地址"
              placeholder="https://api.openai.com/v1"
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              autoComplete="off"
              spellCheck={false}
            />

            <PasswordField
              label="API Key"
              placeholder="sk-…"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              description={keyHint}
              autoComplete="new-password"
              spellCheck={false}
            />
          </div>

          <div className="settingsGroup">
            <div className="modelHead">
              <span className="settingLabel">可用模型</span>
              <span className="modelHeadMeta" title={modelId || undefined}>
                <span className="modelHeadCurrent">{modelId ? `当前 ${modelId}` : "还没选"}</span>
              </span>
              <IconAction label="刷新列表" onClick={() => void detect()} disabled={listing}>
                <RefreshCw size={15} strokeWidth={1.75} className={listing ? "spin" : undefined} />
              </IconAction>
            </div>

            {models === undefined || listing ? (
              <p className="settingsNote">加载中…</p>
            ) : models === null ? (
              <p className="settingsNote">未加载模型列表</p>
            ) : models.length === 0 ? (
              <p className="settingsNote">未返回模型</p>
            ) : (
              <ul className="modelList">
                {models.map((id) => (
                  <li key={id}>
                    <button
                      type="button"
                      className="modelRow"
                      data-active={id === modelId || undefined}
                      aria-pressed={id === modelId}
                      onClick={() => onModelId(id)}
                    >
                      <ModelLogo id={id} />
                      <span className="modelName" title={id}>
                        {id}
                      </span>
                      <span className="modelProvider">{providerLabel(id)}</span>
                      {id === modelId ? (
                        <Check
                          size={15}
                          strokeWidth={2}
                          className="modelChecked"
                          aria-hidden="true"
                        />
                      ) : null}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="settingsGroup">
            <div className="settingRow">
              <div className="settingRowText">
                <span className="settingLabel">局部读图能力（视觉模型）</span>
                <span className="settingHint">
                  仅当当前地址与模型支持图像理解时开启；换模型或换地址后默认关闭，发问时仍需逐轮授权单个选框。
                </span>
              </div>
              <SegmentedControl
                label="局部读图能力"
                value={supportsVision ? "on" : "off"}
                onValueChange={(value) =>
                  setVisionOverride({ key: visionKey, value: value === "on" })
                }
                options={[
                  { value: "off", label: "关" },
                  { value: "on", label: "支持" },
                ]}
              />
            </div>
          </div>

          {/* 连接测试：独立于保存主操作，顶部给目标与触发键，下方记每次返回 */}
          <section className="probePanel" aria-label="连接测试">
            <div className="probeRequest">
              <div className="probeHead">
                <span className="probeTitle">连接测试</span>
                <Button
                  variant="secondary"
                  size="sm"
                  loading={testing}
                  disabled={saving}
                  onClick={() => void test()}
                >
                  发送测试
                </Button>
              </div>
              <div className="probeFields">
                <div className="probeField">
                  <span className="probeKey">地址</span>
                  <span className="probeValue" title={baseUrl.trim() || undefined}>
                    {baseUrl.trim() || "未填写"}
                  </span>
                </div>
                <div className="probeField">
                  <span className="probeKey">模型</span>
                  <span className="probeValue" title={modelId || undefined}>
                    {modelId || "未选择"}
                  </span>
                </div>
              </div>
            </div>

            <div className="probeResponse">
              {probes.length === 0 ? (
                <p className="settingsNote">还没有测试记录</p>
              ) : (
                <ul className="probeList">
                  {probes.map((probe) => (
                    <li
                      key={probe.id}
                      className="probeRow"
                      data-tone={probe.ok ? "success" : "danger"}
                    >
                      <Badge tone={probe.ok ? "success" : "danger"} size="sm" dot>
                        {probe.ok ? "已连通" : "失败"}
                      </Badge>
                      <span className="probeModel" title={probe.model}>
                        {probe.model}
                      </span>
                      <span className="probeMeta">
                        {probe.ok ? `${probe.latency} ms · ` : ""}
                        {probe.at}
                      </span>
                      <p className="probeMessage">{probe.message}</p>
                      {probe.reply.trim() && <pre className="probeReply">{probe.reply}</pre>}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </section>
        </div>
      </div>

      <div className="settingsFooter">
        <div className="settingsActions">
          {result && (
            <p className="settingsResult" data-tone={result.tone} role="status">
              {result.text}
            </p>
          )}
          <SettingsSaveButton
            loading={saving}
            disabled={testing}
            savedSeq={savedSeq}
            onClick={() => void save()}
          />
        </div>
      </div>
    </div>
  );
}
