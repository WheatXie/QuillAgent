import { useId, useState } from "react";
import * as Tooltip from "@radix-ui/react-tooltip";
import { Feather, MessageSquareText } from "lucide-react";
import { paperColor, inkColor } from "./ink";
import type { Mark } from "./protocol";
import s from "./PassageHint.module.css";

/** 一个说明对应若干行。命中范围按各行分别设置，换栏空白不能误触。 */
export function PassageHint({
  mark,
  open,
  active,
  erasable = false,
}: {
  mark: Mark;
  open: (m: Mark) => void;
  active: boolean;
  erasable?: boolean;
}) {
  const [current, show] = useState<number | null>(null);
  const ident = useId();
  const agent = mark.author === "agent";
  const title = agent ? "Agent 批注" : "文字批注";
  const Glyph = agent ? Feather : MessageSquareText;
  return (
    <Tooltip.Provider delayDuration={160} skipDelayDuration={350}>
      {mark.regions?.map(([x, y, r, b], i) => (
        <Tooltip.Root
          key={i}
          open={active && !!mark.text && current === i}
          onOpenChange={(on) => show((prev) => (on ? i : prev === i ? null : prev))}
        >
          <Tooltip.Trigger asChild>
            <button
              type="button"
              className={s.line}
              style={{
                left: x * 100 + "%",
                top: y * 100 + "%",
                width: (r - x) * 100 + "%",
                height: (b - y) * 100 + "%",
                color: paperColor(mark.ink),
              }}
              data-mark={mark.id}
              data-note-line={i}
              data-lit={active && current !== null}
              disabled={!active && !erasable}
              tabIndex={i === 0 && active ? 0 : -1}
              aria-label={title + " · " + mark.quote?.slice(0, 72)}
              onClick={(event) => {
                event.stopPropagation();
                if (active) {
                  show(null);
                  open(mark);
                }
              }}
            />
          </Tooltip.Trigger>
          <Tooltip.Portal>
            <Tooltip.Content
              className={s.note}
              side="top"
              sideOffset={9}
              align="start"
              collisionPadding={14}
              avoidCollisions
              style={{ "--note-color": inkColor(mark.ink) } as React.CSSProperties}
              aria-label={title + " · " + mark.text}
            >
              <div className={s.top}>
                <Glyph size={14} strokeWidth={1.8} />
                {title}
                <span>第 {mark.page} 页</span>
              </div>
              <p id={ident + "-" + i}>{mark.text}</p>
              <small>点击原句查看完整批注</small>
              <Tooltip.Arrow width={13} height={6} className={s.tail} />
            </Tooltip.Content>
          </Tooltip.Portal>
        </Tooltip.Root>
      ))}
    </Tooltip.Provider>
  );
}
