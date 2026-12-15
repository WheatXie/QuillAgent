/** 设置弹窗：左侧分区目录，右侧放那一区的内容 */
import { useEffect, useMemo, useState } from "react";
import { Info, Plug, Search, SlidersHorizontal } from "lucide-react";
import {
  api,
  type ProbeRetrievalInput,
  type RetrievalProbe,
  type RetrievalSettings,
  type RetrievalSettingsInput,
} from "@/api";
import { Badge } from "@/components/arc/badge/badge";
import { Button } from "@/components/arc/button/button";
import { Dialog, DialogContent } from "@/components/arc/dialog/dialog";
import { Input } from "@/components/arc/input/input";
import { PasswordField } from "@/components/arc/password-field/password-field";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import { Slider } from "@/components/arc/slider/slider";
import type { ChatEffort } from "@/components/arc/ai-chat/ai-chat";
import { ModelConnect } from "./ModelConnect";

const SECTIONS = [
  { id: "model", label: "模型连接", icon: Plug },
  { id: "retrieval", label: "检索模型", icon: Search },
  { id: "chat", label: "会话偏好", icon: SlidersHorizontal },
  { id: "about", label: "关于", icon: Info },
] as const;

type SectionId = (typeof SECTIONS)[number]["id"];

/** 思考强度的三档，顺序就是滑轨上的位置 */
const EFFORTS = [
  { value: "fast", label: "快答" },
  { value: "balanced", label: "标准" },
  { value: "deep", label: "深入" },
] as const;

const DEFAULT_DIMENSIONS = 1024;
const MIN_DIMENSIONS = 1;
const MAX_DIMENSIONS = 4096;

interface FormNotice {
  tone: "success" | "danger";
  text: string;
}

interface ProbeRecord {
  ok: boolean;
  summary: string;
  detail: string;
  at: string;
}

function errorMessageOf(error: unknown): string {
  return error instanceof Error ? error.message : "请求失败";
}

function originOf(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    return new URL(trimmed).origin;
  } catch {
    return null;
  }
}

function parseDimensions(raw: string): number | null {
  if (!/^\d+$/.test(raw.trim())) return null;
  const value = Number.parseInt(raw.trim(), 10);
  if (value < MIN_DIMENSIONS || value > MAX_DIMENSIONS) return null;
  return value;
}

function formatProbeSuccess(hit: RetrievalProbe): ProbeRecord {
  const embPart = `${hit.embedding.model}（${hit.embedding.dimensions} 维，${hit.embedding.latency_ms} ms）`;
  const rrPart = hit.reranker
    ? ` · 重排 ${hit.reranker.model}（${hit.reranker.result_count} 条，${hit.reranker.latency_ms} ms）`
    : "";
  return {
    ok: hit.ok,
    summary: hit.reranker ? "Embedding 与 Reranker 均已连通" : "Embedding 已连通",
    detail: `${embPart}${rrPart}`,
    at: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
  };
}

