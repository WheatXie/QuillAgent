/** 后端接口封装，字段与 backend/src/folio_api/main.py 一致。 */

/** 工作目录 */
export interface Root {
  id: string
  name: string
  path: string
  last_opened_at: string
}

/** 目录树里的一层条目 */
export interface TreeEntry {
  name: string
  rel_path: string
  type: 'dir' | 'file'
  kind?: 'pdf' | 'markdown' | 'text' | 'image' | 'other'
  size_bytes?: number
  file_id?: string | null
}

async function parse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const text = await response.text()
    throw new Error(`${response.status} ${text}`)
  }
  return response.json() as Promise<T>
}

export const api = {
  /** 最近打开的工作目录 */
  listRoots: () => fetch('/api/roots').then((r) => parse<Root[]>(r)),

  /** 登记一个本地目录，已登记过只刷新打开时间 */
  openRoot: (path: string) =>
    fetch('/api/roots', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ path }),
    }).then((r) => parse<Root>(r)),

  /** 列一层目录，path 为空表示根目录 */
  listTree: (rootId: string, path = '') =>
    fetch(`/api/roots/${rootId}/tree?path=${encodeURIComponent(path)}`).then((r) =>
      parse<TreeEntry[]>(r),
    ),

  /** 扫一遍目录，把新文件和改动过的文件入库 */
  scan: (rootId: string) =>
    fetch(`/api/roots/${rootId}/scan`, { method: 'POST' }).then((r) =>
      parse<{ added: number; updated: number }>(r),
    ),

  /** 往指定子目录上传一个文件 */
  upload: (rootId: string, dir: string, file: File) => {
    const body = new FormData()
    body.append('dir', dir)
    body.append('file', file)
    return fetch(`/api/roots/${rootId}/upload`, { method: 'POST', body }).then((r) =>
      parse<{ id: string; rel_path: string; kind: string; size_bytes: number }>(r),
    )
  },

  /** 原文件的地址，阅读器直接从这里加载 */
  fileUrl: (fileId: string) => `/api/files/${fileId}/raw`,
}
