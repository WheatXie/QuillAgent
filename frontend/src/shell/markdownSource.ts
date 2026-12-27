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

// 与正文起始留白对应，避免高屏下前几个标题都挤在参考线上方、无法单独选中。
const GUIDE = 30;

/** 目录和引用按段落定位。文内查找使用命中词的实际范围。 */
export function revealMarkdownBlock(viewport: HTMLElement | null, blockId: string) {
  if (!viewport || !paragraphNumber(blockId)) return;
  const target = viewport.querySelector<HTMLElement>(`[data-source-block="${blockId}"]`);
  if (!target) return;
  const box = target.getBoundingClientRect();
  viewport.scrollTop += box.top - viewport.getBoundingClientRect().top - GUIDE;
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
