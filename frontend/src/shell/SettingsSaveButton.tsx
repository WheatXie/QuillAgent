/** 设置页专属「保存设置」主操作按钮（模型连接与检索模型共用）：
 *  定宽透明 button 维持布局与焦点稳定，内部视觉面在「保存设置」→ 收拢正圆进度环 → 舒展「已保存」间连贯过渡。 */
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { AnimatePresence, motion, useReducedMotion, useTransform } from "motion/react";
import { useTactilePress } from "./useTactilePress";
import styles from "./SettingsSaveButton.module.css";

export interface SettingsSaveButtonProps {
  loading: boolean;
  disabled?: boolean;
  /** 仅在真实保存接口成功返回时递增，避免刷新模型或测试连接误触发 */
  savedSeq: number;
  onClick: () => void;
  label?: string;
}

const SHELL_WIDE = 104;
const SHELL_CIRCLE = 38;
const RADIUS_WIDE = 11;
const RADIUS_CIRCLE = 19;
const MIN_SPIN_MS = 560;
const SAVED_HOLD_MS = 1650;

export function SettingsSaveButton({
  loading,
  disabled = false,
  savedSeq,
  onClick,
  label = "保存设置",
}: SettingsSaveButtonProps) {
  const reduced = useReducedMotion() ?? false;
  const [settledSeq, setSettledSeq] = useState(savedSeq);
  const [dismissedSeq, setDismissedSeq] = useState(savedSeq);
  const spinStartRef = useRef(0);

  // 记录真实提交开始时间，确保毫秒级本地返回也能完整走完收拢→转动→展开节奏（不延迟真实请求）
  useEffect(() => {
    if (loading) {
      spinStartRef.current = performance.now();
    }
  }, [loading]);

  const needsSpinTail = !reduced && !disabled && savedSeq > settledSeq;
  const phase: "idle" | "saving" | "saved" = loading
    ? "saving"
    : needsSpinTail
      ? "saving"
      : !disabled && savedSeq > dismissedSeq
        ? "saved"
        : "idle";

  const isBusy = phase === "saving";
  const isBlocked = disabled || isBusy;

  // 快接口保存完成后补齐最短转动节拍，再自然展开到「已保存」
  useEffect(() => {
    if (loading || !needsSpinTail) return;
    const elapsed = spinStartRef.current > 0 ? performance.now() - spinStartRef.current : 0;
    const remain = Math.max(0, MIN_SPIN_MS - elapsed);
    const timer = window.setTimeout(() => {
      setSettledSeq(savedSeq);
    }, remain);
    return () => window.clearTimeout(timer);
  }, [loading, needsSpinTail, savedSeq]);

  // 「已保存」短暂停留后自然回到「保存设置」
  useEffect(() => {
    if (phase !== "saved") return;
    const timer = window.setTimeout(() => {
      setSettledSeq(savedSeq);
      setDismissedSeq(savedSeq);
    }, SAVED_HOLD_MS);
    return () => window.clearTimeout(timer);
  }, [phase, savedSeq]);

  // 外部进入禁用（如开始测试连接）时收起未结束的回执，避免恢复后旧回执重现
  useEffect(() => {
    if (!disabled) return;
    if (savedSeq === settledSeq && savedSeq === dismissedSeq) return;
    const timer = window.setTimeout(() => {
      setSettledSeq(savedSeq);
      setDismissedSeq(savedSeq);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [disabled, savedSeq, settledSeq, dismissedSeq]);

  const { pressed, progress, begin, end } = useTactilePress({
    reduced,
    disabled: isBlocked,
    minHoldMs: 75,
  });

  const pressScale = useTransform(progress, [0, 1], [1, 0.968]);

  const interruptSaved = () => {
    if (savedSeq > dismissedSeq || savedSeq > settledSeq) {
      setSettledSeq(savedSeq);
      setDismissedSeq(savedSeq);
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (isBlocked || event.repeat) return;
    if (event.key === " " || event.key === "Enter") {
      interruptSaved();
      begin();
    }
  };

  const handleKeyUp = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === " " || event.key === "Enter") {
      end(false);
    }
  };

  const shellAnimate =
    phase === "saving"
      ? { width: SHELL_CIRCLE, borderRadius: RADIUS_CIRCLE }
      : { width: SHELL_WIDE, borderRadius: RADIUS_WIDE };

  const shellTransition = reduced
    ? { duration: 0 }
    : phase === "saving"
      ? { duration: 0.24, ease: [0.22, 1, 0.36, 1] as const }
      : { type: "spring" as const, stiffness: 390, damping: 30, mass: 0.85 };

  return (
    <>
      <span className={styles.srOnly} role="status" aria-live="polite">
        {phase === "saved" ? "已保存" : ""}
      </span>
      <button
        type="button"
        className={styles.button}
        aria-label={label}
        disabled={isBlocked}
        aria-busy={isBusy || undefined}
        data-state={phase}
        data-pressed={pressed || undefined}
        onPointerDown={(event) => {
          if (event.button !== 0 || isBlocked) return;
          interruptSaved();
          begin();
        }}
        onPointerUp={() => end(false)}
        onPointerLeave={() => end(true)}
        onPointerCancel={() => end(true)}
        onBlur={() => end(true)}
        onKeyDown={handleKeyDown}
        onKeyUp={handleKeyUp}
        onClick={() => {
          if (isBlocked) return;
          interruptSaved();
          spinStartRef.current = performance.now();
          onClick();
        }}
      >
        <motion.span
          className={styles.shell}
          aria-hidden="true"
          initial={false}
          animate={shellAnimate}
          transition={shellTransition}
          style={reduced ? undefined : { scale: pressScale }}
        >
          <AnimatePresence initial={false}>
            {phase === "saving" ? (
              <motion.span
                key="saving"
                className={styles.ringLayer}
                initial={reduced ? false : { opacity: 0, scale: 0.86 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={
                  reduced
                    ? { opacity: 0, transition: { duration: 0 } }
                    : { opacity: 0, scale: 0.88, transition: { duration: 0.11 } }
                }
                transition={
                  reduced
                    ? { duration: 0 }
                    : { duration: 0.18, delay: 0.1, ease: [0.22, 1, 0.36, 1] }
                }
              >
                <svg className={styles.ring} viewBox="0 0 38 38" fill="none">
                  <circle
                    cx="19"
                    cy="19"
                    r="17.5"
                    stroke="currentColor"
                    strokeOpacity="0.18"
                    strokeWidth="2.1"
                  />
                  <path
                    d="M19 1.5A17.5 17.5 0 0 1 34.86 26.4"
                    stroke="currentColor"
                    strokeWidth="2.1"
                    strokeLinecap="round"
                  />
                </svg>
              </motion.span>
            ) : phase === "saved" ? (
              <motion.span
                key="saved"
                className={styles.label}
                initial={reduced ? false : { opacity: 0, scale: 0.86, filter: "blur(3px)" }}
                animate={{ opacity: 1, scale: 1, filter: "blur(0px)" }}
                exit={
                  reduced
                    ? { opacity: 0, transition: { duration: 0 } }
                    : {
                        opacity: 0,
                        scale: 0.92,
                        y: -3,
                        filter: "blur(2px)",
                        transition: { duration: 0.14 },
                      }
                }
                transition={
                  reduced
                    ? { duration: 0 }
                    : { duration: 0.24, delay: 0.08, ease: [0.22, 1, 0.36, 1] }
                }
              >
                已保存
              </motion.span>
            ) : (
              <motion.span
                key="idle"
                className={styles.label}
                initial={reduced ? false : { opacity: 0, scale: 0.9, y: 3, filter: "blur(2px)" }}
                animate={{ opacity: 1, scale: 1, y: 0, filter: "blur(0px)" }}
                exit={
                  reduced
                    ? { opacity: 0, transition: { duration: 0 } }
                    : {
                        opacity: 0,
                        scale: 0.84,
                        filter: "blur(2px)",
                        transition: { duration: 0.12 },
                      }
                }
                transition={
                  reduced
                    ? { duration: 0 }
                    : { duration: 0.2, delay: 0.05, ease: [0.22, 1, 0.36, 1] }
                }
              >
                {label}
              </motion.span>
            )}
          </AnimatePresence>
        </motion.span>
      </button>
    </>
  );
}
