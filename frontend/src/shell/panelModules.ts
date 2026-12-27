/** 预热只下载代码，不会挂载会话、拉取运行历史或打开设置。失败后可显式重试。 */
export function panelModule<T>(load: () => Promise<T>) {
  const listeners = new Set<() => void>();
  type State = "idle" | "loading" | "failed" | { module: T };
  let state: State = "idle";
  function publish(next: State) {
    state = next;
    listeners.forEach((notify) => notify());
  }
  return {
    get: () => state,
    subscribe: (notify: () => void) => {
      listeners.add(notify);
      return () => {
        listeners.delete(notify);
      };
    },
    prepare: () => {
      if (state !== "idle" && state !== "failed") return;
      publish("loading");
      void load().then(
        (module) => publish({ module }),
        () => publish("failed"),
      );
    },
  };
}

export const sessionsPanel = panelModule(() => import("./SessionsPanel"));
export const settingsPanel = panelModule(() => import("./SettingsDialog"));
