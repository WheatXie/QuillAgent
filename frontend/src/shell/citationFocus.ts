export interface CitationHit {
  start: number;
  end: number;
  source: number;
}

const EN_UNIT =
  "(?:°[CF]|[%％‰℃°]|min|hrs?|[KMGT]iB|dB|px|pt|fps|rpm|lb|oz|ml|ppm|ppb|psi|bar|[PTGMKkcmμµunp]?(?:Hz|Pa|Wh|bps|mol|[sgmLWVAJNKBh]))";
const ZH_UNIT =
  "(?:万亿元|[万亿](?:美元|[元人次个吨米台件])|千瓦时|平方米|立方米|百分点|小时|分钟|个月|公里|公斤|赫兹|字节|像素|[纳毫微千厘兆][秒米克升瓦]|[亿万元秒天周季年岁米克斤吨升度瓦伏安倍折成个项条次名人例份篇组批轮步级层类种家台套件笔单])";
const DENOM = "(?:/(?:min|ml|[kcmμµ]?[smgLhB]|小时|[天日月年次人个吨米批]))?";
const NUM_RE = new RegExp(
  `([+\\-−]?[$¥€£]?(?:\\d{1,3}(?:,\\d{3})+|\\d+)(?:\\.\\d+)?)(?:[ \\t]?(${EN_UNIT}${DENOM}(?![A-Za-z0-9_])|${ZH_UNIT}${DENOM}))?`,
  "g",
);
const BAD_PREV = /[A-Za-z0-9_.%％‰/／^·⋅⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]/;
const BAD_NEXT = /[A-Za-z0-9_%％‰/／^·⋅⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]/;
const UNIT_DIV = /^\s*[/／]\s*[A-Za-z\u4e00-\u9fff]/;
const RANGE_AFTER =
  /^(?:[-−–—~～]|\s+(?:[-−–—~～]|至|到|to)\s+|\s*(?:[–—~～]|至|到)\s*)[+\-−]?[$¥€£]?\d/i;
