import { useEffect, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/arc/button/button";
import { Dialog, DialogContent } from "@/components/arc/dialog/dialog";
import type { SessionsPanelProps } from "./SessionsPanel";
import type { SettingsContentProps } from "./SettingsDialog";
import { sessionsPanel, settingsPanel } from "./panelModules";

function usePanel<T>(
  panel: {
    get: () => T;
    subscribe: (notify: () => void) => () => void;
    prepare: () => void;
  },
  active: boolean,
) {
  const state = useSyncExternalStore(panel.subscribe, panel.get);
  useEffect(() => {
    if (active) panel.prepare();
  }, [active, panel]);
  return state;
}

function Pending({ name, failed, retry }: { name: string; failed: boolean; retry: () => void }) {
  return (
    <div className="cardBody cardBodyCentered">
      {failed ? (
        <div role="alert">
          <p>{name}加载失败，请重试。</p>
          <Button variant="secondary" size="sm" onClick={retry}>
            重新加载
          </Button>
        </div>
      ) : (
        <span role="status">正在打开{name}…</span>
      )}
    </div>
  );
}

export function SessionsPanel({ active, ...props }: SessionsPanelProps & { active: boolean }) {
  const [opened, setOpened] = useState(active);
  const panel = usePanel(sessionsPanel, active);
  // 首次打开后由外层 hidden 切换可见性，保留草稿、审批与进行中的回答。
  if (!opened && !active) return null;
  if (!opened) setOpened(true);
  if (typeof panel === "string")
    return <Pending name="会话" failed={panel === "failed"} retry={sessionsPanel.prepare} />;
  return <panel.module.SessionsPanel {...props} />;
}

type SettingsProps = Omit<SettingsContentProps, "section" | "setSection"> & {
  open: boolean;
  onOpenChange: (next: boolean) => void;
};

export function SettingsDialog({ open, onOpenChange, ...props }: SettingsProps) {
  const [section, setSection] = useState<SettingsContentProps["section"]>("model");
  const panel = usePanel(settingsPanel, open);
  // 关闭键、焦点管理与分区记忆留在壳层，模块未就绪也能立即关闭。
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="设置" className="settingsDialog" aria-describedby={undefined}>
        {typeof panel === "string" ? (
          <Pending name="设置" failed={panel === "failed"} retry={settingsPanel.prepare} />
        ) : (
          <panel.module.SettingsContent {...props} section={section} setSection={setSection} />
        )}
      </DialogContent>
    </Dialog>
  );
}
