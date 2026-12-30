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
const markerId = /\[(E[1-9]\d{0,5})\]/gi;
const inlineWrappers = new Set(["strong", "em", "del"]);

function isSafeInline(node: ElementNode): boolean {
  if (node.type === "text") return true;
  return (
    inlineWrappers.has(node.tagName ?? "") &&
    !node.properties?.dataEvidence &&
    (node.children?.every(isSafeInline) ?? true)
  );
}

function hasText(nodes?: ElementNode[]): boolean {
  if (!nodes) return false;
  return nodes.some((node) =>
    node.type === "text" ? /\S/.test(node.value ?? "") : hasText(node.children),
  );
}

function isBlank(nodes?: ElementNode[]): boolean {
  if (!nodes || nodes.length === 0) return true;
  return nodes.every((node) =>
    node.type === "text"
      ? !/\S/.test(node.value ?? "")
      : inlineWrappers.has(node.tagName ?? "") && isBlank(node.children),
  );
}

function join(
  nodes: ElementNode[],
  known: Set<string> | null,
): { nodes: ElementNode[]; stripped: boolean } {
  const output: ElementNode[] = [];
  let pending: ElementNode[] = [];
  let stripped = false;
  function add(part: string) {
    // 紧挨编号的句号属于被引句。前一句的句号和行分隔符是边界。
    const clean = known ? part.replace(/[ \t]+$/u, "") : part.trimEnd();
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
      if (isSafeInline(child)) {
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
      start = match.index + match[0].length;
      if (known && !hasText(pending)) {
        const kept = match[0]
          .replace(markerId, (token, id: string) => (known.has(id.toUpperCase()) ? "" : token))
          .trim();
        if (kept) output.push(...pending, text(kept));
        if (kept.length < match[0].trim().length) stripped = true;
      } else {
        // 按中文句读把页码放在句末标点之后，避免窄栏里只剩一个句号。
        if (
          known &&
          /[。！？，；、]/u.test(value[start] ?? "") &&
          [...match[0].matchAll(markerId)].every((m) => known.has(m[1].toUpperCase()))
        ) {
          const last = pending.at(-1);
          if (last?.type === "text") last.value = last.value?.trimEnd();
          pending.push(text(value[start++]));
        }
        output.push({
          type: "element",
          tagName: "span",
          properties: { dataEvidence: match[0] },
          children: pending,
        });
      }
      pending = [];
    }
    add(value.slice(start));
  }
  return { nodes: output.concat(pending), stripped };
}

function decorate(node: ElementNode, known: Set<string> | null): boolean {
  if (!node.children || ignored.has(node.tagName ?? "")) return false;
  let stripped = false;
  const next: ElementNode[] = [];
  for (const child of node.children) {
    const childStripped = decorate(child, known);
    if (childStripped) stripped = true;
    if (
      known &&
      childStripped &&
      (child.tagName === "p" ||
        child.tagName === "blockquote" ||
        inlineWrappers.has(child.tagName ?? "")) &&
      isBlank(child.children)
    ) {
      continue;
    }
    next.push(child);
  }
  node.children = next;
  if (
    containers.has(node.tagName ?? "") &&
    node.children.some((n) => n.value && /\[E\d+\]/i.test(n.value))
  ) {
    const result = join(node.children, known);
    node.children = result.nodes;
    if (result.stripped) stripped = true;
  }
  return stripped;
}

function collectCited(node: ElementNode, known: Set<string>, cited: Set<string>): void {
  if (ignored.has(node.tagName ?? "")) return;
  const raw = node.properties?.dataEvidence;
  if (typeof raw === "string" && hasText(node.children)) {
    for (const match of raw.matchAll(markerId)) {
      const id = match[1].toUpperCase();
      if (known.has(id)) cited.add(id);
    }
  }
  node.children?.forEach((child) => collectCited(child, known, cited));
}

export function citationText(options?: { sourceIds?: readonly string[] }) {
  const known =
    options?.sourceIds !== undefined
      ? new Set(options.sourceIds.map((id) => id.trim().toUpperCase()).filter(Boolean))
      : null;
  return (root: unknown) => {
    const tree = root as ElementNode;
    decorate(tree, known);
    if (!known) return;
    const cited = new Set<string>();
    collectCited(tree, known, cited);
    tree.children ??= [];
    tree.children.push({
      type: "element",
      tagName: "section",
      properties: { dataCited: [...cited].join(" ") },
      children: [],
    });
  };
}
