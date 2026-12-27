import { useRef, useState } from "react";
import {
  Download,
  FileSearch,
  FileCode2,
  FileText,
  FileDown,
  LoaderCircle,
  FilePenLine,
} from "lucide-react";
import { exportCopy, type ExportFormat } from "./proof";
import { ProofDialog } from "./ProofDialog";
import type { Content } from "./protocol";
import { saveBlob, type Working } from "./document";
import { Popup, Option } from "./Tools";
import s from "./Workbench.module.css";

export function ExportButton<T extends Content>({
  working,
  title,
  disabled = false,
}: {
  working: Working<T>;
  title: string;
  disabled?: boolean;
}) {
  const { state, doc, path } = working;
  const [busy, setBusy] = useState(false);
  const [opened, setOpen] = useState(false);
  const [error, setError] = useState("");
  const notes = state.doc?.content.kind === "notes";
  const trigger = useRef<HTMLButtonElement>(null);
  const [preview, setPreview] = useState(false);
  const stem = title.replace(/\.pdf$/i, "");
  const name = stem + (notes ? " · 批注." : " · 编辑稿.");
  async function download(format: ExportFormat) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const copy = await exportCopy(doc, path, format);
      saveBlob(copy.blob, name + format);
    } catch (e) {
      setError(e instanceof Error ? e.message : "导出失败，请重试");
      setOpen(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Popup
        triggerRef={trigger}
        trigger={busy ? <LoaderCircle className={s.spin} /> : <Download />}
        label={busy ? "正在导出" : "导出副本"}
        align="end"
        open={opened}
        disabled={!state.doc || busy || disabled}
        onOpenChange={setOpen}
      >
        {error && (
          <p role="alert" className={s.error}>
            {error}
          </p>
        )}
        {notes ? (
          <Option onClick={() => void download("pdf")}>
            <FilePenLine />
            带批注的 PDF
          </Option>
        ) : (
          <>
            <Option
              onClick={() => {
                setError("");
                setPreview(true);
              }}
            >
              <FileSearch />
              分页预览
            </Option>
            <Option onClick={() => void download("pdf")}>
              <FileDown />
              排版 PDF
            </Option>
            <Option onClick={() => void download("html")}>
              <FileCode2 />
              独立 HTML
            </Option>
            <Option onClick={() => void download("md")}>
              <FileText />
              Markdown
            </Option>
          </>
        )}
        <small className={s.exportNote}>
          {notes ? "保留原件，批注随副本打开。" : "预览和导出前会先保存修改。公式保留源码。"}
        </small>
      </Popup>
      {!notes && (
        <ProofDialog
          key={path}
          working={working}
          title={stem}
          name={name + "pdf"}
          open={preview}
          close={() => setPreview(false)}
          trigger={trigger}
        />
      )}
    </>
  );
}