/** 检索模型分区：配置 Embedding 与可选 Reranker，并提供一键连通性测试 */
function RetrievalSection() {
  const [saved, setSaved] = useState<RetrievalSettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [embUrl, setEmbUrl] = useState("");
  const [embModel, setEmbModel] = useState("");
  const [embDims, setEmbDims] = useState(String(DEFAULT_DIMENSIONS));
  const [embKey, setEmbKey] = useState("");

  const [rrEnabled, setRrEnabled] = useState(false);
  const [rrUrl, setRrUrl] = useState("");
  const [rrModel, setRrModel] = useState("");
  const [rrKey, setRrKey] = useState("");

  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [notice, setNotice] = useState<FormNotice | null>(null);
  const [probe, setProbe] = useState<ProbeRecord | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    api
      .getRetrievalSettings(controller.signal)
      .then((next) => {
        if (controller.signal.aborted) return;
        setSaved(next);
        setEmbUrl(next.embedding.base_url);
        setEmbModel(next.embedding.model);
        setEmbDims(String(next.embedding.dimensions || DEFAULT_DIMENSIONS));
        setRrEnabled(next.reranker.enabled);
        setRrUrl(next.reranker.base_url);
        setRrModel(next.reranker.model);
        setLoadError(null);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(errorMessageOf(error));
      });
    return () => controller.abort();
  }, []);

  const embOriginChanged = useMemo(() => {
    const prev = originOf(saved?.embedding.base_url ?? "");
    const curr = originOf(embUrl);
    return Boolean(prev && curr && prev !== curr);
  }, [saved?.embedding.base_url, embUrl]);

  const rrSharesEmbOrigin = useMemo(() => {
    const embOrigin = originOf(embUrl);
    const rrOrigin = originOf(rrUrl);
    return Boolean(embOrigin && rrOrigin && embOrigin === rrOrigin);
  }, [embUrl, rrUrl]);

  const embKeyHint = embOriginChanged
    ? "需填写新地址的 Key"
    : saved?.embedding.has_api_key
      ? "留空沿用已保存的 Key"
      : "仅保存在本机";

  const rrKeyHint = rrSharesEmbOrigin
    ? "留空自动复用同源 Embedding Key"
    : saved?.reranker.has_api_key
      ? "留空沿用已保存的 Key"
      : "仅保存在本机";

  async function save() {
    const dims = parseDimensions(embDims);
    if (!embUrl.trim() || !embModel.trim()) {
      setNotice({ tone: "danger", text: "向量模型地址与模型名必填" });
      return;
    }
    if (dims === null) {
      setNotice({
        tone: "danger",
        text: `向量维度需在 ${MIN_DIMENSIONS} 到 ${MAX_DIMENSIONS} 之间`,
      });
      return;
    }
    if (rrEnabled && (!rrUrl.trim() || !rrModel.trim())) {
      setNotice({ tone: "danger", text: "开启重排时需填写地址与模型名" });
      return;
    }

    const form: RetrievalSettingsInput = {
      embedding: {
        base_url: embUrl.trim(),
        model: embModel.trim(),
        dimensions: dims,
        ...(embKey.trim() ? { api_key: embKey.trim() } : {}),
      },
      reranker: {
        enabled: rrEnabled,
        base_url: rrUrl.trim(),
        model: rrModel.trim(),
        ...(rrKey.trim() ? { api_key: rrKey.trim() } : {}),
      },
    };

    setSaving(true);
    setNotice(null);
    try {
      const next = await api.saveRetrievalSettings(form);
      setSaved(next);
      setEmbUrl(next.embedding.base_url);
      setEmbModel(next.embedding.model);
      setEmbDims(String(next.embedding.dimensions));
      setEmbKey("");
      setRrEnabled(next.reranker.enabled);
      setRrUrl(next.reranker.base_url);
      setRrModel(next.reranker.model);
      setRrKey("");
      setNotice({ tone: "success", text: "已保存" });
    } catch (error) {
      setNotice({ tone: "danger", text: errorMessageOf(error) });
    } finally {
      setSaving(false);
    }
  }

  async function test() {
    const dims = parseDimensions(embDims);
    if (embDims.trim() && dims === null) {
      setProbe({
        ok: false,
        summary: "测试未发出",
        detail: `向量维度需在 ${MIN_DIMENSIONS} 到 ${MAX_DIMENSIONS} 之间`,
        at: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
      });
      return;
    }

    const payload: ProbeRetrievalInput = {
      embedding: {
        ...(embUrl.trim() ? { base_url: embUrl.trim() } : {}),
        ...(embModel.trim() ? { model: embModel.trim() } : {}),
        ...(embKey.trim() ? { api_key: embKey.trim() } : {}),
        ...(dims !== null ? { dimensions: dims } : {}),
      },
      reranker: {
        enabled: rrEnabled,
        ...(rrUrl.trim() ? { base_url: rrUrl.trim() } : {}),
        ...(rrModel.trim() ? { model: rrModel.trim() } : {}),
        ...(rrKey.trim() ? { api_key: rrKey.trim() } : {}),
      },
    };

    setTesting(true);
    try {
      const hit = await api.testRetrievalSettings(payload);
      setProbe(formatProbeSuccess(hit));
    } catch (error) {
      setProbe({
        ok: false,
        summary: "连通性测试失败",
        detail: errorMessageOf(error),
        at: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
      });
    } finally {
      setTesting(false);
    }
  }

  if (loadError) {
    return (
      <p className="settingsAlert" role="alert">
        {loadError}
      </p>
    );
  }

  return (
    <div className="settingsSurface">
      <div className="settingRow">
        <div className="settingRowText">
          <span className="settingLabel">向量模型（Embedding）</span>
          <span className="settingHint">用于跨文献语义召回，默认 1024 维适配 pgvector。</span>
        </div>
        {saved?.embedding.configured ? (
          <Badge tone="success" size="sm" dot>
            已配置
          </Badge>
        ) : (
          <Badge tone="warning" size="sm">
            未完成
          </Badge>
        )}
      </div>

      <Input
        label="Base URL"
        placeholder="https://api.siliconflow.cn/v1"
        value={embUrl}
        onChange={(event) => setEmbUrl(event.target.value)}
        autoComplete="off"
        spellCheck={false}
      />

      <Input
        label="模型名"
        placeholder="Qwen/Qwen3-Embedding-8B"
        value={embModel}
        onChange={(event) => setEmbModel(event.target.value)}
        autoComplete="off"
        spellCheck={false}
      />

      <Input
        label="向量维度"
        type="number"
        min={MIN_DIMENSIONS}
        max={MAX_DIMENSIONS}
        value={embDims}
        onChange={(event) => setEmbDims(event.target.value)}
        description="默认 1024（MRL 截断，范围 1–4096）"
      />

      <PasswordField
        label="API Key"
        placeholder="sk-…"
        value={embKey}
        onChange={(event) => setEmbKey(event.target.value)}
        description={embKeyHint}
        autoComplete="new-password"
        spellCheck={false}
      />

      <div className="settingRow">
        <div className="settingRowText">
          <span className="settingLabel">重排模型（Reranker，可选）</span>
          <span className="settingHint">开启后对召回候选做二次精排，留空 Key 可复用同源密钥。</span>
        </div>
        <SegmentedControl
          label="重排模型"
          value={rrEnabled ? "on" : "off"}
          onValueChange={(value) => setRrEnabled(value === "on")}
          options={[
            { value: "off", label: "关" },
            { value: "on", label: "开" },
          ]}
        />
      </div>

      {rrEnabled ? (
        <>
          <Input
            label="Reranker Base URL"
            placeholder="https://api.siliconflow.cn/v1"
            value={rrUrl}
            onChange={(event) => setRrUrl(event.target.value)}
            autoComplete="off"
            spellCheck={false}
          />

          <Input
            label="Reranker 模型名"
            placeholder="Qwen/Qwen3-Reranker-8B"
            value={rrModel}
            onChange={(event) => setRrModel(event.target.value)}
            autoComplete="off"
            spellCheck={false}
          />

          <PasswordField
            label="Reranker API Key"
            placeholder="同源可留空"
            value={rrKey}
            onChange={(event) => setRrKey(event.target.value)}
            description={rrKeyHint}
            autoComplete="new-password"
            spellCheck={false}
          />
        </>
      ) : null}

      <section className="probePanel" aria-label="检索连通性测试">
        <div className="probeRequest">
          <div className="probeField">
            <span className="probeKey">向量</span>
            <span className="probeValue" title={embModel.trim() || undefined}>
              {embModel.trim()
                ? `${embModel.trim()} · ${embDims || DEFAULT_DIMENSIONS}d`
                : "未填写"}
            </span>
          </div>
          {rrEnabled ? (
            <div className="probeField">
              <span className="probeKey">重排</span>
              <span className="probeValue" title={rrModel.trim() || undefined}>
                {rrModel.trim() || "未填写"}
              </span>
            </div>
          ) : null}
          <Button
            variant="secondary"
            loading={testing}
            disabled={saving}
            onClick={() => void test()}
          >
            测试连接
          </Button>
        </div>

        <div className="probeResponse">
          {probe === null ? (
            <p className="settingsNote">还没有测试记录</p>
          ) : (
            <ul className="probeList">
              <li className="probeRow" data-tone={probe.ok ? "success" : "danger"}>
                <Badge tone={probe.ok ? "success" : "danger"} size="sm" dot>
                  {probe.ok ? "已连通" : "失败"}
                </Badge>
                <span className="probeModel">{probe.summary}</span>
                <span className="probeMeta">{probe.at}</span>
                <p className="probeMessage">{probe.detail}</p>
              </li>
            </ul>
          )}
        </div>
      </section>

      <div className="settingsActions">
        <Button variant="primary" loading={saving} disabled={testing} onClick={() => void save()}>
          保存设置
        </Button>
      </div>

      {notice ? (
        <p className="settingsResult" data-tone={notice.tone} role="status">
          {notice.text}
        </p>
      ) : null}
    </div>
  );
}

