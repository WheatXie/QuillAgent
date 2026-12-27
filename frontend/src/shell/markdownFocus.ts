/** Markdown 查找只读取已渲染的文字。保留 UTF-16 坐标，与 DOM Range 一致。 */
interface Section {
  blockId: string;
  container: HTMLElement;
  text: string;
  nodes: { node: Node; start: number }[];
}

type IndexedSection = Section & { folded: string; source?: Int32Array };

/** 合并软换行和连续空白。只有长度改变的段落才需要从查找文本反查原文偏移。 */
function indexSection(section: Section): IndexedSection {
  const lower = section.text.toLowerCase();
  const folded = lower.replace(/\s+/gu, " ");
  if (section.text.length === lower.length && lower.length === folded.length) {
    return { ...section, folded };
  }
  const source = new Int32Array(folded.length + 1);
  let offset = 0;
  for (const part of section.text.matchAll(/\s+|\S/gu)) {
    source[offset++] = part.index;
    // 不允许从代理对或大小写转换后扩展的单个字符中间开始匹配。
    if (part[0].toLowerCase().length > 1 && part[0].trim()) source[offset++] = -1;
  }
  source[offset] = section.text.length;
  return { ...section, folded, source };
}

interface Group {
  section: Section;
  first: number;
  offsets: number[];
}

export interface Matches {
  count: number;
  groups: Group[];
}

export interface Occurrence {
  section: Section;
  start: number;
  end: number;
}

/** 同一行内的强调、代码和普通文字连续检索。单元格和列表项之间不能拼出不存在的短语。 */
function sectionsOf(block: HTMLElement): IndexedSection[] {
  const blockId = block.dataset.sourceBlock;
  if (!blockId) return [];
  const doc = block.ownerDocument;
  if (!doc.defaultView) return [];
  const walker = doc.createTreeWalker(block, doc.defaultView.NodeFilter.SHOW_TEXT);
  const sections: Section[] = [];
  let current: Section | undefined;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const value = node.textContent;
    if (!value) continue;
    const container = node.parentElement?.closest<HTMLElement>("td, th, li") ?? block;
    if (current?.container !== container) {
      current = { blockId, container, text: "", nodes: [] };
      sections.push(current);
    }
    current.nodes.push({ node, start: current.text.length });
    current.text += value;
  }
  return sections.map(indexSection);
}

/** 查找框打开期间复用文本与节点的对应关系，翻到下一处不用重新遍历整篇文献。 */
export function indexMarkdown(article: HTMLElement | null) {
  if (!article) return [];
  return Array.from(article.querySelectorAll<HTMLElement>("[data-source-block]")).flatMap(
    sectionsOf,
  );
}

function literalPhrase(query: string) {
  return query.trim().toLowerCase().replace(/\s+/gu, " ");
}

/** 按出现次数计数。长文只存每处起止偏移，避免为每个字符创建长期存活的 Range。 */
export function findOccurrences(sections: IndexedSection[], query: string): Matches {
  const result: Matches = { count: 0, groups: [] };
  const phrase = literalPhrase(query);
  if (!phrase) return result;
  for (const section of sections) {
    const { folded, source } = section;
    const offsets: number[] = [];
    let start = folded.indexOf(phrase);
    while (start !== -1) {
      const end = start + phrase.length;
      const from = source?.[start] ?? start;
      const to = source?.[end] ?? end;
      if (from >= 0 && to >= 0) offsets.push(from, to);
      start = folded.indexOf(phrase, end);
    }
    if (offsets.length) {
      result.groups.push({ section, offsets, first: result.count });
      result.count += offsets.length / 2;
    }
  }
  return result;
}

/** 按组或文本节点的起点二分查找，命中恰好跨边界时，结尾仍属于最后一个被选字符。 */
function containing<T>(items: T[], offset: number, start: (item: T) => number) {
  let low = 0;
  let high = items.length;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (start(items[mid]) <= offset) low = mid + 1;
    else high = mid;
  }
  return items[low - 1];
}

export function occurrenceAt(matches: Matches, index: number): Occurrence | undefined {
  if (index < 0 || index >= matches.count) return;
  const { section, offsets, first } = containing(matches.groups, index, (group) => group.first);
  const i = (index - first) * 2;
  return { section, start: offsets[i], end: offsets[i + 1] };
}

export function occurrenceRange({ section, start, end }: Occurrence) {
  const a = containing(section.nodes, start, (part) => part.start);
  const b = containing(section.nodes, end - 1, (part) => part.start);
  const range = section.container.ownerDocument.createRange();
  range.setStart(a.node, start - a.start);
  range.setEnd(b.node, end - b.start);
  return range;
}

