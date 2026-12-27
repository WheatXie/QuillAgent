import { useEffect, useRef } from "react";
import { useReducedMotion } from "motion/react";
import s from "./AgentStage.module.css";

/** 低密度微粒沿纸面外缘流动，中央正文区降低亮度。隐藏标签页不安排新帧。 */
export function AgentField() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const reduced = useReducedMotion();
  useEffect(() => {
    const paper = canvas.current;
    const ctx = paper?.getContext("2d");
    if (!paper || !ctx || reduced) return;
    let w = 0,
      h = 0,
      id = 0,
      previous = 0;
    // 以视口坐标生成，窗口缩放时不重新洗牌。
    const particles = Array.from({ length: 440 }, (_, i) => ({
      u: (i * 0.618033989) % 1,
      v: (i * 0.414213562) % 1,
      seed: i * 2.4,
      r: 0.72 + (i % 13) / 13,
    }));
    function resize() {
      if (!paper || !ctx) return;
      w = paper.clientWidth;
      h = paper.clientHeight;
      const pixelRatio = Math.min(window.devicePixelRatio, 1.5);
      paper.width = Math.round(pixelRatio * w);
      paper.height = Math.round(pixelRatio * h);
      ctx.scale(pixelRatio, pixelRatio);
      ctx.fillStyle = getComputedStyle(paper).color;
    }
    function paint(stamp: number) {
      if (!ctx) return;
      id = requestAnimationFrame(paint);
      if (stamp - previous < 32) return;
      previous = stamp;
      ctx.clearRect(0, 0, w, h);
      const t = stamp / 1000;
      const count = Math.min(particles.length, Math.ceil((w * h) / 4100));
      for (let i = 0; i < count; i++) {
        const p = particles[i];
        const drift = t * (0.36 + p.r * 0.13) + p.seed;
        const x = w * p.u + Math.sin(drift) * 10;
        const y = h * p.v + Math.cos(drift + p.u * 3.1) * 16;
        const edge = Math.min(p.u, 1 - p.u, p.v, 1 - p.v);
        const emphasis = 0.13 + 0.68 * Math.exp(-14 * edge);
        const pulse = Math.pow((1 + Math.sin(t * 1.4 - p.u * 5.7 - p.v * 3.2 + p.seed)) * 0.5, 1.6);
        ctx.globalAlpha = emphasis * (0.26 + 0.74 * pulse);
        const r = p.r * (0.76 + pulse * 0.52);
        ctx.beginPath();
        if (i % 9 === 0 && pulse > 0.58) {
          const a = r * 2.35;
          ctx.moveTo(x - a, y);
          ctx.quadraticCurveTo(x - 0.4, y - 0.4, x, y - a);
          ctx.quadraticCurveTo(x + 0.4, y - 0.4, x + a, y);
          ctx.quadraticCurveTo(x + 0.4, y + 0.4, x, y + a);
          ctx.quadraticCurveTo(x - 0.4, y + 0.4, x - a, y);
        } else ctx.arc(x, y, r, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    function visibility() {
      cancelAnimationFrame(id);
      if (!document.hidden) id = requestAnimationFrame(paint);
    }
    const layout = new ResizeObserver(resize);
    layout.observe(paper);
    resize();
    visibility();
    document.addEventListener("visibilitychange", visibility);
    return () => {
      cancelAnimationFrame(id);
      layout.disconnect();
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [reduced]);
  return <canvas aria-hidden className={s.field} ref={canvas} />;
}