export interface SettingsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  modelId: string;
  onModelId: (id: string) => void;
  effort: ChatEffort;
  thinking: boolean;
  onPrefs: (prefs: { effort: ChatEffort; thinking: boolean }) => void;
}

export function SettingsDialog({
  open,
  onOpenChange,
  modelId,
  onModelId,
  effort,
  thinking,
  onPrefs,
}: SettingsDialogProps) {
  const [section, setSection] = useState<SectionId>("model");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="设置" className="settingsDialog" aria-describedby={undefined}>
        <div className="settingsShell">
          <nav className="settingsNav" aria-label="设置分区">
            {SECTIONS.map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.id}
                  type="button"
                  className="settingsNavItem"
                  aria-current={section === item.id ? "page" : undefined}
                  onClick={() => setSection(item.id)}
                >
                  <Icon size={16} strokeWidth={1.75} aria-hidden="true" />
                  <span>{item.label}</span>
                </button>
              );
            })}
          </nav>

          <div className="settingsPane">
            {section === "model" ? (
              <ModelConnect modelId={modelId} onModelId={onModelId} />
            ) : section === "retrieval" ? (
              <RetrievalSection />
            ) : section === "chat" ? (
              <div className="settingsSurface">
                <div className="settingRow settingRowWide">
                  <Slider
                    label="思考强度"
                    value={Math.max(
                      0,
                      EFFORTS.findIndex((item) => item.value === effort),
                    )}
                    onValueChange={(next) =>
                      onPrefs({ effort: EFFORTS[next]?.value ?? "balanced", thinking })
                    }
                    min={0}
                    max={EFFORTS.length - 1}
                    step={1}
                    marks={EFFORTS.map((item, at) => ({ value: at, label: item.label }))}
                    format={(next) => EFFORTS[next]?.label ?? ""}
                  />
                </div>

                <div className="settingRow">
                  <div className="settingRowText">
                    <span className="settingLabel">深度思考</span>
                    <span className="settingHint">先推理再作答，耗时更长。</span>
                  </div>
                  <SegmentedControl
                    label="深度思考"
                    value={thinking ? "on" : "off"}
                    onValueChange={(value) => onPrefs({ effort, thinking: value === "on" })}
                    options={[
                      { value: "off", label: "关" },
                      { value: "on", label: "开" },
                    ]}
                  />
                </div>
              </div>
            ) : (
              <div className="settingsSurface">
                <div className="settingRow">
                  <div className="settingRowText">
                    <span className="settingLabel">数据目录</span>
                  </div>
                  <span className="settingValue">data/quill.db</span>
                </div>
              </div>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
