/** 后端接口封装，字段与 backend/src/folio_api/main.py 一致。 */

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

/** 非 2xx 时抛错，带上后端返回的 detail */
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

  /** pdf.js 从这个地址加载原文件 */
  fileUrl: (documentId: string) => `/api/documents/${documentId}/file`,
}
