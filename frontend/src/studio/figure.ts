import { z } from "zod/v4";

const text = (max: number) =>
  z
    .string()
    .trim()
    .min(1)
    .max(max)
    .refine((s) => !/[\p{Cc}\u2028\u2029]/u.test(s));
export const figureProps = z.object({
  kind: z.enum(["flow", "compare", "bars"]),
  title: text(40),
  rows: z
    .array(z.tuple([text(30), text(96)]))
    .min(2)
    .max(6),
});
export type FigureData = z.infer<typeof figureProps>;

// 仅解析一条 Figure 调用的 JSON 字面量，不把模型的代码直接交给解释器。
export function figureData(source: string): FigureData | null {
  if (source.length > 2200) return null;
  const parts = /^\s*root\s*=\s*Figure\s*\(([\s\S]*)\)\s*$/.exec(source);
  if (!parts) return null;
  try {
    const args: unknown = JSON.parse("[" + parts[1] + "]");
    if (!Array.isArray(args) || args.length !== 3) return null;
    const [kindArg, titleArg, rowsArg] = args as unknown[];
    const checked = figureProps.safeParse({ kind: kindArg, title: titleArg, rows: rowsArg });
    if (!checked.success) return null;
    const { kind, rows } = checked.data;
    if (kind === "bars") {
      const percent = rows[0][1].endsWith("%");
      if (
        !rows.every(
          ([, v]) =>
            /^\d{1,12}(?:\.\d{1,6})?%?$/.test(v) &&
            v.endsWith("%") === percent &&
            (!percent || parseFloat(v) <= 100),
        )
      )
        return null;
    }
    return checked.data;
  } catch {
    return null;
  }
}

export function figureSource({ kind, title, rows }: FigureData): string {
  return "root = Figure(" + [kind, title, rows].map((v) => JSON.stringify(v)).join(", ") + ")";
}
