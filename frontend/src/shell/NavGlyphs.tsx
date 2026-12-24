/** 侧栏定制导航图标：24×24 统一线宽，选中时沿外轮廓向内填充、内部细节镂空，保持重心稳定 */
import { useId, useLayoutEffect, useRef } from "react";
import { animate, motion, useMotionValue, useReducedMotion, useTransform } from "motion/react";
import type { AnimationPlaybackControls } from "motion/react";

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

export interface NavGlyphProps {
  active: boolean;
}

function useGlyphFill(active: boolean) {
  const reduced = useReducedMotion() ?? false;
  const target = active ? 1 : 0;
  const fill = useMotionValue(target);
  const pop = useMotionValue(1);
  const fillCtrl = useRef<AnimationPlaybackControls | null>(null);
  const popCtrl = useRef<AnimationPlaybackControls | null>(null);
  const prevActive = useRef<boolean | null>(null);

  useLayoutEffect(() => {
    fillCtrl.current?.stop();
    popCtrl.current?.stop();

    if (prevActive.current === null) {
      prevActive.current = active;
      fill.jump(target);
      pop.jump(1);
      return;
    }

    const becameActive = !prevActive.current && active;
    prevActive.current = active;

    if (reduced) {
      fill.jump(target);
      pop.jump(1);
      return;
    }

    fillCtrl.current = animate(fill, target, {
      duration: active ? 0.32 : 0.24,
      ease: [0.22, 1, 0.36, 1],
    });

    if (becameActive) {
      popCtrl.current = animate(pop, [1, 1.09, 1], {
        duration: 0.3,
        times: [0, 0.42, 1],
        ease: [0.22, 1, 0.36, 1],
      });
    } else {
      pop.jump(1);
    }

    return () => {
      fillCtrl.current?.stop();
      popCtrl.current?.stop();
    };
  }, [active, reduced, target, fill, pop]);

  return { fill, pop };
}

const FOLIO_PATH =
  "M 3.6 7.5 A 2.1 2.1 0 0 1 5.7 5.4 H 9.5 L 11.4 7.4 H 18.3 A 2.1 2.1 0 0 1 20.4 9.5 V 17.3 A 2.1 2.1 0 0 1 18.3 19.4 H 5.7 A 2.1 2.1 0 0 1 3.6 17.3 Z";

/** 文献卷宗图标：选中时主体向内实心填充，内部两条纸面横线先收细再镂空 */
export function FilesGlyph({ active }: NavGlyphProps) {
  const uid = useId();
  const { fill, pop } = useGlyphFill(active);

  const inwardStroke = useTransform(() => fill.get() * 16.5);
  const inwardOpacity = useTransform(() => clamp(fill.get() * 4.5, 0, 1));
  const detailOutStroke = useTransform(() => {
    const t = clamp(fill.get() / 0.44, 0, 1);
    return 1.65 - t * 1.15;
  });
  const detailOutOpacity = useTransform(() => 1 - clamp(fill.get() / 0.44, 0, 1));
  const knockoutStroke = useTransform(() => {
    const t = clamp((fill.get() - 0.42) / 0.58, 0, 1);
    return t * 1.7;
  });

  return (
    <motion.svg
      className="shelfNavGlyph"
      viewBox="0 0 24 24"
      aria-hidden="true"
      style={{ scale: pop }}
    >
      <defs>
        <clipPath id={`${uid}-clip`}>
          <path d={FOLIO_PATH} />
        </clipPath>
        <mask id={`${uid}-mask`}>
          <rect x="0" y="0" width="24" height="24" fill="white" />
          <motion.line
            x1="7.8"
            y1="12.1"
            x2="16.2"
            y2="12.1"
            stroke="black"
            strokeLinecap="round"
            style={{ strokeWidth: knockoutStroke }}
          />
          <motion.line
            x1="7.8"
            y1="15.3"
            x2="13.2"
            y2="15.3"
            stroke="black"
            strokeLinecap="round"
            style={{ strokeWidth: knockoutStroke }}
          />
        </mask>
      </defs>

      <g mask={`url(#${uid}-mask)`}>
        <g clipPath={`url(#${uid}-clip)`}>
          <motion.path
            d={FOLIO_PATH}
            fill="none"
            stroke="currentColor"
            strokeLinejoin="round"
            style={{ strokeWidth: inwardStroke, opacity: inwardOpacity }}
          />
        </g>
        <path
          d={FOLIO_PATH}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.75"
          strokeLinejoin="round"
        />
      </g>

      <motion.g style={{ opacity: detailOutOpacity }} stroke="currentColor" strokeLinecap="round">
        <motion.line
          x1="7.8"
          y1="12.1"
          x2="16.2"
          y2="12.1"
          style={{ strokeWidth: detailOutStroke }}
        />
        <motion.line
          x1="7.8"
          y1="15.3"
          x2="13.2"
          y2="15.3"
          style={{ strokeWidth: detailOutStroke }}
        />
      </motion.g>
    </motion.svg>
  );
}

const DIALOG_PATH =
  "M 6.4 4.5 H 17.6 A 2.2 2.2 0 0 1 19.8 6.7 V 14.1 A 2.2 2.2 0 0 1 17.6 16.3 H 9.9 L 5.7 19.5 C 5.25 19.85 4.6 19.52 4.6 18.95 V 15.6 A 2.2 2.2 0 0 1 4.2 14.2 V 6.7 A 2.2 2.2 0 0 1 6.4 4.5 Z";

