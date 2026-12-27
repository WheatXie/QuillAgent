import type { Experiment } from "./model";

/** 仅供展示。实验是否通过只读服务端状态，不能用这些舍入值重算。 */
export function displayNumber(value: number | null, signed = false): string {
  if (value === null || !Number.isFinite(value)) return "—";
  if (value === 0) return "0";
  const n = Math.abs(value);
  const sign = value < 0 ? "−" : signed ? "+" : "";
  if (n < 1e-4 || n >= 1e7) {
    const [digits, exponent] = n.toExponential(4).split("e");
    return sign + Number(digits) + "e" + exponent;
  }
  const decimals = Math.max(0, Math.min(7, 6 - Math.floor(Math.log10(n))));
  return sign + Number(n.toFixed(decimals));
}

export function differenceUnit(unit: string) {
  return unit.trim() === "%" || unit.trim() === "％" ? "个百分点" : unit.trim();
}

export function figure(value: number | null, unit: string, signed = false) {
  if (value === null || !Number.isFinite(value))
    return { number: "—", raw: "—", rounded: false, unit: "" };
  const number = displayNumber(value, signed);
  return {
    number,
    raw: String(value),
    rounded: Number(number.replace("−", "-")) !== value,
    unit: unit.trim(),
  };
}

/** 历史结论照录。缺少运行凭证时提示无法复核，不根据日志或显示值重判。 */
export function comparisonIssue({ state, result, approved_at, snapshot }: Experiment) {
  if (state !== "passed" && state !== "mismatch") return "";
  if (!approved_at) return "缺少批准时间";
  if (!result) return "缺少运行结果";
  if (result.truncated) return "输出已截断";
  if (result.error || result.exit_code !== 0) return "缺少正常退出的记录";
  if (result.backend !== "docker") return "缺少离线容器运行凭证";
  if (![snapshot.plan.expected, result.measured, result.difference].every(Number.isFinite))
    return "对照值、实测值或差值不完整";
  return "";
}
