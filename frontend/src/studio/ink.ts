/** 预置色随界面主题区分纸面与工具栏，自定 RGB 始终保留原色。 */
const chartInks = ["azure", "jade", "iris", "ochre", "rose", "sea"] as const;
export const inks = [...chartInks, "midnight", "coral"] as const;
export type PresetInk = (typeof inks)[number];
export type RgbInk = `#${string}`;
export type Ink = PresetInk | RgbInk;

export const inkFor = (index: number): PresetInk => chartInks[index % chartInks.length];
export const isRgbInk = (value: unknown): value is RgbInk =>
  typeof value === "string" && value.length === 7 && /^#[0-9a-fA-F]{6}$/.test(value);
export function isPresetInk(value: unknown): value is PresetInk {
  return inks.some((name) => name === value);
}

function color(ink: Ink, surface: "ink" | "paper") {
  if (isRgbInk(ink)) return ink;
  const name = isPresetInk(ink) ? ink : "azure";
  return `var(--${surface}-${name})`;
}
export const inkColor = (ink: Ink) => color(ink, "ink");
export const paperColor = (ink: Ink) => color(ink, "paper");
