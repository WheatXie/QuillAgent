import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { FileText, FolderOpen, MessageSquare, RefreshCw } from 'lucide-react'
import { motion } from 'motion/react'
import { api, type Root, type TreeEntry } from '@/api'
import { Button } from '@/components/arc/button/button'
import { EmptyState } from '@/components/arc/empty-state/empty-state'
import { Input } from '@/components/arc/input/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/arc/tabs/tabs'
import { TreeView, type TreeNode } from '@/components/arc/tree-view/tree-view'
import { PDFViewer } from '@/components/extend/pdf-viewer'

type Panel = 'files' | 'sessions'

export default function App() {
  // 最近打开的工作目录、当前打开的目录
  const [roots, setRoots] = useState<Root[]>([])
  const [root, setRoot] = useState<Root | null>(null)
  // 按相对路径缓存的目录内容，展开时才拉
  const [entries, setEntries] = useState<Record<string, TreeEntry[]>>({})
  const [expanded, setExpanded] = useState<string[]>([])
  // 当前阅读的文献
  const [reading, setReading] = useState<TreeEntry | null>(null)
  const [panel, setPanel] = useState<Panel>('files')
  const [pathInput, setPathInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const refreshRoots = useCallback(async () => {
    const list = await api.listRoots()
    setRoots(list)
    return list
  }, [])

  // 拉一层目录，顺带把它的子目录内容也拉回来
  // 注意：TreeView 只有拿到 children 才显示展开箭头，所以这里预取一层
  async function loadDir(rootId: string, path: string): Promise<Record<string, TreeEntry[]>> {
    const list = await api.listTree(rootId, path)
    const subdirs = list.filter((entry) => entry.type === 'dir').map((entry) => entry.rel_path)
    const sub = await Promise.all(
      subdirs.map(async (dir) => [dir, await api.listTree(rootId, dir)] as const),
    )
    return { [path]: list, ...Object.fromEntries(sub) }
  }

  // 首次进来恢复上次打开的工作目录
  useEffect(() => {
    refreshRoots()
      .then(async (list) => {
        const last = list[0]
        if (!last) return
        setRoot(last)
        setEntries(await loadDir(last.id, ''))
      })
      .catch((e: Error) => setError(e.message))
  }, [refreshRoots])

  async function openRoot(path: string) {
    const target = path.trim()
    if (!target) return
    setBusy(true)
    setError('')
    try {
      const opened = await api.openRoot(target)
      setRoot(opened)
      setEntries(await loadDir(opened.id, ''))
      setExpanded([])
      setReading(null)
      await refreshRoots()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function scan() {
    if (!root) return
    setBusy(true)
    setError('')
    try {
      const result = await api.scan(root.id)
      setEntries(await loadDir(root.id, ''))
      setExpanded([])
      setError(`扫描完成，新增 ${result.added} 个，更新 ${result.updated} 个`)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  // 展开目录时按需拉子项，只拉一次
  async function onExpanded(next: string[]) {
    setExpanded(next)
    if (!root) return
    const fresh = next.find((path) => entries[path] === undefined)
    if (fresh === undefined) return
    try {
      const loaded = await loadDir(root.id, fresh)
      setEntries((prev) => ({ ...prev, ...loaded }))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  function onSelect(node: TreeNode) {
    const entry = findEntry(entries, node.id)
    if (entry?.type === 'file' && entry.file_id) setReading(entry)
  }

  const nodes = toNodes(entries[''] ?? [], entries)

  return (
    <div className="app">
      <div className="board">
        {/* 图标栏：选中态靠滑块表达，不靠按钮变体 */}
        <nav className="rail" aria-label="主导航">
          <RailItem active={panel === 'files'} label="文件" onClick={() => setPanel('files')}>
            <FolderOpen size={20} strokeWidth={1.75} />
          </RailItem>
          <RailItem active={panel === 'sessions'} label="会话" onClick={() => setPanel('sessions')}>
            <MessageSquare size={20} strokeWidth={1.75} />
          </RailItem>
        </nav>

        <aside className="panel">
          {panel === 'files' ? (
            <>
              <header className="panel-head">
                <span className="mark" aria-hidden="true">
                  {(root?.name ?? 'folio').slice(0, 1).toUpperCase()}
                </span>
                <div className="panel-title">{root ? root.name : '工作目录'}</div>
                {root && (
                  <Button variant="ghost" size="sm" aria-label="重新扫描" loading={busy} onClick={scan}>
                    <RefreshCw size={15} strokeWidth={1.75} />
                  </Button>
                )}
              </header>

              {root ? (
                <>
                  <div className="panel-path" title={root.path}>
                    {root.path}
                  </div>
                  <div className="panel-body">
                    {nodes.length > 0 ? (
                      <TreeView
                        nodes={nodes}
                        expandedIds={expanded}
                        onExpandedChange={onExpanded}
                        onSelect={onSelect}
                        aria-label="文件树"
                      />
                    ) : (
                      <EmptyState
                        title="目录里还没有文件"
                        description="把 PDF 放进这个目录，再点右上角重新扫描"
                      />
                    )}
                  </div>
                </>
              ) : (
                <div className="panel-open">
                  <Input
                    label="打开本地目录"
                    description="填一个绝对路径，例如 ~/Papers"
                    value={pathInput}
                    onChange={(e) => setPathInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') openRoot(pathInput)
                    }}
                  />
                  <Button variant="primary" size="sm" loading={busy} onClick={() => openRoot(pathInput)}>
                    打开
                  </Button>
                  {roots.length > 0 && (
                    <div className="panel-recent">
                      {roots.map((item) => (
                        <button
                          key={item.id}
                          type="button"
                          className="recent-item"
                          onClick={() => openRoot(item.path)}
                        >
                          {item.name}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </>
          ) : (
            <>
              <header className="panel-head">
                <span className="mark" aria-hidden="true">
                  会
                </span>
                <div className="panel-title">会话</div>
              </header>
              <div className="panel-body">
                <EmptyState title="还没有会话" description="会话列表在 S3 接入，先按当前目录归集" />
              </div>
            </>
          )}
          {error && <div className="panel-foot">{error}</div>}
        </aside>

        <main className="stage">
          <div className="stage-sheet">
            {reading && reading.file_id ? (
              <PDFViewer
                src={api.fileUrl(reading.file_id)}
                fileName={reading.name}
                showUpload={false}
                className="viewer"
              />
            ) : (
              <div className="center-stage">
                <EmptyState
                  title="选一篇论文开始读"
                  description="左侧点开目录，点一下 PDF"
                  icon={<FileText size={20} strokeWidth={1.75} />}
                />
              </div>
            )}
          </div>
        </main>

        <aside className="inspector" aria-label="文献信息">
          <header className="panel-head">
            <div className="panel-title">文献信息</div>
          </header>
          <div className="inspector-body">
            {reading ? (
              <>
                <div className="meta-list">
                  <span className="meta-key">文件</span>
                  <span className="meta-value" title={reading.name}>
                    {reading.name}
                  </span>
                  <span className="meta-key">大小</span>
                  <span className="meta-value">{formatSize(reading.size_bytes ?? 0)}</span>
                </div>
                <Tabs defaultValue="outline">
                  <TabsList aria-label="文献信息分区">
                    <TabsTrigger value="outline">大纲</TabsTrigger>
                    <TabsTrigger value="blocks">文字块</TabsTrigger>
                  </TabsList>
                  <TabsContent value="outline">
                    <p className="placeholder-note">
                      解析接入后这里按章节列出大纲，点一条跳到对应页。
                    </p>
                  </TabsContent>
                  <TabsContent value="blocks">
                    <p className="placeholder-note">
                      解析接入后这里列出文字块和坐标，用来核对高亮是否贴合。
                    </p>
                  </TabsContent>
                </Tabs>
              </>
            ) : (
              <p className="placeholder-note">选一篇论文后，这里显示它的大纲与文字块。</p>
            )}
          </div>
        </aside>
      </div>
    </div>
  )
}

/** 图标栏的一项，选中时同一块填充滑过去 */
function RailItem({
  active,
  label,
  onClick,
  children,
}: {
  active: boolean
  label: string
  onClick: () => void
  children: ReactNode
}) {
  return (
    <button
      type="button"
      className="rail-item"
      data-active={active}
      aria-label={label}
      aria-current={active ? 'page' : undefined}
      onClick={onClick}
    >
      {active && (
        <motion.span
          layoutId="rail-active"
          className="rail-active"
          transition={{ type: 'spring', bounce: 0, duration: 0.32 }}
        />
      )}
      <span className="rail-icon">{children}</span>
    </button>
  )
}

/** 把一层条目拼成 TreeView 的节点，已加载过的子目录才带 children */
function toNodes(list: TreeEntry[], entries: Record<string, TreeEntry[]>): TreeNode[] {
  return list.map((entry) => ({
    id: entry.rel_path,
    label: entry.name,
    children: entry.type === 'dir' ? toNodes(entries[entry.rel_path] ?? [], entries) : undefined,
  }))
}

/** 按相对路径找回条目，选中时用它判断是文件还是目录 */
function findEntry(entries: Record<string, TreeEntry[]>, relPath: string): TreeEntry | undefined {
  for (const list of Object.values(entries)) {
    const hit = list.find((entry) => entry.rel_path === relPath)
    if (hit) return hit
  }
  return undefined
}

/** 字节数转成人看的大小 */
function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}