/** 摘录有时来自 Markdown 源串。只在全文本唯一匹配时精确定位，避免猜测重复句。 */
export function quotedOccurrence(block: HTMLElement, snippet: string) {
  if (!snippet.trim()) return;
  const sections = sectionsOf(block);
  let phrase = literalPhrase(snippet);
  let matching = sections.filter(({ folded }) => folded.includes(phrase));
  if (!matching.length) {
    const plain = snippet
      .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
      .replace(/(\*\*|__|~~|`+)(.+?)\1/g, "$2")
      .replace(/(^|[^\w])([*_])([^*_\n]+?)\2(?=$|[^\w])/g, "$1$3");
    if (plain === snippet) return;
    phrase = literalPhrase(plain);
    matching = sections.filter(({ folded }) => folded.includes(phrase));
  }
  if (matching.length !== 1) return;
  // 首尾不同也包括如 “aaa” 中的 “aa” 这样相互重叠的摘录。
  const { folded } = matching[0];
  if (folded.indexOf(phrase) !== folded.lastIndexOf(phrase)) return;
  return occurrenceAt(findOccurrences(matching, phrase), 0);
}

function revealInline(range: Range) {
  const parent = range.startContainer.parentElement?.closest<HTMLElement>("pre, table");
  if (!parent || parent.scrollWidth <= parent.clientWidth) return;
  const text = range.getBoundingClientRect();
  const bounds = parent.getBoundingClientRect();
  const spare = (parent.clientWidth - text.width) / 2;
  const gap = spare < 0 ? 12 : Math.min(12, spare);
  if (text.left >= bounds.left + gap && text.right <= bounds.right - gap) return;
  const inset = Math.max(gap, spare);
  parent.scrollLeft += text.left - bounds.left - inset;
}

/** 已在视口内的短语保持原位。跨行时按整句的高度留白，长于一屏才优先展示开头。 */
export function revealRange(viewport: HTMLElement, range: Range) {
  revealInline(range);
  const box = range.getBoundingClientRect();
  if (!box.height) return;
  const top = box.top - viewport.getBoundingClientRect().top;
  const height = viewport.clientHeight;
  const spare = (height - box.height) / 2;
  const gap = Math.min(30, height * 0.1, spare < 0 ? Infinity : spare);
  if (top >= gap && top + box.height <= height - gap) return;
  const inset = spare < 0 ? gap : Math.min(height / 3, spare);
  viewport.scrollTop += top - inset;
}

type Layer = "quill-md-nearby" | "quill-md-quote" | "quill-md-current";

/** 只清理本次登记的范围。保留浏览器选择区、原文 DOM 和其他阅读器的标记。 */
function paint(layer: Layer, priority: number, ranges: Range[]) {
  if (!ranges.length) return;
  const win = ranges[0].startContainer.ownerDocument?.defaultView;
  if (!win?.CSS?.highlights || !win.Highlight) return;
  const registry = win.CSS.highlights;
  const ink = new win.Highlight(...ranges);
  ink.priority = priority;
  registry.set(layer, ink);
  return () => {
    if (registry.get(layer) === ink) registry.delete(layer);
  };
}

export function focusQuote(block: HTMLElement, viewport: HTMLElement, snippet: string) {
  const hit = quotedOccurrence(block, snippet);
  if (!hit) return;
  const range = occurrenceRange(hit);
  revealRange(viewport, range);
  return paint("quill-md-quote", 2, [range]);
}

// 常见单字在超长资料里可能命中数十万次。限制同时着色的数量，不裁减查找结果。
const NEIGHBORS = 64;

export function focusOccurrence(viewport: HTMLElement, matches: Matches, index: number) {
  const hit = occurrenceAt(matches, index);
  if (!hit) return;
  const active = occurrenceRange(hit);
  const nearby = [];
  for (
    let i = Math.max(0, index - NEIGHBORS);
    i <= Math.min(matches.count - 1, index + NEIGHBORS);
    i++
  ) {
    if (i === index) continue;
    const other = occurrenceAt(matches, i);
    if (other) nearby.push(occurrenceRange(other));
  }
  revealRange(viewport, active);
  const clearNearby = paint("quill-md-nearby", 1, nearby);
  const clearActive = paint("quill-md-current", 3, [active]);
  return () => {
    clearActive?.();
    clearNearby?.();
  };
}
