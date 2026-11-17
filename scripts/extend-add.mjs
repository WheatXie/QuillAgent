#!/usr/bin/env node
// 从 Extend UI 注册表拷组件进项目：拉 JSON、递归收依赖、按路径落盘
// 用法：node scripts/extend-add.mjs pdf-viewer

import { mkdir, writeFile } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const REGISTRY = 'https://www.extend.ai/ui/r'
const HERE = dirname(fileURLToPath(import.meta.url))
const SRC = resolve(HERE, '../frontend/src')

// 注册表里的路径映射到本项目的 src 下
function targetPath(path) {
  const normalized = path
    .replace(/^registry\/new-york-v4\/ui\//, 'components/ui/')
    .replace(/^registry\/new-york-v4\/lib\//, 'lib/')
    .replace(/^registry\/new-york-v4\/blocks\//, 'components/blocks/')
    .replace(/^components\//, 'components/')
    .replace(/^lib\//, 'lib/')
  return join(SRC, normalized)
}

// 依赖里的 @extend/ 前缀去掉，剩下的是注册表里的组件名
function itemName(name) {
  return name.replace(/^@extend\//, '')
}

const seen = new Set()
const npmDeps = new Set()

async function fetchItem(name) {
  const url = `${REGISTRY}/${itemName(name)}.json`
  const response = await fetch(url)
  if (!response.ok) throw new Error(`取不到 ${url}：${response.status}`)
  return response.json()
}

async function add(name) {
  const key = itemName(name)
  if (seen.has(key)) return
  seen.add(key)

  const item = await fetchItem(key)
  for (const dep of item.dependencies ?? []) npmDeps.add(dep)

  // 先把子依赖走完，父组件文件最后写，输出顺序好读
  for (const dep of item.registryDependencies ?? []) await add(dep)

  for (const file of item.files ?? []) {
    const target = targetPath(file.path)
    await mkdir(dirname(target), { recursive: true })
    await writeFile(target, file.content, 'utf8')
    console.log(`  ${file.path} -> ${target.replace(SRC, 'src')}`)
  }
}

const wanted = process.argv.slice(2)
if (wanted.length === 0) {
  console.error('用法：node scripts/extend-add.mjs <组件名>...')
  process.exit(1)
}

for (const name of wanted) await add(name)

console.log(`\n共 ${seen.size} 个注册表条目`)
console.log('需要安装的 npm 依赖：')
for (const dep of [...npmDeps].sort()) console.log(`  ${dep}`)
