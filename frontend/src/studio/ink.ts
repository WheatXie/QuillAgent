/** 聊天、图解和纸面共享名称。纸上的墨色始终按浅色纸张校准。 */
export const inks = ["azure", "jade", "iris", "ochre", "rose", "sea"] as const;
export type Ink = (typeof inks)[number];

export const inkFor = (index: number): Ink => inks[index % inks.length];
export const inkColor = (ink: Ink): string => `var(--ink-${ink})`;
export const paperColor = (ink: Ink): string => `var(--paper-${ink})`;
