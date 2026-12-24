/**
 * 阅读区与文献信息栏的手绘状态图标（24×24 网格，1.75 统一线宽，沿笔画中心绘制）。
 * 重点状态由笔画形变直接传达，避免把图标塞进装饰色块。
 */
import { useEffect, useRef } from "react";
import { animate, motion, useMotionValue, useReducedMotion, useTransform } from "motion/react";
import { READER_MOTION } from "./readerMotion";

interface GlyphProps {
  className?: string;
}

/**
 * 缩略图侧栏开关图标：
 * 外框保持稳定，内部左竖分隔线与两条微缩页横线共用同一条展开进度（0..1），
 * 中途反复点击从当前位置无缝折返。
 */
export function ThumbnailsToggleGlyph({ open, className }: GlyphProps & { open: boolean }) {
  const reduced = useReducedMotion();
  const progress = useMotionValue(open ? 1 : 0);
  const firstRef = useRef(true);

  useEffect(() => {
    const target = open ? 1 : 0;
    if (firstRef.current || reduced) {
      firstRef.current = false;
      progress.jump(target);
      return;
    }
    const ctrl = animate(progress, target, READER_MOTION.snappy);
    return () => ctrl.stop();
  }, [open, reduced, progress]);

  const dividerX = useTransform(progress, [0, 1], [7.8, 10.6]);
  const line1X2 = useTransform(progress, [0, 1], [5.8, 8.2]);
  const line2X2 = useTransform(progress, [0, 1], [5.8, 7.6]);
  const linesOpacity = useTransform(progress, [0.15, 0.85], [0.24, 1]);
  const fillOpacity = useTransform(progress, [0, 1], [0, 0.14]);
  const fillWidth = useTransform(progress, [0, 1], [4.4, 7.2]);

  return (
    <svg
      className={className}
      width="17"
      height="17"
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
    >
      <motion.rect
        x="3.4"
        y="4.8"
        height="14.4"
        rx="2"
        fill="currentColor"
        style={{ width: fillWidth, opacity: fillOpacity }}
      />
      <rect
        x="3.2"
        y="4.6"
        width="17.6"
        height="14.8"
        rx="2.8"
        stroke="currentColor"
        strokeWidth="1.75"
      />
      <motion.line
        x1={dividerX}
        y1="4.8"
        x2={dividerX}
        y2="19.2"
        stroke="currentColor"
        strokeWidth="1.75"
      />
      <motion.line
        x1="5.6"
        y1="9.6"
        x2={line1X2}
        y2="9.6"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        style={{ opacity: linesOpacity }}
      />
      <motion.line
        x1="5.6"
        y1="13.8"
        x2={line2X2}
        y2="13.8"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        style={{ opacity: linesOpacity }}
      />
    </svg>
  );
}

/**
 * 右侧文献信息栏恢复图标：
 * 外框不动，右侧分隔线与目录短线在悬停/按压时向左轻探，暗示信息栏将从右侧展开。
 */
export function MetaRestoreGlyph({ hinted = false, className }: GlyphProps & { hinted?: boolean }) {
  const reduced = useReducedMotion();
  const progress = useMotionValue(hinted ? 1 : 0);

  useEffect(() => {
    const target = hinted ? 1 : 0;
    if (reduced) {
      progress.jump(target);
      return;
    }
    const ctrl = animate(progress, target, READER_MOTION.snappy);
    return () => ctrl.stop();
  }, [hinted, reduced, progress]);

  const dividerX = useTransform(progress, [0, 1], [16.2, 13.8]);
  const line1X1 = useTransform(progress, [0, 1], [18.4, 16.0]);
  const line2X1 = useTransform(progress, [0, 1], [18.4, 16.6]);
  const linesOpacity = useTransform(progress, [0, 1], [0.42, 1]);

  return (
    <svg
      className={className}
      width="17"
      height="17"
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
    >
      <rect
        x="3.2"
        y="4.6"
        width="17.6"
        height="14.8"
        rx="2.8"
        stroke="currentColor"
        strokeWidth="1.75"
      />
      <motion.line
        x1={dividerX}
        y1="4.8"
        x2={dividerX}
        y2="19.2"
        stroke="currentColor"
        strokeWidth="1.75"
      />
      <motion.line
        x1={line1X1}
        y1="9.6"
        x2="18.6"
        y2="9.6"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        style={{ opacity: linesOpacity }}
      />
      <motion.line
        x1={line2X1}
        y1="13.8"
        x2="18.6"
        y2="13.8"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        style={{ opacity: linesOpacity }}
      />
    </svg>
  );
}

/**
 * 查找状态图标：
 * 平时为干净的放大镜；有激活检索词或打开查找条时，镜片内温和点亮焦心环，
 * 关闭浮层后仍能一眼辨认当前文档处于检索高亮状态。
 */
