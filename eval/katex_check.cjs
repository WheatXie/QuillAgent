// 默认从 stdin 读 JSON 数组或 {formulas: [...]}，仍可只读旧的 JSON 输入文件。
// 输出仅含本批次序号和状态。只把 KaTeX 的解析错误算作公式判定。
const fs = require("node:fs");
const UNSUPPORTED = /\\(tag|label|nonumber|notag|begin\s*\{\s*(align|equation|gather|multline|cases)\s*\*?\s*\})/;

function check(katex, source) {
  const body = source.trim();
  if (!body) return "empty";
  try {
    katex.renderToString(body, { throwOnError: true, displayMode: true, strict: false });
    return "ok";
  } catch (err) {
    if (!(err instanceof katex.ParseError)) throw err;
    return UNSUPPORTED.test(body) ? "unsupported" : "errored";
  }
}

function fail(code, status) {
  process.stderr.write(code + "\n");
  process.exitCode = status;
}

function main() {
  if (process.argv.length > 3) return fail("invalid_input", 2);
  let formulas;
  try {
    const input = process.argv[2];
    const payload = JSON.parse(fs.readFileSync(!input || input === "-" ? 0 : input, "utf8"));
    formulas = Array.isArray(payload) ? payload : payload?.formulas;
    if (!Array.isArray(formulas) || !formulas.every(s => typeof s === "string")) {
      return fail("invalid_input", 2);
    }
  } catch {
    return fail("invalid_input", 2);
  }
  // KaTeX 的 \message、\errmessage 和 \show 会直接回显 token。
  // 此进程只通过 process.stdout/stderr.write 输出协议和固定短码。
  console.log = console.error = console.warn = () => {};
  let katex;
  try {
    katex = require("./.tools/node_modules/katex");
  } catch {
    return fail("unavailable", 3);
  }
  try {
    const results = formulas.map((s, index) => ({ id: "F" + (index + 1), status: check(katex, s) }));
    process.stdout.write(JSON.stringify({ results }));
  } catch {
    fail("runner_error", 1);
  }
}

main();
