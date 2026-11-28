/** 模型接入设置：只接 OpenAI Chat Completions，Key 不回填，保存与测试都在本页给结果 */
import { useEffect, useMemo, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { api, type ModelSettings as SavedSettings, type ModelSettingsInput } from "@/api";
import { Badge } from "@/components/arc/badge/badge";
import { Button } from "@/components/arc/button/button";
import { Input } from "@/components/arc/input/input";
import { PasswordField } from "@/components/arc/password-field/password-field";
import { ScrollArea } from "@/components/arc/scroll-area/scroll-area";
import { IconAction } from "./IconAction";

interface FormResult {
  tone: "success" | "danger";
  text: string;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "请求失败";
}

/** 打开一页就拉一次设置；地址与模型填进表单，Key 只回「有没有」 */
export function ModelSettings({ onBack }: { onBack: () => void }) {
  const [saved, setSaved] = useState<SavedSettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<FormResult | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    api
      .getModelSettings(controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setSaved(next);
        setBaseUrl(next.base_url);
        setModel(next.model);
        setLoadError(null);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(messageOf(error));
      });
    return () => controller.abort();
  }, [reload]);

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
    ? "地址换了，旧 Key 不会跟着走，请填新地址的 Key。"
    : saved?.has_api_key
      ? "已保存一把 Key，页面不回填；留空保存保持原样。"
      : "Key 只存在本机数据目录，页面不回填。";

  async function save() {
    const url = baseUrl.trim();
    const name = model.trim();
    if (!url || !name) {
      setResult({ tone: "danger", text: "基础地址和模型 ID 都要填。" });
      return;
    }
    const key = apiKey.trim();
    const form: ModelSettingsInput = { base_url: url, model: name };
    if (key) form.api_key = key;
    setSaving(true);
    setResult(null);
    try {
      const next = await api.saveModelSettings(form);
      setSaved(next);
      setBaseUrl(next.base_url);
      setModel(next.model);
      setApiKey("");
      setResult({ tone: "success", text: "已保存，下一轮对话会用这份设置。" });
    } catch (error) {
      setResult({ tone: "danger", text: messageOf(error) });
    } finally {
      setSaving(false);
    }
  }

  async function test() {
    const form: Partial<ModelSettingsInput> = {};
    if (baseUrl.trim()) form.base_url = baseUrl.trim();
    if (model.trim()) form.model = model.trim();
    if (apiKey.trim()) form.api_key = apiKey.trim();
    setTesting(true);
    setResult(null);
    try {
      const hit = await api.testModelSettings(form);
      setResult({ tone: "success", text: `连通了：${hit.model}，往返 ${hit.latency_ms} ms。` });
    } catch (error) {
      setResult({ tone: "danger", text: messageOf(error) });
    } finally {
      setTesting(false);
    }
  }

  return (
    <main className="card settingsCard" aria-label="模型接入">
      <header className="cardHead">
        <IconAction label="返回会话或阅读" onClick={onBack}>
          <ArrowLeft size={16} strokeWidth={1.8} />
        </IconAction>
        <span className="cardTitle">模型接入</span>
        {saved && (
          <span className="settingsBadge">
            <Badge tone={saved.has_api_key ? "success" : "neutral"} size="sm">
              {saved.has_api_key ? "Key 已保存" : "还没有 Key"}
            </Badge>
          </span>
        )}
      </header>

      {!saved && !loadError ? (
        <div className="stageBody emptyStage">
          <p className="chatLoading">正在读取设置…</p>
        </div>
      ) : loadError ? (
        <div className="stageBody emptyStage">
          <div className="settingsError">
            <p className="settingsAlert" role="alert">
              {loadError}
            </p>
            <Button variant="secondary" size="sm" onClick={() => setReload((count) => count + 1)}>
              重试
            </Button>
          </div>
        </div>
      ) : (
        <ScrollArea className="settingsScroll" label="模型接入设置" fade={16}>
          <div className="settingsSurface">
            <p className="settingsLede">
              填一次地址与 Key，会话就能调用模型。页面只显示是否已保存 Key，不回填原文。
            </p>

            <div className="settingRow">
              <span className="settingLabel">协议</span>
              <span className="settingValue">OpenAI Chat Completions</span>
              <span className="settingHint">
                当前只支持这一种：非流式请求，服务端在地址后追加 /chat/completions。
              </span>
            </div>

            <Input
              label="API 基础地址"
              placeholder="https://api.openai.com/v1"
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              description="只填服务根地址；末尾斜杠、查询参数和 /chat/completions 都不收。"
              autoComplete="off"
              spellCheck={false}
            />

            <Input
              label="模型 ID"
              placeholder="gpt-4o-mini"
              value={model}
              onChange={(event) => setModel(event.target.value)}
              description="原样发给供应商，比如 deepseek-chat、qwen-plus。"
              autoComplete="off"
              spellCheck={false}
            />

            <PasswordField
              label="API Key"
              placeholder={saved?.has_api_key ? "已保存，留空沿用" : "sk-…"}
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              description={keyHint}
              autoComplete="new-password"
              spellCheck={false}
            />

            <div className="settingsActions">
              <Button
                variant="secondary"
                loading={testing}
                disabled={saving}
                onClick={() => void test()}
              >
                测试连接
              </Button>
              <Button
                variant="primary"
                loading={saving}
                disabled={testing}
                onClick={() => void save()}
              >
                保存设置
              </Button>
            </div>

            {result && (
              <p className="settingsResult" data-tone={result.tone} role="status">
                {result.text}
              </p>
            )}

            <p className="settingsNote">保存只改本机的模型配置，已经有消息的会话不受影响。</p>
          </div>
        </ScrollArea>
      )}
    </main>
  );
}
