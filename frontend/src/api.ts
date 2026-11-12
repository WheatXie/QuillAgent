/** 后端接口的薄封装。字段名与 backend/src/folio_api/main.py 返回的结构一一对应。 */

export interface DocumentItem {
  id: string
  filename: string
  size_bytes: number
  created_at: string
}

export interface Workspace {
  id: string
  name: string
  documents: DocumentItem[]
}

/** 统一处理非 2xx：把后端 detail 抛出来，前端才不会静默失败 */
async function parse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const text = await res.text()
    throw new Error(`${res.status} ${text}`)
  }
  return (await res.json()) as T
}

export const api = {
  listWorkspaces: () => fetch('/api/workspaces').then((r) => parse<Workspace[]>(r)),

  createWorkspace: (name: string) =>
    fetch('/api/workspaces', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    }).then((r) => parse<Workspace>(r)),

  upload: async (workspaceId: string, file: File) => {
    const form = new FormData()
    form.append('workspace_id', workspaceId)
    form.append('file', file)
    return parse<DocumentItem>(await fetch('/api/documents', { method: 'POST', body: form }))
  },

  /** pdf.js 直接加载这个地址，走同源代理，不额外配置 CORS */
  fileUrl: (documentId: string) => `/api/documents/${documentId}/file`,
}
