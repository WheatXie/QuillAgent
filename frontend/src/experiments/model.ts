import type { BlockOut, BlocksPayload } from "@/api";
import type { OutlineEntry } from "@/shell/outline";

export const stateNames = {
  review: "待审阅",
  missing: "缺少材料",
  running: "运行中",
  passed: "符合判据",
  mismatch: "超出误差",
  invalid: "输出无效",
  failed: "运行失败",
  timeout: "已超时",
  cancelled: "已停止",
  interrupted: "已中断",
};

export interface Summary {
  id: string;
  state: keyof typeof stateNames;
  claim: string;
  revision: number;
  stale: boolean;
  created_at: string;
  updated_at: string;
}

export interface Overview {
  ready: boolean;
  image: string;
  limit: number;
  items: Summary[];
}

export interface Citation {
  revision: number;
  block_id: string;
  quote: string;
}

export interface Plan {
  scope: "recalculate" | "sample";
  claim: string;
  metric: string;
  unit: string;
  expected: number | null;
  tolerance: number;
  seed: number;
  params_json: string;
  input_json: string;
  code: string;
  missing: string;
}

export interface Experiment extends Summary {
  fingerprint: string;
  approved_at: string | null;
  snapshot: {
    source: Citation & {
      file_id: string;
      file_name: string;
      file_hash: string;
      location: string;
      section: string;
      engine: string;
    };
    plan: Plan;
    model: string | null;
    base_id: string | null;
    image: string;
    timeout_seconds: number;
    limit_note: string;
  };
  result: null | {
    reason: string;
    measured: number | null;
    difference: number | null;
    duration_ms: number | null;
    exit_code: number | null;
    image_id: string | null;
    backend: string | null;
    stdout: string;
    stderr: string;
    truncated: boolean;
    error: string | null;
  };
}

export const blank: Plan = {
  scope: "recalculate",
  claim: "",
  metric: "value",
  unit: "",
  expected: null,
  tolerance: 0.01,
  seed: 42,
  params_json: "{}",
  input_json: "",
  code: "",
  missing: "",
};

export const example: Plan = {
  ...blank,
  claim: "复算 ScholarAgent 公开示例中注意力头数从 1 增至 8 时，CPU 中位前向延迟是否增加 23.29%。",
  metric: "increase_pct",
  unit: "%",
  expected: 23.29,
  seed: 20260717,
  params_json: '{"scale": 100}',
  input_json: '{"heads_1_ms": 0.261365, "heads_8_ms": 0.322235}',
  code: [
    "import json",
    'start = DATA["input"]["heads_1_ms"]',
    'end = DATA["input"]["heads_8_ms"]',
    'gain = (end / start - 1) * DATA["params"]["scale"]',
    'print(json.dumps({"increase_pct": gain}))',
  ].join("\n"),
};

export interface Passage {
  block: BlockOut;
  text: string;
  location: string;
}

export function passages(doc: BlocksPayload): Passage[] {
  return doc.blocks.flatMap((block) => {
    const text = block.text || block.markup || block.lines.map((line) => line.text).join("\n");
    const location =
      doc.engine === "markdown"
        ? "第 " + (block.reading_order + 1) + " 段"
        : "第 " + block.page + " 页";
    return text.trim() ? [{ block, text, location }] : [];
  });
}

export function passageJump({ block, text }: Passage): OutlineEntry {
  return {
    key: block.id,
    title: text.slice(0, 100),
    page: block.page,
    paragraph: block.content_source === "markdown" ? block.reading_order + 1 : undefined,
    level: 1,
    blockId: block.id,
    bbox: block.bbox,
    topPt: block.bbox[1],
    children: [],
  };
}

export function matchesExample(text: string): boolean {
  return text.includes("0.261365") && text.includes("0.322235");
}

/** 对长表格和代码块，以检索词为中心选取连续原文；不能在代理对中间截断。 */
export function excerpt(text: string, query = "") {
  if (text.length <= 4000) return text;
  const hit = text.toLowerCase().indexOf(query.trim().toLowerCase());
  const start = Math.min(Math.max(0, hit - 1000), text.length - 4000);
  return text.slice(start, start + 4000).replace(/^[\uDC00-\uDFFF]|[\uD800-\uDBFF]$/g, "");
}

function cell(value: string) {
  if (/^-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?$/.test(value) && Number.isFinite(Number(value))) {
    const number = Number(value);
    if (!Number.isInteger(number) || Number.isSafeInteger(number)) return number;
  }
  return value;
}

/** 只接收简单矩形表，遇到带引号的 CSV 要求改贴制表符表，防止拆错列。 */
export function parseTable(raw: string): string {
  const rows = raw.replace(/^[\r\n]+|[\r\n]+$/g, "").split(/\r?\n/);
  const separator = rows[0].includes("\t") ? "\t" : rows[0].includes("|") ? "|" : ",";
  if (separator === "," && raw.includes('"'))
    throw new Error("带引号的 CSV 请从表格软件复制为制表符分列。");
  const [header, ...body] = rows.map((row) =>
    (separator === "|" ? row.trim().replace(/^\||\|$/g, "") : row)
      .split(separator)
      .map((value) => value.trim()),
  );
  if (separator === "|" && body[0]?.every((value) => /^:?-{2,}:?$/.test(value))) body.shift();
  if (!body.length || header.some((name) => !name) || new Set(header).size !== header.length) {
    throw new Error("首行请填不重复的列名，并至少粘贴一行数据。");
  }
  const values = body.map((row, i) => {
    if (row.length !== header.length)
      throw new Error("第 " + (i + 1) + " 行数据和表头的列数不同。");
    return Object.fromEntries(header.map((key, index) => [key, cell(row[index])]));
  });
  return JSON.stringify(values);
}
