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

/** 目录跳转、搜索与引用都按同一个段落身份定位，无需猜测文本或页坐标。 */
export function revealMarkdownBlock(viewport: HTMLElement | null, blockId: string) {
  const target = viewport?.querySelector<HTMLElement>(
    `[data-source-block="${CSS.escape(blockId)}"]`,
  );
  if (!viewport || !target) return;
  const offset = target.getBoundingClientRect().top - viewport.getBoundingClientRect().top;
  viewport.scrollTop += offset - viewport.clientHeight * 0.2;
}
