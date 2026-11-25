/** 单行输入对话框：新建项目、新建文件夹、改名共用一个，替掉 window.prompt */
import { useRef, useState } from "react";
import { Button } from "@/components/arc/button/button";
import { Dialog, DialogContent } from "@/components/arc/dialog/dialog";
import { Input } from "@/components/arc/input/input";

export interface PromptRequest {
  /** 每次请求换一个 id，用作 key，输入框自然重置 */
  id: number;
  title: string;
  description?: string;
  label: string;
  initial: string;
  confirmLabel: string;
  /** 允许返回 Promise：对话框不等它，进度交给 busy 与通知栏 */
  onConfirm: (value: string) => void | Promise<void>;
}

/** 对话框本体，值只在内部流动，确认后交给调用方 */
export function PromptDialog({
  request,
  onClose,
}: {
  request: PromptRequest;
  onClose: () => void;
}) {
  const [value, setValue] = useState(request.initial);
  const input = useRef<HTMLInputElement>(null);
  const trimmed = value.trim();

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        title={request.title}
        description={request.description}
        // 打开就落在输入框，不让关闭按钮先吃掉焦点
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          input.current?.focus();
        }}
      >
        <form
          className="dialogForm"
          onSubmit={(event) => {
            event.preventDefault();
            if (!trimmed) return;
            const pending = request.onConfirm(trimmed);
            onClose();
            void pending;
          }}
        >
          <Input
            ref={input}
            label={request.label}
            value={value}
            autoFocus
            onChange={(event) => setValue(event.target.value)}
            onFocus={(event) => event.target.select()}
          />
          <div className="dialogActions">
            <Button type="button" variant="ghost" size="sm" onClick={onClose}>
              取消
            </Button>
            <Button type="submit" variant="primary" size="sm" disabled={!trimmed}>
              {request.confirmLabel}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
