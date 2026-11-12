import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { FileUp, FolderPlus } from 'lucide-react'
import { Button } from '@/components/arc/button/button'
import { EmptyState } from '@/components/arc/empty-state/empty-state'
import { TreeView, type TreeNode } from '@/components/arc/tree-view/tree-view'
import { PdfViewer } from './components/PdfViewer'
import { api, type DocumentItem, type Workspace } from './api'

/** 树节点 id 带前缀，选中时靠前缀判断点的是项目还是论文 */
const WS = 'ws:'
const DOC = 'doc:'

export default function App() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [activeDoc, setActiveDoc] = useState<DocumentItem | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)

  const refresh = useCallback(async () => {
    try {
      setWorkspaces(await api.listWorkspaces())
      setError(null)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  // 项目当文件夹、论文当文件，正好对应 TreeView 的两级结构
  const nodes = useMemo<TreeNode[]>(
    () =>
      workspaces.map((workspace) => ({
        id: `${WS}${workspace.id}`,
        label: workspace.name,
        children: workspace.documents.map((doc) => ({
          id: `${DOC}${doc.id}`,
          label: doc.filename,
        })),
      })),
    [workspaces],
  )

  function pickDocument(id: string) {
    if (!id.startsWith(DOC)) return
    const docId = id.slice(DOC.length)
    const found = workspaces.flatMap((w) => w.documents).find((d) => d.id === docId)
    if (found) setActiveDoc(found)
  }

  async function createWorkspace() {
    setBusy(true)
    try {
      await api.createWorkspace('未命名项目')
      await refresh()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setBusy(false)
    }
  }

  /**
   * 上传论文。没有项目时先建一个，让"第一次进来直接拖 PDF"这条路走得通。
   */
  async function upload(file: File | undefined) {
    if (!file) return
    setBusy(true)
    setError(null)
    try {
      const target = workspaces[0] ?? (await api.createWorkspace('我的第一个项目'))
      const created = await api.upload(target.id, file)
      await refresh()
      setActiveDoc(created)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setBusy(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  const totalDocs = workspaces.reduce((sum, w) => sum + w.documents.length, 0)

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="sidebar-head">
          <span className="brand">folio</span>
          <Button size="sm" variant="ghost" onClick={createWorkspace} disabled={busy}>
            <FolderPlus size={16} strokeWidth={1.7} />
            新建项目
          </Button>
        </div>
        <div className="sidebar-body">
          {nodes.length > 0 ? (
            <TreeView nodes={nodes} onSelect={(node) => pickDocument(node.id)} aria-label="研究项目" />
          ) : (
            <p className="sidebar-foot">还没有项目</p>
          )}
        </div>
        <div className="sidebar-foot">
          {workspaces.length} 个项目 · {totalDocs} 篇文献
        </div>
      </aside>

      <main className="main">
        <div className="doc-bar">
          <span className="doc-name">{activeDoc?.filename ?? '未选择文献'}</span>
          <Button size="sm" variant="secondary" onClick={() => fileInput.current?.click()} disabled={busy}>
            <FileUp size={16} strokeWidth={1.7} />
            {busy ? '处理中' : '上传 PDF'}
          </Button>
          <input
            ref={fileInput}
            type="file"
            accept="application/pdf"
            hidden
            onChange={(event) => void upload(event.target.files?.[0])}
          />
        </div>

        {activeDoc ? (
          <PdfViewer url={api.fileUrl(activeDoc.id)} />
        ) : (
          <div className="center-stage">
            <EmptyState
              title="先放进一篇论文"
              description="上传 PDF，正文会在这里直接打开。左栏按项目归档，后面读到的批注和会话都挂在同一篇文献上。"
              action={
                <Button variant="primary" onClick={() => fileInput.current?.click()}>
                  选择 PDF
                </Button>
              }
            />
          </div>
        )}
        {error ? <p className="error-line">{error}</p> : null}
      </main>
    </div>
  )
}
