#!/usr/bin/env node
/**
 * 从本地 Arc 组件库把指定组件（含其内部依赖闭包）拷贝到 frontend/src/components/arc。
 *
 * 用途：项目约定所有 UI 组件都从 Arc 取，不手写。这个脚本让"取组件"成为一条命令，
 * 避免每次手工复制时漏掉内部依赖。
 *
 * 用法：node scripts/arc-add.mjs sidebar button
 * 环境变量：ARC_SRC 指向 Arc 仓库根目录，默认 /Users/melonte/Desktop/uiarc
 */
import { cp, mkdir, readdir, readFile, writeFile, access } from "node:fs/promises";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const PROJECT = resolve(HERE, "..");
const ARC_SRC = process.env.ARC_SRC ?? "/Users/melonte/Desktop/uiarc";
const ARC_COMPONENTS = join(ARC_SRC, "src/components/arc");
const OUT_COMPONENTS = join(PROJECT, "frontend/src/components/arc");

const ids = process.argv.slice(2);
if (ids.length === 0) {
  console.error("用法: node scripts/arc-add.mjs <组件名> [组件名...]");
  process.exit(1);
}

/** 判断路径是否存在，用于容错 */
async function exists(path) {
  try {
    await access(path);
    return true;
  } catch {
    return false;
  }
}

/** 收集单个文件里 import 到 arc 内部的相对路径依赖 */
async function arcImportsOf(file) {
  const code = await readFile(file, "utf8");
  const specs = [...code.matchAll(/from\s+["']([^"']+)["']/g)].map((m) => m[1]);
  const deps = [];
  for (const spec of specs) {
    if (!spec.startsWith(".")) continue;
    const target = resolve(dirname(file), spec);
    const base = target.endsWith(".css") ? target : target;
    // 依赖可能是目录（index）也可能是带扩展名的文件，这里按 TS 常见写法补全
    for (const candidate of [base, `${base}.tsx`, `${base}.ts`, `${base}/index.ts`]) {
      if (await exists(candidate) && candidate.startsWith(ARC_COMPONENTS)) {
        deps.push(candidate);
        break;
      }
    }
  }
  return deps;
}

/** 递归遍历目录，返回其中的源码文件 */
async function walk(dir) {
  const out = [];
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...(await walk(full)));
    else if (/\.(tsx|ts|css)$/.test(entry.name)) out.push(full);
  }
  return out;
}

const queue = [];
const copied = new Set();

// 入口组件
for (const id of ids) {
  const dir = join(ARC_COMPONENTS, id);
  if (!(await exists(dir))) {
    console.error(`找不到组件: ${id}`);
    process.exit(1);
  }
  queue.push(...(await walk(dir)));
}

// lib 是公共工具，几乎每个组件都会用到
queue.push(...(await walk(join(ARC_COMPONENTS, "lib"))));

const external = new Set();

while (queue.length > 0) {
  const file = queue.pop();
  if (copied.has(file)) continue;
  copied.add(file);

  const rel = relative(ARC_COMPONENTS, file);
  const dest = join(OUT_COMPONENTS, rel);
  await mkdir(dirname(dest), { recursive: true });
  await cp(file, dest);

  if (!/\.(ts|tsx)$/.test(file)) continue;
  for (const dep of await arcImportsOf(file)) queue.push(dep);

  const code = await readFile(file, "utf8");
  for (const m of code.matchAll(/from\s+["']([^"']+)["']/g)) {
    if (!m[1].startsWith(".")) external.add(m[1]);
  }
}

// 主题变量
await cp(join(ARC_COMPONENTS, "foundation.css"), join(OUT_COMPONENTS, "foundation.css"));

// 示例头像等静态资源，组件里引用了 /media/... 路径
const mediaSrc = join(ARC_SRC, "public/media");
if (await exists(mediaSrc)) {
  await cp(mediaSrc, join(PROJECT, "frontend/public/media"), { recursive: true });
}

console.log(`已拷贝 ${copied.size} 个文件到 frontend/src/components/arc`);
console.log(`外部依赖: ${[...external].sort().join(" ")}`);
