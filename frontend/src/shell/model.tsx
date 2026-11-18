/** 侧栏与信息栏共用的展示模型：解析状态表、状态标记、文件树拼装、大小格式化 */
import type { FileNode, ParseStatus, Tree } from '@/api'
import type { TreeNode } from '@/components/arc/tree-view/tree-view'

/** 侧栏看的是文件还是会话 */
export type Shelf = 'files' | 'sessions'

/** 解析状态的文案与色相，状态标记、信息栏、提示共用这一张表 */
export const STATUS: Record<ParseStatus, { label: string; tone: 'neutral' | 'info' | 'success' | 'danger' | 'warning' }> = {
  pending: { label: '排队中', tone: 'neutral' },
  parsing: { label: '解析中', tone: 'info' },
  ready: { label: '已解析', tone: 'success' },
  failed: { label: '解析失败', tone: 'danger' },
  stale: { label: '待重解析', tone: 'warning' },
}

/**
 * 行尾的状态标记。
 * 已解析是常态，不占位置；只有排队、解析、失败、待重解析才画出来，解析中额外带上进度。
 */
export function StatusMark({ status, progress }: { status: ParseStatus; progress: number }) {
  if (status === 'ready') return null
  if (status === 'parsing') {
    return (
      <span className="statusProgress" title={`解析中 ${progress}%`}>
        <span className="statusDot" data-tone="info" aria-hidden="true" />
        {progress}%
      </span>
    )
  }
  const label = STATUS[status].label
  return <span className="statusDot" data-tone={STATUS[status].tone} role="img" aria-label={label} title={label} />
}

/**
 * 文件夹只做一层，所以树上只有「根 → 文件夹 → 文件」这一种形状。
 * 指向未知目录或更深层目录的文件回到根，宁可位置奇怪，也不能从界面上消失。
 */
export function buildTree(tree: Tree): TreeNode[] {
  const rootDirs = tree.dirs.filter((dir) => !dir.parent_id).sort((a, b) => a.name.localeCompare(b.name))
  const known = new Set(rootDirs.map((dir) => dir.id))
  const filesByDir = new Map<string | null, FileNode[]>()
  for (const file of tree.files) {
    const key = file.dir_id && known.has(file.dir_id) ? file.dir_id : null
    filesByDir.set(key, [...(filesByDir.get(key) ?? []), file])
  }

  const fileNodes = (dirId: string | null): TreeNode[] =>
    (filesByDir.get(dirId) ?? [])
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((file) => ({
        id: `file:${file.id}`,
        label: file.name,
        kind: 'file' as const,
        trailing: <StatusMark status={file.status} progress={file.progress} />,
      }))

  const dirNodes = rootDirs.map<TreeNode>((dir) => {
    const children = fileNodes(dir.id)
    return {
      id: `dir:${dir.id}`,
      label: dir.name,
      kind: 'folder',
      children: children.length > 0 ? children : undefined,
    }
  })

  return [...dirNodes, ...fileNodes(null)]
}

/** 字节数转成人看的大小 */
export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}