/** 研究对话图标：克制对话泡外轮廓，选中向内填满、两条引文横线转为镂空负形 */
export function SessionsGlyph({ active }: NavGlyphProps) {
  const uid = useId();
  const { fill, pop } = useGlyphFill(active);

  const inwardStroke = useTransform(() => fill.get() * 16.5);
  const inwardOpacity = useTransform(() => clamp(fill.get() * 4.5, 0, 1));
  const detailOutStroke = useTransform(() => {
    const t = clamp(fill.get() / 0.44, 0, 1);
    return 1.65 - t * 1.15;
  });
  const detailOutOpacity = useTransform(() => 1 - clamp(fill.get() / 0.44, 0, 1));
  const knockoutStroke = useTransform(() => {
    const t = clamp((fill.get() - 0.42) / 0.58, 0, 1);
    return t * 1.7;
  });

  return (
    <motion.svg
      className="shelfNavGlyph"
      viewBox="0 0 24 24"
      aria-hidden="true"
      style={{ scale: pop }}
    >
      <defs>
        <clipPath id={`${uid}-clip`}>
          <path d={DIALOG_PATH} />
        </clipPath>
        <mask id={`${uid}-mask`}>
          <rect x="0" y="0" width="24" height="24" fill="white" />
          <motion.line
            x1="8.0"
            y1="9.1"
            x2="16.0"
            y2="9.1"
            stroke="black"
            strokeLinecap="round"
            style={{ strokeWidth: knockoutStroke }}
          />
          <motion.line
            x1="8.0"
            y1="12.3"
            x2="13.1"
            y2="12.3"
            stroke="black"
            strokeLinecap="round"
            style={{ strokeWidth: knockoutStroke }}
          />
        </mask>
      </defs>

      <g mask={`url(#${uid}-mask)`}>
        <g clipPath={`url(#${uid}-clip)`}>
          <motion.path
            d={DIALOG_PATH}
            fill="none"
            stroke="currentColor"
            strokeLinejoin="round"
            style={{ strokeWidth: inwardStroke, opacity: inwardOpacity }}
          />
        </g>
        <path
          d={DIALOG_PATH}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.75"
          strokeLinejoin="round"
        />
      </g>

      <motion.g style={{ opacity: detailOutOpacity }} stroke="currentColor" strokeLinecap="round">
        <motion.line
          x1="8.0"
          y1="9.1"
          x2="16.0"
          y2="9.1"
          style={{ strokeWidth: detailOutStroke }}
        />
        <motion.line
          x1="8.0"
          y1="12.3"
          x2="13.1"
          y2="12.3"
          style={{ strokeWidth: detailOutStroke }}
        />
      </motion.g>
    </motion.svg>
  );
}

const DIAL_PATH =
  "M 10.6 4.4 Q 12 3.6 13.4 4.4 L 17.85 7.0 Q 19.25 7.8 19.25 9.4 L 19.25 14.6 Q 19.25 16.2 17.85 17.0 L 13.4 19.6 Q 12 20.4 10.6 19.6 L 6.15 17.0 Q 4.75 16.2 4.75 14.6 L 4.75 9.4 Q 4.75 7.8 6.15 7.0 Z";

/** 设置旋钮图标：圆角六棱几何外廓 + 中央光圈孔，打开设置时顺转 30° 并向内填满、孔洞保持镂空 */
export function SettingsGlyph({ active }: NavGlyphProps) {
  const uid = useId();
  const { fill, pop } = useGlyphFill(active);

  const inwardStroke = useTransform(() => fill.get() * 16.5);
  const inwardOpacity = useTransform(() => clamp(fill.get() * 4.5, 0, 1));
  const rotate = useTransform(() => fill.get() * 30);
  const ringOutOpacity = useTransform(() => 1 - clamp(fill.get() / 0.44, 0, 1));
  const holeRadius = useTransform(() => {
    const t = clamp((fill.get() - 0.36) / 0.64, 0, 1);
    return t * 3.1;
  });

  return (
    <motion.svg
      className="shelfNavGlyph"
      viewBox="0 0 24 24"
      aria-hidden="true"
      style={{ scale: pop, rotate }}
    >
      <defs>
        <clipPath id={`${uid}-clip`}>
          <path d={DIAL_PATH} />
        </clipPath>
        <mask id={`${uid}-mask`}>
          <rect x="0" y="0" width="24" height="24" fill="white" />
          <motion.circle cx="12" cy="12" fill="black" r={holeRadius} />
        </mask>
      </defs>

      <g mask={`url(#${uid}-mask)`}>
        <g clipPath={`url(#${uid}-clip)`}>
          <motion.path
            d={DIAL_PATH}
            fill="none"
            stroke="currentColor"
            strokeLinejoin="round"
            style={{ strokeWidth: inwardStroke, opacity: inwardOpacity }}
          />
        </g>
        <path
          d={DIAL_PATH}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.75"
          strokeLinejoin="round"
        />
      </g>

      <motion.circle
        cx="12"
        cy="12"
        r="2.9"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.75"
        style={{ opacity: ringOutOpacity }}
      />
    </motion.svg>
  );
}
