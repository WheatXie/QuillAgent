/** 项目只接受文本型 SKILL.md。前置区读取名称和简介；其余字段、脚本、目录不自动加载。 */
export const scenes = { research: "研究", notes: "批注", draft: "编辑" };
export type Scene = keyof typeof scenes;
export type Skill = {
  name: string;
  description: string;
  instructions: string;
  enabled: boolean;
  scenes: Scene[];
  always: boolean;
  triggers: string[];
};
export type Library = { version: number; items: Skill[] };

export function blankSkill(): Skill {
  return {
    name: "",
    description: "",
    instructions: "",
    enabled: false,
    scenes: ["research"],
    always: false,
    triggers: [],
  };
}
export const examples: Skill[] = [
  {
    ...blankSkill(),
    name: "compare-papers",
    description: "横向比较多篇论文的实验设计",
    triggers: ["横向对比", "对比论文"],
    instructions:
      "先核对是否同一数据集、样本量、指标和评测设定。用一张紧凑表格对齐论文、做法、结果、证据。无法直接横比时说明原因，缺失值留空。",
  },
  {
    ...blankSkill(),
    name: "read-figure",
    description: "给图表做一组短批注",
    scenes: ["notes"],
    instructions:
      "先找图例和横纵轴，在支撑结论的图注附近加一处标记，写清比较对象、变化方向。数据看不清就留下待核对的问题。",
  },
  {
    ...blankSkill(),
    name: "paper-style",
    description: "把选中段落改得简洁、可核对",
    scenes: ["draft"],
    instructions:
      "保留作者的论点、数值、单位、引用序号和适用范围。先写结论，再写支撑它的证据。去掉重复的过渡语。术语首次出现时给出全称。",
  },
];

function scalar(value: string) {
  if (value.startsWith('"') && value.endsWith('"')) {
    try {
      return String(JSON.parse(value));
    } catch {
      return value.slice(1, -1);
    }
  }
  if (value.startsWith("'") && value.endsWith("'")) return value.slice(1, -1).replaceAll("''", "'");
  return value.replace(/\s+#.*$/, "").trim();
}
export function fromMarkdown(text: string): Skill {
  const result = blankSkill();
  const source = text
    .replace(/^\uFEFF/, "")
    .replaceAll("\r\n", "\n")
    .trim();
  if (!source.startsWith("---\n")) return { ...result, instructions: source };
  const lines = source.split("\n");
  const end = lines.findIndex((line, i) => i > 0 && line.trimEnd() === "---");
  if (end < 1) throw Error("没有找到文件头结尾的 ---");
  for (let i = 1; i < end; i++) {
    const match = /^(name|description):[ \t]*(.*)$/.exec(lines[i]);
    if (!match) continue;
    const key = match[1] as "name" | "description";
    let v = match[2].trim();
    if (/^[|>][+-]?$/.test(v) || v === "") {
      const parts: string[] = [];
      while (i + 1 < end && /^\s/.test(lines[i + 1])) parts.push(lines[++i].trim());
      v = parts.join(" ");
    }
    result[key] = scalar(v);
  }
  result.instructions = lines
    .slice(end + 1)
    .join("\n")
    .trim();
  return result;
}

export function exportSkill(skill: Skill) {
  return [
    "---",
    "name: " + skill.name,
    "description: " + JSON.stringify(skill.description),
    "---",
    "",
    skill.instructions.trim(),
    "",
  ].join("\n");
}

export function cleanSkill(input: Skill, keywords: string): Skill {
  return {
    ...input,
    name: input.name.trim().toLowerCase(),
    description: input.description.trim(),
    instructions: input.instructions.trim(),
    triggers: [
      ...new Set(
        keywords
          .split(/[,，、\n]/)
          .map((x) => x.trim())
          .filter(Boolean),
      ),
    ],
  };
}
export function checkSkill(skill: Skill, siblings: Skill[]) {
  if (!/^[a-z0-9]+(-[a-z0-9]+)*$/.test(skill.name) || skill.name.length > 64)
    return "名称可用小写英文、数字和单个连接符，最多 64 个字符";
  if (siblings.some((x) => x.name === skill.name)) return "项目中已存在同名指引，请换一个名称";
  if (!skill.scenes.length) return "至少选择一个使用场景";
  if (!skill.description || !skill.instructions) return "填好简介和指引正文后即可保存";
  if (skill.instructions.length > 6000 || skill.description.length > 1024)
    return "正文最多 6000 字，简介最多 1024 字。请先精简内容";
  if (skill.triggers.length > 12 || skill.triggers.some((k) => k.length > 60))
    return "最多 12 个触发词，每个不超过 60 字";
  if ([skill.instructions, skill.description, ...skill.triggers].some((s) => s.includes("\0")))
    return "请移除文本中的空字符";
  return "";
}
