import type { Components } from "react-markdown";

export const SOURCE_ACCEPT = ".pdf,application/pdf,.md,text/markdown";

export function isMarkdown(name: string): boolean {
  return /\.md$/i.test(name);
}

export function paragraphNumber(blockId: string): number | undefined {
  const match = /^md_([1-9]\d*)_[a-f0-9]+$/.exec(blockId);
  return match ? Number(match[1]) : undefined;
}

/** 不创建 img 元素，浏览器也就不会预加载或请求源文件中写的 URL。 */
export function imageDescription({ alt }: { alt?: string }) {
  return alt ? `〔图片 · ${alt}〕` : "〔图片〕";
}

/** 原文中的链接只显示文字，原始 HTML 交给 ReactMarkdown 默认的文本转义。 */
export const sourceComponents: Components = {
  img: imageDescription,
  a: ({ children }) => children,
};

/** 搜索渲染后的正文，忽略原始标记和被拦截图片的地址。每段计一次。 */
export function findParagraphs(article: HTMLElement | null, query: string) {
  const needle = query.trim().toLowerCase();
  if (!article || !needle) return [];
  const hits: string[] = [];
  for (const child of article.querySelectorAll<HTMLElement>("[data-source-block]")) {
    if (child.dataset.sourceBlock && child.textContent?.toLowerCase().includes(needle)) {
      hits.push(child.dataset.sourceBlock);
    }
  }
  return hits;
}

/** 单段可能长于整个视口。让首个命中词所在行可见，也支持行内加粗等跨节点匹配。 */
function matchTop(target: HTMLElement, query: string) {
  const start = (target.textContent ?? "").toLowerCase().indexOf(query.trim().toLowerCase());
  if (start < 0) return null;
  const doc = target.ownerDocument;
  if (!doc.defaultView) return null;
  const walker = doc.createTreeWalker(target, doc.defaultView.NodeFilter.SHOW_TEXT);
  let offset = start;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const size = node.textContent?.length ?? 0;
    if (offset < size) {
      const range = doc.createRange();
      range.setStart(node, offset);
      range.setEnd(node, offset + 1);
      const box = range.getBoundingClientRect();
      return box.height ? box.top : null;
    }
    offset -= size;
  }
  return null;
}

// 与正文起始留白对应，避免高屏下前几个标题都挤在参考线上方、无法单独选中。
const GUIDE = 30;

/** 目录跳转、搜索与引用都按同一个段落身份定位。 */
export function revealMarkdownBlock(viewport: HTMLElement | null, blockId: string, query = "") {
  if (!viewport || !paragraphNumber(blockId)) return;
  const target = viewport.querySelector<HTMLElement>(`[data-source-block="${blockId}"]`);
  if (!target) return;
  const box = target.getBoundingClientRect();
  const top =
    query.trim() && box.height > viewport.clientHeight - GUIDE
      ? (matchTop(target, query) ?? box.top)
      : box.top;
  viewport.scrollTop += top - viewport.getBoundingClientRect().top - GUIDE;
}

/** 与跳转共用基线。保留 1px 的滚动取整误差，返回真实标题身份，避免同名误判。 */
export function activeHeading(host: HTMLElement, headings: NodeListOf<HTMLElement>) {
  const line = host.getBoundingClientRect().top + GUIDE + 1;
  let low = 0;
  let high = headings.length;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (headings[mid].getBoundingClientRect().top <= line) low = mid + 1;
    else high = mid;
  }
  return headings[Math.max(0, low - 1)]?.dataset.sourceBlock ?? null;
}
