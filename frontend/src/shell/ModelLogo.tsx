/** 设置里的小 Logo：和文字同色，正方形区域内居中 */
import { createElement } from "react";
import { markFor } from "./modelMarks";

export function ModelLogo({ id, size = 18 }: { id: string; size?: number }) {
  return (
    <span className="modelLogo" style={{ width: size, height: size }}>
      {createElement(markFor(id))}
    </span>
  );
}
