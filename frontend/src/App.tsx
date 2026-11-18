import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { FileText, FolderOpen, FolderPlus, MessageSquare, RefreshCw, Upload } from 'lucide-react'
import { motion } from 'motion/react'
import { api, type BlocksPayload, type FileNode, type ParseStatus, type Project, type Tree } from '@/api'
import { Badge } from '@/components/arc/badge/badge'
import { Button } from '@/components/arc/button/button'
import { EmptyState } from '@/components/arc/empty-state/empty-state'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/arc/tabs/tabs'
import { ToastStack, ToastStackProvider, useToastStack } from '@/components/arc/toast-stack/toast-stack'
import { TreeView, type TreeNode } from '@/components/arc/tree-view/tree-view'
import { PDFViewer } from '@/components/extend/pdf-viewer'

type Panel = 'files' | 'sessions'

/** 状态到 badge 的映射：文案给用户看，tone 决定颜色 */
const STATUS: Record<ParseStatus, { label: string; tone: 'neutral' | 'info' | 'success' | 'danger' | 'warning' }> = {
  pending: { label: '排队中', tone: 'neutral' },
  parsing: { label: '解析中', tone: 'info' },
  ready: { label: '已解析', tone: 'success' },
  failed: { label: '失败', tone: 'danger' },
  stale: { label: '需重解析', tone: 'warning' },
}

export default function App() {
  return (
    <ToastStackProvider duration={5000}>
      <Shell />
      {/* 删除提示挂在项目区域正上方，倒计时由 toast 自带的细线表达 */}
      <ToastStack position="top-center" />
    </ToastStackProvider>
  )
}

