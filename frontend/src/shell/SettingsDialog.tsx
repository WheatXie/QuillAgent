/** 设置弹窗：左侧分区目录，右侧放那一区的内容 */
import { useState } from "react";
import { Info, Plug, SlidersHorizontal } from "lucide-react";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import { Slider } from "@/components/arc/slider/slider";
import { Dialog, DialogContent } from "@/components/arc/dialog/dialog";
import type { ChatEffort } from "@/components/arc/ai-chat/ai-chat";
import { ModelConnect } from "./ModelConnect";

const SECTIONS = [
  { id: "model", label: "模型连接", icon: Plug },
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
