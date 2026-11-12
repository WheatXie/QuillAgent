import { useEffect, useRef, useState } from 'react'
import * as pdfjs from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

// PDF 解析放 worker 线程，主线程只负责绘制
pdfjs.GlobalWorkerOptions.workerSrc = workerUrl

interface Props {
  /** 原文件地址 */
  url: string
}

/**
 * 逐页把 PDF 画到 canvas。
 *
 * canvas 手动创建在 React 不管的 div 里，避免两边改同一棵 DOM。
 * 注意：画布按 devicePixelRatio 放大，再用 CSS 缩回逻辑尺寸，高分屏文字才清晰。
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

    // v6 起 getDocument 收参数对象
    const task = pdfjs.getDocument({ url })
    const ratio = window.devicePixelRatio || 1
    const scale = 1.35 * ratio

    task.promise
      .then(async (pdf) => {
        if (cancelled) return
        setPageCount(pdf.numPages)

        // 按页序逐页渲染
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
