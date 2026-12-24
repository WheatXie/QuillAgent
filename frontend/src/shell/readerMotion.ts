/** 阅读与文献信息区共用动效原语：按压/移出取消、统一弹簧节奏与减动降级 */
import {
  useCallback,
  useLayoutEffect,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type RefObject,
} from "react";
import type { Transition } from "motion/react";

/** 贴合 Motion Lab 10 与 Arc 令牌的物理节奏：响应干脆、无廉价弹跳 */
export const READER_MOTION = {
  /** 控件按压与松手回弹 */
  press: { type: "spring", stiffness: 580, damping: 34 } as const satisfies Transition,
  /** 开关、指示条与图标笔画联动 */
  snappy: { type: "spring", visualDuration: 0.24, bounce: 0 } as const satisfies Transition,
  /** 查找浮层、缩放菜单等短距离浮面 */
  popover: { duration: 0.18, ease: [0.22, 1, 0.36, 1] as const } as const satisfies Transition,
  /** 退出动效更快让位，不滞留挡路 */
  exit: { duration: 0.13, ease: [0.4, 0, 1, 1] as const } as const satisfies Transition,
  /** 引用落点纸面扫入 */
  highlightIn: { duration: 0.28, ease: [0.22, 1, 0.36, 1] as const } as const satisfies Transition,
  /** 目录双端弹性指示条：前端先行，后端追上 */
  indicatorLead: { duration: 0.18, delay: 0, ease: [0.22, 1, 0.36, 1] as const } as const,
  indicatorTrail: { duration: 0.21, delay: 0.085, ease: [0.22, 1, 0.36, 1] as const } as const,
};

export interface PressHandlers {
  onPointerDown: (event: PointerEvent<HTMLElement>) => void;
  onPointerUp: () => void;
  onPointerLeave: () => void;
  onPointerCancel: () => void;
  onKeyDown: (event: KeyboardEvent<HTMLElement>) => void;
  onKeyUp: () => void;
  onBlur: () => void;
}

/**
 * 区分「按住」与「确认」：
 * - 按下立即给按压反馈
 * - 指针滑出控件边界时立即撤去按压（移出取消）
 * - 键盘空格/回车同样有按压反馈，失焦立即复位
 */
export function usePressFeedback(disabled = false): readonly [boolean, PressHandlers] {
  const [pressed, setPressed] = useState(false);

  const release = useCallback(() => {
    setPressed(false);
  }, []);

  const onPointerDown = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      if (disabled || event.button !== 0) return;
      setPressed(true);
    },
    [disabled],
  );

  const onKeyDown = useCallback(
    (event: KeyboardEvent<HTMLElement>) => {
      if (disabled) return;
      if (event.key === " " || event.key === "Enter") {
        setPressed(true);
      }
    },
    [disabled],
  );

  return [
    !disabled && pressed,
    {
      onPointerDown,
      onPointerUp: release,
      onPointerLeave: release,
      onPointerCancel: release,
      onKeyDown,
      onKeyUp: release,
      onBlur: release,
    },
  ] as const;
}

/**
 * 同步卡片最大宽度到实际可见的分栏宿主：
 * ResizablePanels 在弹性过渡（data-free）期间会给中间包装层设 min-width: var(--panel-min)，
 * 窄窗口下宿主可能比 --panel-min 更窄，导致卡片与内部容器查询按旧宽度排版并被右缘裁切。
 * 当面板正常打开且宿主比中间包装层更窄时，按宿主实宽收束卡片，使内部容器查询与控件自适应；
 * 常规宽屏或面板折叠收起时清空内联约束，保留原生布局与抽屉退场。
 */
export function useSyncCardToHostWidth(
  cardRef: RefObject<HTMLElement | null>,
  collapseFloor: number,
): void {
  useLayoutEffect(() => {
    const card = cardRef.current;
    const content = card?.parentElement;
    const host = content?.parentElement;
    if (!card || !content || !host) return;

    const sync = () => {
      const hostWidth = host.getBoundingClientRect().width;
      const contentWidth = content.getBoundingClientRect().width;
      const collapsing = host.hasAttribute("data-collapsed") || hostWidth < collapseFloor;
      if (!collapsing && hostWidth > 0 && contentWidth > hostWidth + 0.5) {
        card.style.maxWidth = `${Math.floor(hostWidth)}px`;
      } else if (card.style.maxWidth) {
        card.style.maxWidth = "";
      }
    };

    sync();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(sync);
    observer.observe(host);
    observer.observe(content);
    return () => {
      observer.disconnect();
      card.style.maxWidth = "";
    };
  }, [cardRef, collapseFloor]);
}
