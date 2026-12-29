import { createContext, type ReactNode } from "react";
/** 宿主提供可选的工具区。独立使用阅读器时，仍显示文件名。 */
export const PDFToolbarSlots = createContext<{
  center?: ReactNode;
  below?: ReactNode;
  annotating?: boolean;
  selectingRegion?: boolean;
}>({});
