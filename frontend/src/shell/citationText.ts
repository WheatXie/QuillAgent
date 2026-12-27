/** 只在 Markdown 已解析的行内文字上附加标记。实际链接由当前回复已校验的 refs 决定。 */
interface ElementNode {
  type: string;
  value?: string;
  tagName?: string;
  properties?: Record<string, unknown>;
  children?: ElementNode[];
}

const containers = new Set([
  "p",
  "li",
  "th",
  "td",
  "strong",
  "em",
  "del",
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
]);
const ignored = new Set(["pre", "code", "a", "kbd", "math", "svg", "script", "style"]);
const marker = /\[E[1-9]\d{0,5}\](?:[ \t]*\[E[1-9]\d{0,5}\])*/gi;
const text = (value: string): ElementNode => ({ type: "text", value });

function join(nodes: ElementNode[]): ElementNode[] {
  const output: ElementNode[] = [];
  let pending: ElementNode[] = [];
  function add(part: string) {
    // 紧挨编号的句号属于被引句。前一句的句号和行分隔符是边界。
    const clean = part.trimEnd();
    const body = clean.replace(/[。！？!?；;.]$/u, "");
    let cut = -1;
    for (const item of body.matchAll(/[。！？!?；;\n]|\.(?=\s)/gu)) cut = item.index;
    if (cut >= 0) {
      output.push(...pending, text(part.slice(0, cut + 1)));
      pending = [];
    }
    const rest = part.slice(cut + 1);
    if (rest) pending.push(text(rest));
  }
  for (const child of nodes) {
    if (child.type !== "text") {
      if (
        ["strong", "em", "del"].includes(child.tagName ?? "") &&
        !child.children?.some((n) => n.properties?.dataEvidence)
      ) {
        pending.push(child);
      } else {
        output.push(...pending, child);
        pending = [];
      }
      continue;
    }
    const value = child.value ?? "";
    let start = 0;
    for (const match of value.matchAll(marker)) {
      add(value.slice(start, match.index));
      output.push({
        type: "element",
        tagName: "span",
        properties: { dataEvidence: match[0] },
        children: pending,
      });
      pending = [];
      start = match.index + match[0].length;
    }
    add(value.slice(start));
  }
  return output.concat(pending);
}

function decorate(node: ElementNode): void {
  if (!node.children || ignored.has(node.tagName ?? "")) return;
  node.children.forEach(decorate);
  if (
    containers.has(node.tagName ?? "") &&
    node.children.some((n) => n.value && /\[E\d+\]/i.test(n.value))
  ) {
    node.children = join(node.children);
  }
}

export function citationText() {
  return (root: unknown) => decorate(root as ElementNode);
}
