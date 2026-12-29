import { useEffect, useState } from "react";
import { Feather } from "lucide-react";
import { useMotionValue } from "motion/react";
import { Pointer } from "@/components/arc/agent-cursor/agent-pointer";
import pointerStyles from "@/components/arc/agent-cursor/agent-pointer.module.css";
import { isPresetInk, isRgbInk, paperColor } from "./ink";

export function FollowCursor({ flip, ink }: { flip: boolean; ink?: string | null }) {
  const x = useMotionValue(0);
  const y = useMotionValue(0);
  const [pressed, setPressed] = useState(false);

  useEffect(() => {
    let release: number | undefined;
    const frame = requestAnimationFrame(() => {
      setPressed(true);
      release = window.setTimeout(() => setPressed(false), 140);
    });
    return () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(release);
    };
  }, []);

  return (
    <Pointer
      x={x}
      y={y}
      color={paperColor(isPresetInk(ink) || isRgbInk(ink) ? ink : "azure")}
      flip={flip}
      ready
      pressed={pressed}
      reduced={false}
      agent
    >
      <span className={pointerStyles.tagMark}>
        <Feather />
      </span>
      Quill
    </Pointer>
  );
}
