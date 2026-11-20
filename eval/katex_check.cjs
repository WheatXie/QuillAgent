// 用 KaTeX 检查 LaTeX 能不能编译。
//
// 编译不了不等于公式错，很多论文的公式带了 KaTeX 不支持的宏，所以结果里
// 分开记 errored 与 unsupported，后者的错因能看出是解析器写坏了还是 KaTeX 不认。
//
// 用法：node eval/katex_check.cjs <公式列表.json>
// 输入：{"formulas": ["...", "..."]}
// 输出：{"results": [{"ok": true}, {"ok": false, "error": "..."}]}

const fs = require("fs");
const path = require("path");

const katex = require(path.join(__dirname, ".tools", "node_modules", "katex"));

// KaTeX 不支持的常见宏，命中就把这条算作 unsupported 而不是解析器写错
const UNSUPPORTED = /\\(tag|label|nonumber|notag|begin\s*\{\s*(align|equation|gather|multline|cases)\s*\*?\s*\})/;

function check(src) {
  const body = String(src || "").trim();
  if (!body) {
    return { ok: false, error: "空公式", kind: "empty" };
  }
  try {
    katex.renderToString(body, { throwOnError: true, displayMode: true, strict: false });
    return { ok: true };
  } catch (err) {
    const message = String((err && err.message) || err);
    return {
      ok: false,
      error: message.slice(0, 200),
      kind: UNSUPPORTED.test(body) ? "unsupported" : "errored",
    };
  }
}

const input = process.argv[2];
if (!input) {
  console.error("用法：node katex_check.cjs <公式列表.json>");
  process.exit(2);
}

const payload = JSON.parse(fs.readFileSync(input, "utf8"));
const formulas = Array.isArray(payload) ? payload : payload.formulas || [];
process.stdout.write(JSON.stringify({ results: formulas.map(check) }, null, 1));
