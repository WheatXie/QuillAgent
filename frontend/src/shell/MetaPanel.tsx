/** 阅读区目录浮层。章节优先，统计按需展开。 */
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { motion, useReducedMotion } from "motion/react";
import { ChevronDown, Ellipsis, FileScan, Pencil, Search, Trash2, X } from "lucide-react";
import type { BlocksPayload, FileNode } from "@/api";
import { Badge } from "@/components/arc/badge/badge";
import { Button } from "@/components/arc/button/button";
import { DropdownMenu } from "@/components/arc/dropdown-menu/dropdown-menu";
import { ScrollArea } from "@/components/arc/scroll-area/scroll-area";
import { ExperimentDesk } from "@/experiments/ExperimentDesk";
import { IconAction } from "./IconAction";
import { formatSize } from "./model";
import { isMarkdown } from "./markdownSource";
import type { OutlineEntry, OutlineRow } from "./outline";
import { READER_MOTION, usePressFeedback } from "./readerMotion";
import { STATUS } from "./status";
import styles from "./MetaPanel.module.css";

export interface MetaPanelProps {
  onClose: () => void;
  summary: React.ReactNode;
  reading: FileNode | null;
  blocks: BlocksPayload | null;
  outlineFailed: boolean;
  onReloadOutline: () => void;
  /** 目录树拍平后的行，带缩进层级 */
  rows: readonly OutlineRow[];
  /** 目录里当前所在章节的 key */
  activeKey: string | null;
  onRename: (file: FileNode) => void;
  onRemove: (file: FileNode) => void;
  repair: { id: string; kind: "parse" | "index" } | null;
  onRepair: (file: FileNode, kind: "parse" | "index") => void;
  /** 点目录条目跳到该章节所在位置，书签条目没有坐标时退到页顶 */
  onJumpOutline: (entry: OutlineEntry) => void;
}

function OutlineItem({
  entry,
  depth,
  active,
  onJump,
}: {
  entry: OutlineEntry;
  depth: number;
  active: boolean;
  onJump: (entry: OutlineEntry) => void;
}) {
  const reduced = useReducedMotion();
  const [pressed, pressHandlers] = usePressFeedback(false);
  // 限制极端深层书签在极窄栏里的缩进上限，保留足够标题宽度
  const clampedDepth = Math.min(depth, 4);

  return (
    <li>
      <motion.button
        type="button"
        className={styles.outlineRow}
        data-depth={clampedDepth}
        aria-current={active ? "true" : undefined}
        style={{ "--depth": clampedDepth } as CSSProperties}
        title={`跳到第 ${entry.paragraph ? entry.paragraph + " 段" : entry.page + " 页"} · ${entry.title}`}
        animate={{ scale: reduced ? 1 : pressed ? 0.985 : 1 }}
        transition={READER_MOTION.press}
        onClick={() => onJump(entry)}
        {...pressHandlers}
      >
        <span className={styles.outlineTitle}>{entry.title}</span>
        <span className={styles.outlinePage}>
          {entry.paragraph ? `§ ${entry.paragraph}` : entry.page}
        </span>
      </motion.button>
    </li>
  );
}

/** 正常阅读时收起。索引暂停不妨碍翻页，给出能单独修复的入口。 */
function recovery(file: FileNode, pending?: "parse" | "index") {
  if (pending === "parse") return { text: "正在提交解析任务" };
  if (file.status === "failed" || file.status === "stale") {
    if (file.error === "无文字层")
      return { text: "这份 PDF 没有文字层。可在原页上批注，或在编辑稿中给页面图片补充文字。" };
    return {
      text: file.error.includes("中断") ? "上次解析中断" : "正文尚未解析",
      action: "parse" as const,
      label: "重新解析",
    };
  }
  if (file.status !== "ready") return null;
  if (pending || file.index_status === "indexing") return { text: "原文可读，正在建立检索索引" };
  if (file.index_status === "failed" || file.index_status === "pending")
    return {
      text: "原文可读，检索索引未就绪",
      action: "index" as const,
      label: file.index_status === "failed" ? "重建索引" : "建立索引",
    };
  if (file.error.startsWith("结构补充失败"))
    return { text: "正文可读，公式和表格未补齐", action: "parse" as const, label: "重新补充" };
  return null;
}

