import { useEffect, useRef, useState } from 'react'
import * as pdfjs from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

// pdf.js 的解析放到 worker 线程里跑，主线程只负责画
pdfjs.GlobalWorkerOptions.workerSrc = workerUrl

interface Props {
  /** 后端回放原文件的地址 */
  url: string
}

/**
 * 把整篇 PDF 逐页画到 canvas 上。
 *
 * canvas 是命令式创建的，放在一个 React 不管的空 div 里，避免两边同时改同一棵 DOM。
 * 每页按 devicePixelRatio 放大再用 CSS 缩回逻辑尺寸，高分屏上文字才不糊。
 */
export function PdfViewer({ url }: Props) {
  const stageRef = useRef<HTMLDivElement>(null)
  const [pageCount, setPageCount] = useState(0)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const stage = stageRef.current
    if (!stage) return

    let cancelled = false
    stage.replaceChildren()
    setPageCount(0)
    setError(null)

    // v6 起 getDocument 只收参数对象
    const task = pdfjs.getDocument({ url })
    const ratio = window.devicePixelRatio || 1
    const scale = 1.35 * ratio

    task.promise
      .then(async (pdf) => {
        if (cancelled) return
        setPageCount(pdf.numPages)

        for (let index = 1; index <= pdf.numPages; index += 1) {
          const page = await pdf.getPage(index)
          if (cancelled) return

          const viewport = page.getViewport({ scale })
          const canvas = document.createElement('canvas')
          canvas.className = 'pdf-page'
          canvas.width = Math.floor(viewport.width)
          canvas.height = Math.floor(viewport.height)
          canvas.style.width = `${Math.floor(viewport.width / ratio)}px`
          canvas.style.height = `${Math.floor(viewport.height / ratio)}px`
          stage.appendChild(canvas)

          await page.render({ canvas, viewport }).promise
        }
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason))
      })

    return () => {
      cancelled = true
      stage.replaceChildren()
      void task.destroy()
    }
  }, [url])

  return (
    <div className="viewer">
      {error ? <p className="error-line">加载失败：{error}</p> : null}
      {!error && pageCount === 0 ? <p className="error-line">正在解析 PDF…</p> : null}
      <div ref={stageRef} />
    </div>
  )
}
