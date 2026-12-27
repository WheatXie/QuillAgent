import { useEffect, useState, type KeyboardEvent, type RefObject } from "react";
import { ChevronLeft, ChevronRight, Download, LoaderCircle, Scan, ZoomIn } from "lucide-react";
import Button from "@/components/arc/button/button";
import { Dialog, DialogContent } from "@/components/arc/dialog/dialog";
import { loadSharedPdfEngine } from "@/lib/pdf-thumbnail-utils";
import { saveBlob, type Working } from "./document";
import { exportCopy, openProof, type ExportCopy, type Proof } from "./proof";
import type { Content } from "./protocol";
import s from "./ProofDialog.module.css";
import common from "./Workbench.module.css";

function Progress({ text }: { text: string }) {
  return (
    <div className={s.message} role="status">
      <LoaderCircle className={common.spin} size={18} aria-hidden />
      {text}
    </div>
  );
}

function Page({ proof, index, zoom }: { proof: Proof; index: number; zoom: boolean }) {
  const [src, setSrc] = useState("");
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void proof.render(index, signal).then(
      (url) => {
        if (!signal.aborted) setSrc(url);
      },
      () => {
        if (!signal.aborted) setFailed(true);
      },
    );
    return () => controller.abort();
  }, [proof, index, retry]);

  if (failed)
    return (
      <div className={s.message} role="alert">
        第 {index + 1} 页显示失败
        <Button
          size="sm"
          variant="secondary"
          onClick={() => {
            setFailed(false);
            setSrc("");
            setRetry(retry + 1);
          }}
        >
          重新加载
        </Button>
      </div>
    );
  if (!src) return <Progress text={`正在显示第 ${index + 1} 页…`} />;
  return (
    <div className={s.sheet} data-zoom={zoom} tabIndex={0} role="region" aria-label="排版页面">
      <img
        alt={`第 ${index + 1} 页，共 ${proof.count} 页`}
        src={src}
        onError={() => {
          proof.discard(index);
          setFailed(true);
        }}
        draggable={false}
      />
    </div>
  );
}

type Props<T extends Content> = {
  working: Working<T>;
  title: string;
  name: string;
  open: boolean;
  close: () => void;
  trigger: RefObject<HTMLButtonElement | null>;
};

export function ProofDialog<T extends Content>({
  working: { doc, path },
  title,
  name,
  open,
  close,
  trigger,
}: Props<T>) {
  const [copy, setCopy] = useState<ExportCopy | null>(null);
  const [proof, setProof] = useState<Proof | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [index, setIndex] = useState(0);
  const [zoom, setZoom] = useState(false);
  const layout = copy?.layout;

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const { signal } = controller;
    async function prepare() {
      try {
        if (!copy) {
          const file = await exportCopy(doc, path, "pdf", signal);
          if (!signal.aborted) setCopy(file);
          return;
        }
        const engine = await loadSharedPdfEngine();
        const pages = await openProof(engine, copy.blob, signal);
        if (!signal.aborted) setProof(pages);
      } catch (cause) {
        if (!signal.aborted) {
          setError(cause instanceof Error ? cause.message : "无法打开分页预览，请重试。");
        }
      }
    }
    void prepare();
    return () => controller.abort();
  }, [doc, path, open, retry, copy]);

  function reset() {
    setCopy(null);
    setProof(null);
    setIndex(0);
    setZoom(false);
    setError("");
  }

  function navigate(e: KeyboardEvent) {
    e.stopPropagation();
    if (e.metaKey || e.ctrlKey || e.altKey || !proof || e.target instanceof HTMLInputElement)
      return;
    const keys: Record<string, number> = {
      ArrowLeft: index - 1,
      PageUp: index - 1,
      ArrowRight: index + 1,
      PageDown: index + 1,
      Home: 0,
      End: proof.count - 1,
    };
    if (Object.hasOwn(keys, e.key)) {
      e.preventDefault();
      setIndex(Math.max(0, Math.min(proof.count - 1, keys[e.key])));
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          close();
          reset();
        }
      }}
    >
      <DialogContent
        className={s.dialog}
        title="分页预览"
        description={(copy ? `已保存的第 ${copy.version} 版 · ` : "") + title}
        onKeyDown={navigate}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          trigger.current?.focus();
        }}
      >
        <div className={s.paper}>
          {error ? (
            <div className={s.message} role="alert">
              {copy ? "本地预览未能打开，可直接下载此版 PDF。" : error}
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  setError("");
                  setRetry(retry + 1);
                }}
              >
                重试
              </Button>
            </div>
          ) : proof ? (
            <Page key={index} proof={proof} index={index} zoom={zoom} />
          ) : (
            <Progress text={copy ? "正在打开 PDF…" : "正在确认保存并生成 PDF…"} />
          )}
        </div>
        <div className={s.bar}>
          {proof && (
            <div className={s.pages}>
              <Button
                variant="ghost"
                size="sm"
                aria-label="上一页"
                title="上一页 (←)"
                disabled={index === 0}
                onClick={() => setIndex(index - 1)}
              >
                <ChevronLeft size={16} />
              </Button>
              <input
                key={index}
                aria-label="跳到页码"
                title="输入页码，按回车跳转"
                inputMode="numeric"
                defaultValue={index + 1}
                onFocus={(e) => e.currentTarget.select()}
                onBlur={(e) => {
                  e.currentTarget.value = String(index + 1);
                }}
                onKeyDown={(e) => {
                  if (e.key !== "Enter") return;
                  e.preventDefault();
                  const n = Number(e.currentTarget.value);
                  if (Number.isInteger(n) && n >= 1 && n <= proof.count) setIndex(n - 1);
                  e.currentTarget.blur();
                }}
              />
              <span aria-live="polite" aria-atomic="true">
                <span className={s.srOnly}>第 {index + 1} 页</span> / {proof.count} 页
              </span>
              <Button
                variant="ghost"
                size="sm"
                aria-label="下一页"
                title="下一页 (→)"
                disabled={index === proof.count - 1}
                onClick={() => setIndex(index + 1)}
              >
                <ChevronRight size={16} />
              </Button>
            </div>
          )}
          {layout && (
            <span className={s.layout}>
              {layout.paper} · {layout.size} 磅 · {layout.line_height} 倍行距 · 段后{" "}
              {layout.paragraph_gap} mm
            </span>
          )}
          <div className={s.actions}>
            {proof && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setZoom(!zoom)}
                aria-label={zoom ? "适合整页" : "放大检查"}
              >
                {zoom ? <Scan size={15} /> : <ZoomIn size={15} />}
                <span className={s.zoomLabel}>{zoom ? "适合整页" : "放大检查"}</span>
              </Button>
            )}
            <Button size="sm" disabled={!copy} onClick={() => copy && saveBlob(copy.blob, name)}>
              <Download size={15} />
              下载 PDF
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