export function MetaPanel({
  onClose,
  summary,
  reading,
  blocks,
  outlineFailed,
  onReloadOutline,
  rows,
  activeKey,
  onRename,
  onRemove,
  repair,
  onRepair,
  onJumpOutline,
}: MetaPanelProps) {
  const reduced = useReducedMotion();
  const issue = reading && recovery(reading, repair?.id === reading.id ? repair.kind : undefined);
  const markdown = reading && isMarkdown(reading.name);
  const canParse = reading && ["ready", "failed", "stale"].includes(reading.status);
  const [showInfo, setShowInfo] = useState(false);
  const outlineRef = useRef<HTMLOListElement>(null);

  // 只在打开时聚焦，异步解析和滚动跟随不会抢走菜单或修复按钮的焦点。
  useLayoutEffect(() => {
    const list = outlineRef.current;
    const target =
      list?.querySelector<HTMLButtonElement>("button[aria-current]") ??
      list?.querySelector("button");
    target?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    outlineRef.current?.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
  }, [activeKey]);

  const activeIndex = rows.findIndex((row) => row.entry.key === activeKey);
  const outlineCounter =
    rows.length > 0
      ? activeIndex >= 0
        ? `${activeIndex + 1} / ${rows.length}`
        : `${rows.length} 章`
      : null;

  return (
    <div className={`card ${styles.panel}`}>
      <header className="cardHead">
        <span className="cardTitle">{reading ? "目录" : "项目概览"}</span>
        {reading && outlineCounter && <span className={styles.counter}>{outlineCounter}</span>}
        <div className="headActions">
          {reading && (
            <DropdownMenu
              appearance="icon"
              label="当前文献操作"
              icon={<Ellipsis size={15} strokeWidth={1.9} />}
              items={[
                { label: "改名", icon: <Pencil size={14} />, onSelect: () => onRename(reading) },
                {
                  label:
                    !markdown && reading.status === "ready" && blocks
                      ? "补充公式与表格"
                      : "重新解析",
                  icon: <FileScan size={14} />,
                  disabled: !canParse || !!repair,
                  onSelect: () => onRepair(reading, "parse"),
                },
                {
                  label: "重建检索索引",
                  icon: <Search size={14} />,
                  disabled:
                    reading.status !== "ready" || reading.index_status === "indexing" || !!repair,
                  onSelect: () => onRepair(reading, "index"),
                },
                {
                  label: "删除",
                  icon: <Trash2 size={14} />,
                  destructive: true,
                  separatorBefore: true,
                  onSelect: () => onRemove(reading),
                },
              ]}
            />
          )}
          <IconAction label={reading ? "关闭目录与文献信息" : "关闭项目概览"} onClick={onClose}>
            <X size={15} />
          </IconAction>
        </div>
      </header>

      {reading ? (
        <>
          <ScrollArea className={styles.outlineScroll} label="文献目录" fade={8}>
            {rows.length > 0 ? (
              <ol className={styles.outlineList} ref={outlineRef}>
                {rows.map(({ entry, depth }) => (
                  <OutlineItem
                    key={entry.key}
                    entry={entry}
                    depth={depth}
                    active={entry.key === activeKey}
                    onJump={onJumpOutline}
                  />
                ))}
              </ol>
            ) : blocks ? (
              <p className={styles.outlineEmpty}>本文档没有目录</p>
            ) : outlineFailed ? (
              <div className={styles.recovery} role="status">
                <span>目录暂时没加载出来</span>
                <button type="button" onClick={onReloadOutline}>
                  重新加载
                </button>
              </div>
            ) : reading.status === "failed" || reading.status === "stale" ? (
              <p className={styles.outlineEmpty} data-tone="danger">
                暂无可用目录
              </p>
            ) : (
              <p className={styles.outlineEmpty}>
                <span className={styles.parsingPulse} aria-hidden="true" />
                正在解析目录…
              </p>
            )}
          </ScrollArea>
          {issue && (
            <motion.div
              className={styles.recovery}
              role="status"
              key={issue.text}
              initial={reduced ? false : { opacity: 0, y: -3 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.18, ease: "easeOut" }}
            >
              <span>{issue.text}</span>
              {issue.action && (
                <motion.button
                  type="button"
                  disabled={!!repair}
                  onClick={() => issue.action && onRepair(reading, issue.action)}
                  whileTap={reduced ? undefined : { scale: 0.95 }}
                >
                  {issue.label}
                </motion.button>
              )}
            </motion.div>
          )}
          <footer className={styles.footer}>
            <Button
              size="sm"
              variant="ghost"
              aria-expanded={showInfo}
              onClick={() => setShowInfo(!showInfo)}
            >
              文献信息
              <ChevronDown className={styles.chevron} size={14} aria-hidden />
            </Button>
            <Badge size="sm" tone={STATUS[reading.status].tone} dot>
              {STATUS[reading.status].label}
            </Badge>
            <ExperimentDesk
              key={reading.id}
              file={reading}
              blocks={blocks}
              onJump={onJumpOutline}
            />
            {showInfo && (
              <div className={styles.info}>
                <div>{reading.name}</div>
                <div className={styles.facts}>
                  <span>{formatSize(reading.size_bytes)}</span>
                  {blocks && !markdown && <span>{blocks.page_count} 页</span>}
                  {rows.length > 0 && <span>{rows.length} 章</span>}
                  {blocks && (
                    <span>
                      {blocks.blocks.length} {markdown ? "段" : "块"}
                    </span>
                  )}
                </div>
              </div>
            )}
          </footer>
        </>
      ) : (
        summary
      )}
    </div>
  );
}
