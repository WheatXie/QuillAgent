import type { Paragraph } from "./protocol";

/** 首版来自导入，不随文稿修改。拆段后的新 id 仅关联来源，不能把一段原文塞回两段。 */
export function compared(
  initial: Map<string, Paragraph>,
  current: Paragraph,
  peers: readonly Paragraph[] = [],
) {
  if (!current.origin) return { label: "新增", original: null };
  const old = initial.get(current.id);
  if (
    !old ||
    peers.some(
      (b) =>
        b.id !== current.id &&
        b.origin?.block_id === current.origin?.block_id &&
        b.origin?.page === current.origin?.page,
    ) ||
    old.origin?.block_id !== current.origin.block_id ||
    old.origin.page !== current.origin.page
  )
    return { label: "衍生", original: null };
  return { label: current.text === old.text ? "原稿" : "已改写", original: old };
}

/** 标出第一次和最后一次变化之间的文字。按字符走，不把增补平面的汉字切半。 */
export function changes(before: string, after: string) {
  const a = Array.from(before),
    b = Array.from(after);
  const end = Math.min(a.length, b.length);
  let head = 0,
    tail = 0;
  while (head < end && a[head] === b[head]) head++;
  while (tail < end - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
  return {
    prefix: a.slice(0, head).join(""),
    before: a.slice(head, a.length - tail).join(""),
    after: b.slice(head, b.length - tail).join(""),
    suffix: a.slice(a.length - tail).join(""),
  };
}
