/** 外观状态仓库：明暗模式（跟随系统/浅色/深色）与强调色独立管理，本机持久化，监听系统明暗变化 */
import { useSyncExternalStore } from "react";

export type ThemeMode = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";
export type AccentTone = "blue" | "green" | "violet" | "orange";

export const DEFAULT_ACCENT: AccentTone = "blue";

export interface AppearanceState {
  mode: ThemeMode;
  resolvedTheme: ResolvedTheme;
  accent: AccentTone;
}

const THEME_MODE_KEY = "quill:theme-mode";
const ACCENT_KEY = "quill:accent";

const THEME_MODES = new Set<ThemeMode>(["system", "light", "dark"]);
const ACCENT_TONES = new Set<AccentTone>(["blue", "green", "violet", "orange"]);

function isThemeMode(value: string | null): value is ThemeMode {
  return value !== null && THEME_MODES.has(value as ThemeMode);
}

function isAccentTone(value: string | null): value is AccentTone {
  return value !== null && ACCENT_TONES.has(value as AccentTone);
}

function readSystemDark(): boolean {
  if (typeof window === "undefined" || !window.matchMedia) return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function readStoredMode(): ThemeMode {
  if (typeof window === "undefined") return "system";
  try {
    const raw = window.localStorage.getItem(THEME_MODE_KEY);
    return isThemeMode(raw) ? raw : "system";
  } catch {
    return "system";
  }
}

function readStoredAccent(): AccentTone {
  if (typeof window === "undefined") return DEFAULT_ACCENT;
  try {
    const raw = window.localStorage.getItem(ACCENT_KEY);
    return isAccentTone(raw) ? raw : DEFAULT_ACCENT;
  } catch {
    return DEFAULT_ACCENT;
  }
}

function resolveTheme(mode: ThemeMode, systemDark: boolean): ResolvedTheme {
  if (mode === "dark") return "dark";
  if (mode === "light") return "light";
  return systemDark ? "dark" : "light";
}

function applyToDocument(resolvedTheme: ResolvedTheme, accent: AccentTone) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (root.dataset.theme !== resolvedTheme) {
    root.dataset.theme = resolvedTheme;
  }
  if (root.dataset.accent !== accent) {
    root.dataset.accent = accent;
  }
  if (root.style.colorScheme !== resolvedTheme) {
    root.style.colorScheme = resolvedTheme;
  }
}

let systemDark = readSystemDark();
let state: AppearanceState = (() => {
  const mode = readStoredMode();
  const accent = readStoredAccent();
  return {
    mode,
    resolvedTheme: resolveTheme(mode, systemDark),
    accent,
  };
})();

const listeners = new Set<() => void>();
let initialized = false;

function emit() {
  for (const listener of listeners) listener();
}

function commit(nextMode: ThemeMode, nextAccent: AccentTone, nextSystemDark: boolean) {
  const nextResolved = resolveTheme(nextMode, nextSystemDark);
  systemDark = nextSystemDark;
  applyToDocument(nextResolved, nextAccent);
  if (
    state.mode === nextMode &&
    state.accent === nextAccent &&
    state.resolvedTheme === nextResolved
  ) {
    return;
  }
  state = {
    mode: nextMode,
    resolvedTheme: nextResolved,
    accent: nextAccent,
  };
  emit();
}

/** 挂载系统明暗与跨标签页存储监听，应在应用启动时调用一次 */
export function initAppearance() {
  if (initialized || typeof window === "undefined") return;
  initialized = true;

  systemDark = readSystemDark();
  commit(readStoredMode(), readStoredAccent(), systemDark);

  if (window.matchMedia) {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onSystemChange = (event: MediaQueryListEvent) => {
      // 仅更新 systemDark，只有 mode === "system" 时才会改变 resolvedTheme
      commit(state.mode, state.accent, event.matches);
    };
    if (typeof media.addEventListener === "function") {
      media.addEventListener("change", onSystemChange);
    } else if (typeof media.addListener === "function") {
      media.addListener(onSystemChange);
    }
  }

  window.addEventListener("storage", (event) => {
    if (event.key !== THEME_MODE_KEY && event.key !== ACCENT_KEY && event.key !== null) return;
    commit(readStoredMode(), readStoredAccent(), readSystemDark());
  });
}

export function setThemeMode(mode: ThemeMode) {
  try {
    window.localStorage.setItem(THEME_MODE_KEY, mode);
  } catch {
    // 禁用存储时仍保持当次会话生效
  }
  commit(mode, state.accent, systemDark);
}

export function setAccentTone(accent: AccentTone) {
  try {
    window.localStorage.setItem(ACCENT_KEY, accent);
  } catch {
    // 禁用存储时仍保持当次会话生效
  }
  commit(state.mode, accent, systemDark);
}

export function resetAppearance() {
  setThemeMode("system");
  setAccentTone(DEFAULT_ACCENT);
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): AppearanceState {
  return state;
}

export function useAppearance(): AppearanceState {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
