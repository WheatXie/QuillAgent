import { useState } from "react";
import { Download, FileCode2, FileText, FileDown, LoaderCircle, FilePenLine } from "lucide-react";
import { failureOf } from "@/api";
import type { Content } from "./protocol";
import { saveBlob, type Working } from "./document";
import { Popup, Option } from "./Tools";
import s from "./Workbench.module.css";

export function ExportButton<T extends Content>({
  working,
  title,
}: {
  working: Working<T>;
  title: string;
}) {
  const { state, doc, path } = working;
  const [busy, setBusy] = useState(false);
  const [opened, setOpen] = useState(false);
  const [error, setError] = useState("");
  const notes = state.doc?.content.kind === "notes";
  async function download(format: "pdf" | "md" | "html") {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const saved = await doc.flush();
      if (!saved) return;
      const response = await fetch(path + (notes ? "/pdf" : "/export/" + format), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: saved.version }),
      });
      if (!response.ok) throw await failureOf(response);
      saveBlob(
        await response.blob(),
        title.replace(/\.pdf$/i, "") + (notes ? " · 批注." : " · 编辑稿.") + format,
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "导出失败，请重试");
      setOpen(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Popup
      trigger={busy ? <LoaderCircle className={s.spin} /> : <Download />}
      label={busy ? "正在导出" : "导出副本"}
      align="end"
      open={opened}
      disabled={!state.doc || busy}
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
        {notes ? "保留原件，批注随副本打开。" : "使用最近保存的稿件。公式保留源码。"}
      </small>
    </Popup>
  );
}