export function SearchStatusGlyph({
  active,
  hasQuery,
  className,
}: GlyphProps & { active: boolean; hasQuery: boolean }) {
  const reduced = useReducedMotion();
  const focus = useMotionValue(active || hasQuery ? 1 : 0);
  const firstRef = useRef(true);

  useEffect(() => {
    const target = active || hasQuery ? 1 : 0;
    if (firstRef.current || reduced) {
      firstRef.current = false;
      focus.jump(target);
      return;
    }
    const ctrl = animate(focus, target, { duration: 0.24, ease: [0.22, 1, 0.36, 1] });
    return () => ctrl.stop();
  }, [active, hasQuery, reduced, focus]);

  const lensFillOpacity = useTransform(focus, [0, 1], [0, 0.14]);
  const dotScale = useTransform(focus, [0, 1], [0.3, 1]);
  const dotOpacity = useTransform(focus, [0.15, 1], [0, 1]);
  const handleWidth = useTransform(focus, [0, 1], [1.75, 2.05]);

  return (
    <svg
      className={className}
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
    >
      <motion.circle
        cx="10.7"
        cy="10.7"
        r="6.2"
        fill="currentColor"
        style={{ opacity: lensFillOpacity }}
      />
      <circle cx="10.7" cy="10.7" r="6.2" stroke="currentColor" strokeWidth="1.75" />
      <motion.circle
        cx="10.7"
        cy="10.7"
        r="1.9"
        fill="currentColor"
        style={{
          scale: dotScale,
          opacity: dotOpacity,
          transformOrigin: "10.7px 10.7px",
        }}
      />
      <motion.line
        x1="15.4"
        y1="15.4"
        x2="20.2"
        y2="20.2"
        stroke="currentColor"
        strokeLinecap="round"
        style={{ strokeWidth: handleWidth }}
      />
    </svg>
  );
}

/**
 * 旋转方向图标：明确区分逆时针（-1）与顺时针（1）弧线与箭头，避免镜像错位。
 */
export function RotateGlyph({ direction, className }: GlyphProps & { direction: -1 | 1 }) {
  return (
    <svg
      className={className}
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
    >
      {direction === -1 ? (
        <>
          <path
            d="M4.6 10.2A7.6 7.6 0 1 1 6.5 17.2"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
          />
          <path
            d="M4.4 5.5v4.9h4.9"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </>
      ) : (
        <>
          <path
            d="M19.4 10.2A7.6 7.6 0 1 0 17.5 17.2"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
          />
          <path
            d="M19.6 5.5v4.9h-4.9"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </>
      )}
    </svg>
  );
}

/** 缩放加减符号：去掉外圈圆环，保持 24×24 清晰笔画 */
export function ZoomStepGlyph({ kind, className }: GlyphProps & { kind: "in" | "out" }) {
  return (
    <svg
      className={className}
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
    >
      <path d="M5.5 12h13" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" />
      {kind === "in" ? (
        <path d="M12 5.5v13" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" />
      ) : null}
    </svg>
  );
}

/**
 * 阅读区未选文档时的定制双页文稿线稿：
 * 传达「桌面静候论文铺开」，不用装饰背景或通用空状态插画。
 */
export function EmptyPaperGlyph({ className }: GlyphProps) {
  return (
    <svg
      className={className}
      width="44"
      height="44"
      viewBox="0 0 44 44"
      fill="none"
      aria-hidden="true"
    >
      {/* 背页轮廓 */}
      <rect
        x="11"
        y="5.5"
        width="24"
        height="31"
        rx="4"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeOpacity="0.28"
      />
      {/* 主纸页 */}
      <rect
        x="8"
        y="8.5"
        width="24"
        height="30"
        rx="4"
        fill="var(--surface)"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeOpacity="0.72"
      />
      {/* 页眉摘要线条与一段引文标记 */}
      <line
        x1="13"
        y1="15.5"
        x2="23.5"
        y2="15.5"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeOpacity="0.78"
      />
      <line
        x1="13"
        y1="20.5"
        x2="27"
        y2="20.5"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeOpacity="0.34"
      />
      <line
        x1="13"
        y1="25"
        x2="25"
        y2="25"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeOpacity="0.34"
      />
      {/* 页边引文竖标 */}
      <line
        x1="11.2"
        y1="29.2"
        x2="11.2"
        y2="33.2"
        stroke="var(--accent-strong)"
        strokeWidth="2"
        strokeLinecap="round"
      />
      <line
        x1="14.2"
        y1="31.2"
        x2="22.8"
        y2="31.2"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeOpacity="0.46"
      />
    </svg>
  );
}
