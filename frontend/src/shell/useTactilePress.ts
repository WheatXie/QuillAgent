import { useEffect, useRef, useState } from "react";
import { animate, useMotionValue, type ValueAnimationTransition } from "motion/react";

export interface UseTactilePressOptions {
  reduced: boolean;
  disabled?: boolean;
  /** 轻点时最短保留的按压可见时长（ms），确保快速点击也有触感反馈 */
  minHoldMs?: number;
  pressSpring?: ValueAnimationTransition<number>;
  releaseSpring?: ValueAnimationTransition<number>;
}

const DEFAULT_PRESS_SPRING: ValueAnimationTransition<number> = {
  type: "spring",
  stiffness: 600,
  damping: 32,
  mass: 0.72,
};

const DEFAULT_RELEASE_SPRING: ValueAnimationTransition<number> = {
  type: "spring",
  stiffness: 460,
  damping: 28,
  mass: 0.75,
};

/**
 * 局部共用按压反馈 hook：
 * - 统一管理最短按压保持计时器、移出/失焦立即取消、以及卸载时的计时器与动画清理
 * - 具体弹簧曲线、保持时长与形变映射仍由调用方自行决定
 */
export function useTactilePress({
  reduced,
  disabled = false,
  minHoldMs = 70,
  pressSpring = DEFAULT_PRESS_SPRING,
  releaseSpring = DEFAULT_RELEASE_SPRING,
}: UseTactilePressOptions) {
  const [pressed, setPressed] = useState(false);
  const progress = useMotionValue(0);
  const startedAt = useRef(0);
  const releaseTimer = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (releaseTimer.current !== null) {
        window.clearTimeout(releaseTimer.current);
        releaseTimer.current = null;
      }
    };
  }, []);

  const active = pressed && !disabled;

  useEffect(() => {
    const target = active ? 1 : 0;
    if (reduced) {
      progress.jump(target);
      return;
    }
    const controls = animate(progress, target, active ? pressSpring : releaseSpring);
    return () => controls.stop();
  }, [active, reduced, progress, pressSpring, releaseSpring]);

  const begin = () => {
    if (disabled) return;
    if (releaseTimer.current !== null) {
      window.clearTimeout(releaseTimer.current);
      releaseTimer.current = null;
    }
    startedAt.current = performance.now();
    setPressed(true);
  };

  const end = (immediate: boolean) => {
    if (releaseTimer.current !== null) {
      window.clearTimeout(releaseTimer.current);
      releaseTimer.current = null;
    }
    if (immediate || reduced || minHoldMs <= 0) {
      setPressed(false);
      return;
    }
    const remain = Math.max(0, minHoldMs - (performance.now() - startedAt.current));
    if (remain === 0) {
      setPressed(false);
    } else {
      releaseTimer.current = window.setTimeout(() => {
        setPressed(false);
        releaseTimer.current = null;
      }, remain);
    }
  };

  return { pressed: active, progress, begin, end };
}