function Shell() {
  const notify = useToastStack()
  const [projects, setProjects] = useState<Project[]>([])
  const [project, setProject] = useState<Project | null>(null)
  const [tree, setTree] = useState<Tree>({ dirs: [], files: [] })
  const [expanded, setExpanded] = useState<string[]>([])
  const [reading, setReading] = useState<FileNode | null>(null)
  const [blocks, setBlocks] = useState<BlocksPayload | null>(null)
  const [panel, setPanel] = useState<Panel>('files')
  const [switching, setSwitching] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [uploadDir, setUploadDir] = useState<string | null>(null)

  const loadTree = useCallback(async (projectId: string) => {
    const next = await api.tree(projectId)
    setTree(next)
    return next
  }, [])

  // 首次进来恢复最近一个项目
  useEffect(() => {
    api
      .listProjects()
      .then(async (list) => {
        setProjects(list)
        const last = list[0]
        if (!last) return
        setProject(last)
        await loadTree(last.id)
      })
      .catch((e: Error) => setError(e.message))
  }, [loadTree])

  // 解析中的文件每 1.5 秒刷新一次，状态变了就停
  useEffect(() => {
    if (!project) return
    const waiting = tree.files.some((item) => item.status === 'pending' || item.status === 'parsing')
    if (!waiting) return
    const timer = window.setInterval(() => {
      loadTree(project.id).catch(() => undefined)
    }, 1500)
    return () => window.clearInterval(timer)
  }, [project, tree, loadTree])

  // 打开文件时拉解析产物；没解析完就清空
  useEffect(() => {
    if (!reading || reading.status !== 'ready') {
      setBlocks(null)
      return
    }
    let live = true
    api
      .blocks(reading.id)
      .then((data) => {
        if (live) setBlocks(data)
      })
      .catch(() => {
        if (live) setBlocks(null)
      })
    return () => {
      live = false
    }
  }, [reading])

  async function createProject() {
    const name = window.prompt('新项目叫什么？', '新的研究项目')
    if (!name) return
    setBusy(true)
    try {
      const created = await api.createProject(name)
      setProjects(await api.listProjects())
      setProject(created)
      setTree({ dirs: [], files: [] })
      setReading(null)
      setSwitching(false)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function switchProject(next: Project) {
    setProject(next)
    setSwitching(false)
    setReading(null)
    setExpanded([])
    try {
      await loadTree(next.id)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  async function createDir(parentId: string | null) {
    if (!project) return
    const name = window.prompt('文件夹名', '新文件夹')
    if (!name) return
    try {
      await api.createDir(project.id, name, parentId)
      if (parentId) setExpanded((prev) => (prev.includes(`dir:${parentId}`) ? prev : [...prev, `dir:${parentId}`]))
      await loadTree(project.id)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  async function upload(file: File, dirId: string | null) {
    if (!project) return
    setBusy(true)
    try {
      const row = await api.upload(project.id, dirId, file)
      await loadTree(project.id)
      setReading(row)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function rename(item: FileNode) {
    const name = window.prompt('新文件名', item.name)
    if (!name || name === item.name) return
    try {
      const next = await api.updateFile(item.id, { name })
      if (project) await loadTree(project.id)
      if (reading?.id === next.id) setReading(next)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  // 删除先落软删，五秒内点撤回能救回来
  function remove(item: FileNode) {
    if (!project) return
    api
      .deleteFile(item.id)
      .then(async () => {
        if (reading?.id === item.id) setReading(null)
        await loadTree(project.id)
        const id = notify.toast({
          type: 'info',
          title: `已删除 ${item.name}`,
          description: '五秒内可以撤回',
          duration: 5000,
          action: {
            label: '撤回',
            onClick: () => {
              api
                .restoreFile(item.id)
                .then(async (restored) => {
                  notify.update(id, {
                    type: 'success',
                    title: `已恢复 ${restored.name}`,
                    description: undefined,
                    action: undefined,
                    duration: 2000,
                  })
                  await loadTree(project.id)
                })
                .catch((e: Error) => setError(e.message))
            },
          },
        })
      })
      .catch((e: Error) => setError(e.message))
  }

  const nodes = useMemo(() => buildTree(tree), [tree])

  function onSelect(node: TreeNode) {
    if (!node.id.startsWith('file:')) {
      setUploadDir(node.id.slice(4))
      return
    }
    const id = node.id.slice(5)
    const row = tree.files.find((item) => item.id === id)
    if (row) setReading(row)
  }

  return (
    <div className="app">
      <div className="board">
        <nav className="rail" aria-label="主导航">
          <RailItem active={panel === 'files'} label="文件" onClick={() => setPanel('files')}>
            <FolderOpen size={20} strokeWidth={1.75} />
          </RailItem>
          <RailItem active={panel === 'sessions'} label="会话" onClick={() => setPanel('sessions')}>
            <MessageSquare size={20} strokeWidth={1.75} />
          </RailItem>
        </nav>

        <aside className="panel">
          <header className="panel-head">
            <span className="mark" aria-hidden="true">
              {(project?.name ?? '未').slice(0, 1).toUpperCase()}
            </span>
            <button type="button" className="panel-title panel-switch" onClick={() => setSwitching((v) => !v)}>
              {project ? project.name : '新建项目'}
            </button>
            <Button variant="ghost" size="sm" aria-label="新建项目" onClick={createProject} loading={busy}>
              <FolderPlus size={15} strokeWidth={1.75} />
            </Button>
          </header>

          {switching && (
            <div className="project-list">
              {projects.map((item) => (
                <button key={item.id} type="button" className="project-item" onClick={() => switchProject(item)}>
                  <span className="project-name">{item.name}</span>
                  <span className="project-count">{item.file_count}</span>
                </button>
              ))}
            </div>
          )}

          {panel === 'files' ? (
            project ? (
              <>
                <div className="panel-path" title={project.path}>
                  {project.path.replace(/^.*\/data\/projects\//, 'data/projects/')}
                </div>
                <div className="panel-actions">
                  <label className="upload-button">
                    <Upload size={14} strokeWidth={1.75} />
                    上传 PDF
                    <input
                      type="file"
                      accept="application/pdf"
                      hidden
                      onChange={(e) => {
                        const file = e.target.files?.[0]
                        if (file) upload(file, uploadDir)
                        e.target.value = ''
                      }}
                    />
                  </label>
                  <Button variant="ghost" size="sm" aria-label="新建文件夹" onClick={() => createDir(uploadDir)}>
                    <FolderPlus size={14} strokeWidth={1.75} />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label="刷新"
                    onClick={() => loadTree(project.id).catch((e: Error) => setError(e.message))}
                  >
                    <RefreshCw size={14} strokeWidth={1.75} />
                  </Button>
                </div>
                <div className="panel-body">
                  {nodes.length > 0 ? (
                    <TreeView
                      nodes={nodes}
                      expandedIds={expanded}
                      onExpandedChange={setExpanded}
                      onSelect={onSelect}
                      aria-label="文件树"
                    />
                  ) : (
                    <EmptyState title="项目还是空的" description="上传一篇 PDF，解析会自动开始" />
                  )}
                </div>
              </>
            ) : (
              <div className="panel-open">
                <p className="placeholder-note">还没有项目。点右上角新建一个，文件会存在项目自己的目录里。</p>
              </div>
            )
          ) : (
            <>
              <header className="panel-head">
                <div className="panel-title">会话</div>
              </header>
              <div className="panel-body">
                <EmptyState title="还没有会话" description="会话列表在 S3 接入" />
              </div>
            </>
          )}
          {error && <div className="panel-foot">{error}</div>}
        </aside>

        <main className="stage">
          <div className="stage-sheet">
            {reading ? (
              <PDFViewer
                src={api.fileUrl(reading.id)}
                fileName={reading.name}
                showUpload={false}
                className="viewer"
              />
            ) : (
              <div className="center-stage">
                <EmptyState
                  title="选一篇论文开始读"
                  description="左侧点开文件夹，点一下 PDF"
                  icon={<FileText size={20} strokeWidth={1.75} />}
                />
              </div>
            )}
          </div>
        </main>

        <aside className="inspector" aria-label="文献信息">
          <header className="panel-head">
            <div className="panel-title">文献信息</div>
            {reading && (
              <Button variant="ghost" size="sm" onClick={() => remove(reading)}>
                删除
              </Button>
            )}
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
                  <span className="meta-value">{formatSize(reading.size_bytes)}</span>
                  <span className="meta-key">状态</span>
                  <span className="meta-value">
                    <Badge size="sm" tone={STATUS[reading.status].tone} dot>
                      {STATUS[reading.status].label}
                    </Badge>
                  </span>
                  {blocks && (
                    <>
                      <span className="meta-key">页数</span>
                      <span className="meta-value">{blocks.page_count}</span>
                      <span className="meta-key">文字块</span>
                      <span className="meta-value">{blocks.blocks.length}</span>
                    </>
                  )}
                </div>
                <div className="panel-actions">
                  <Button variant="ghost" size="sm" onClick={() => rename(reading)}>
                    改名
                  </Button>
                </div>
                <Tabs defaultValue="outline">
                  <TabsList aria-label="文献信息分区">
                    <TabsTrigger value="outline">大纲</TabsTrigger>
                    <TabsTrigger value="blocks">文字块</TabsTrigger>
                  </TabsList>
                  <TabsContent value="outline">
                    {blocks && blocks.outline.length > 0 ? (
                      <ol className="outline-list">
                        {blocks.outline.map((item, index) => (
                          <li
                            key={`${item.page}-${index}`}
                            className="outline-item"
                            style={{ paddingLeft: (item.level - 1) * 12 }}
                          >
                            <span className="outline-title">{item.title}</span>
                            <span className="outline-page">{item.page}</span>
                          </li>
                        ))}
                      </ol>
                    ) : (
                      <p className="placeholder-note">这篇 PDF 没有自带目录。章节树等解析器接入后再补。</p>
                    )}
                  </TabsContent>
                  <TabsContent value="blocks">
                    {blocks ? (
                      <div className="block-list">
                        {blocks.blocks.slice(0, 200).map((item) => (
                          <div key={item.id} className="block-row">
                            <span className="block-meta">
                              p{item.page} · {item.type}
                            </span>
                            <span className="block-text">{item.text || `(${item.type})`}</span>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="placeholder-note">解析完成后这里列出文字块和坐标。</p>
                    )}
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

/** 文件夹优先、按名字排序，把平铺的树拼成层级节点 */
function buildTree(tree: Tree): TreeNode[] {
  const filesByDir = new Map<string | null, FileNode[]>()
  for (const file of tree.files) {
    const key = file.dir_id ?? null
    filesByDir.set(key, [...(filesByDir.get(key) ?? []), file])
  }

  const childrenOf = (parentId: string | null): TreeNode[] => {
    const dirs = tree.dirs
      .filter((dir) => dir.parent_id === parentId)
      .sort((a, b) => a.name.localeCompare(b.name))
      .map<TreeNode>((dir) => {
        const children = childrenOf(dir.id)
        return {
          id: `dir:${dir.id}`,
          label: dir.name,
          children: children.length > 0 ? children : undefined,
        }
      })
    const files = (filesByDir.get(parentId) ?? [])
      .sort((a, b) => a.name.localeCompare(b.name))
      .map<TreeNode>((file) => ({
        id: `file:${file.id}`,
        label: file.name,
        trailing: (
          <Badge size="sm" tone={STATUS[file.status].tone} dot>
            {file.status === 'parsing' ? `${file.progress}%` : STATUS[file.status].label}
          </Badge>
        ),
      }))
    return [...dirs, ...files]
  }

  return childrenOf(null)
}

/** 字节数转成人看的大小 */
function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}