const RANGE_GAP = /^(?:\s*(?:[–—~～]|至|到)\s*|\s+(?:[-−]|to)\s+)$/i;
const PRE_REF = /(?:第|图|表|式|节|章|附录|No\.?|Fig\.?|Table|Sec\.?|Page|pp?\.?|#|v)\s*$/i;
const POST_REF = /^\s*[页段章节行图表格款]/;
const NEG_RE =
  /(?:并非是?|绝非|并不是?|不是|而非|而不是|(?:并)?不等于|不同于|并未|未达到?|没有|不再|\b(?:not|never|(?:isn|aren|wasn|weren|don|doesn|didn|can|won)['’]t|cannot)\b)\s*(?:约|大约|为|是|达|达到|只有?|仅有?|超过)?\s*$/i;

function scanNumbers(s: string) {
  const out: { start: number; end: number; key: string; valid: boolean }[] = [];
  let prevEnd = -1;
  NUM_RE.lastIndex = 0;
  for (let m: RegExpExecArray | null; (m = NUM_RE.exec(s));) {
    const [raw, num, unit = ""] = m;
    const start = m.index;
    const end = start + raw.length;
    const gap = prevEnd >= 0 ? s.slice(prevEnd, start) : "";
    const isRangeRight = prevEnd >= 0 && ((gap === "" && /^[-−]/.test(raw)) || RANGE_GAP.test(gap));
    if (isRangeRight && out.length > 0 && out[out.length - 1].end === prevEnd) {
      out[out.length - 1].valid = false;
    }
    prevEnd = end;
    const prev = start > 0 ? s[start - 1] : "";
    const next = end < s.length ? s[end] : "";
    const tail = s.slice(end, end + 32);
    if (
      BAD_PREV.test(prev) ||
      BAD_NEXT.test(next) ||
      /[\u0370-\u03ff\u00b5\u2126\u212b\u00c5\u3300-\u33ff°℃℉]/.test(next) ||
      (!unit &&
        /^[ \t]*[A-Za-z\u0370-\u03ff\u00b5\u2126\u212b\u00c5\u3300-\u33ff°℃℉%％‰]/.test(tail)) ||
      ((next === "." || next === "×") && /\d/.test(s[end + 1] ?? "")) ||
      (prev === "×" && /\d/.test(s[start - 2] ?? "")) ||
      UNIT_DIV.test(tail)
    ) {
      continue;
    }
    const key = (num + unit)
      .replace(/％/g, "%")
      .replace(/−/g, "-")
      .replace(/µ/g, "μ")
      .replace(/,/g, "");
    const isYear = /^(?:19|20)\d{2}$/.test(num) && (!unit || unit === "年");
    const isSmallBare =
      !unit &&
      /^\d{1,2}$/.test(num) &&
      !/(?:\b[nN]|样本量|计数)\s*(?:为|[=:：])\s*$/.test(s.slice(Math.max(0, start - 14), start));
    const isRef =
      PRE_REF.test(s.slice(Math.max(0, start - 10), start)) ||
      (!unit && POST_REF.test(tail.slice(0, 4)));
    const isNeg = NEG_RE.test(s.slice(Math.max(0, start - 16), start));
    const valid =
      !isRangeRight && !RANGE_AFTER.test(tail) && !isYear && !isSmallBare && !isRef && !isNeg;
    out.push({ start, end, key, valid });
  }
  return out;
}

// 句号常出现在闭引号之内。按分句取边界，保留原串索引，避免将半句话拼成引文。
function extractClauses(s: string) {
  const out: { start: number; end: number; body: string }[] = [];
  for (const part of s.matchAll(/[^。！？；，：.!?;:\n\r]+/g)) {
    let start = part.index;
    let end = start + part[0].length;
    while (start < end && /[\s"'“‘「『《（(【]/.test(s[start])) start++;
    while (end > start && /[\s"'”’」』》）)】]/.test(s[end - 1])) end--;
    if (end > start) out.push({ start, end, body: s.slice(start, end) });
  }
  return out;
}

function uniqueSource(sets: readonly Set<string>[], key: string): number {
  let src = -1;
  for (let i = 0; i < sets.length; i++) {
    if (!sets[i].has(key)) continue;
    if (src !== -1) return -1;
    src = i;
  }
  return src;
}

function lastSentenceStart(text: string): number {
  let end = text.length;
  while (end > 0 && /[\s"'”’」』》）)\]】。！？!?；;.]/.test(text[end - 1])) end--;
  let offset = 0;
  for (const m of text.slice(0, end).matchAll(/[。！？!?；;\n]|\.(?=\s)/gu)) {
    offset = m.index + 1;
  }
  return offset;
}

export function citationFocus(text: string, snippets: readonly string[]): CitationHit[] {
  if (!text || !snippets.length) return [];
  const offset = lastSentenceStart(text);
  if (/\d/.test(text.slice(offset))) {
    const tokens = scanNumbers(text).filter((t) => t.valid && t.start >= offset);
    if (!tokens.length) return [];
    const sets = snippets.map(
      (s) =>
        new Set(
          scanNumbers(s)
            .filter((t) => t.valid)
            .map((t) => t.key),
        ),
    );
    const hits: CitationHit[] = [];
    for (const t of tokens) {
      const src = uniqueSource(sets, t.key);
      if (src >= 0) hits.push({ start: t.start, end: t.end, source: src });
    }
    return hits;
  }
  const last = extractClauses(text).at(-1);
  if (!last || last.body.length < 6 || last.body.length > 42) return [];
  const sets = snippets.map((s) => new Set(extractClauses(s).map((c) => c.body)));
  const src = uniqueSource(sets, last.body);
  return src >= 0 ? [{ start: last.start, end: last.end, source: src }] : [];
}
