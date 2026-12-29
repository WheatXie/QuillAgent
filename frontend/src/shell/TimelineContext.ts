import { createContext } from "react";
import type { TimelineTarget } from "./timelineModel";

export interface TimelineController {
  /** 当前浮窗正在展示的唯一实例目标（按 session + run/turn 唯一） */
  activeTarget: TimelineTarget | null;
  activeKey: string | null;
  open: (target: TimelineTarget, triggerEl?: HTMLElement | null) => void;
  close: () => void;
}

export const TimelineContext = createContext<TimelineController | null>(null);
