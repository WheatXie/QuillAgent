/** 信息栏面板：文件元信息、目录、以及文件级操作菜单 */
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { animate, motion, useMotionValue, useReducedMotion, useTransform } from "motion/react";
import {
  BookOpen,
  Ellipsis,
  FileScan,
  HardDrive,
  Layers,
  ListTree,
  Pencil,
  Search,
  Trash2,
  X,
} from "lucide-react";
import type { BlocksPayload, FileNode } from "@/api";
import { Badge } from "@/components/arc/badge/badge";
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

const RAIL_INSET = 5;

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
    <li className={styles.outlineItem}>
      <motion.button
        type="button"
        className={styles.outlineRow}
        data-active={active}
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
  const nameRef = useRef<HTMLDivElement>(null);
  const outlineRef = useRef<HTMLOListElement>(null);

  // 双端弹性目录指示条：全部走 MotionValue，滚动跟随不引发 React 重渲染
  const barTop = useMotionValue(0);
  const barBottom = useMotionValue(0);
  const barOpacity = useMotionValue(0);
  const barHeight = useTransform(() => Math.max(6, barBottom.get() - barTop.get()));

  const topAnimRef = useRef<ReturnType<typeof animate> | null>(null);
  const bottomAnimRef = useRef<ReturnType<typeof animate> | null>(null);
  const opacityAnimRef = useRef<ReturnType<typeof animate> | null>(null);
  const docIdRef = useRef<string | null>(reading?.id ?? null);
  const hasSnappedRef = useRef(false);

  const stopIndicatorAnims = useCallback(() => {
    topAnimRef.current?.stop();
    bottomAnimRef.current?.stop();
    opacityAnimRef.current?.stop();
    topAnimRef.current = null;
    bottomAnimRef.current = null;
    opacityAnimRef.current = null;
  }, []);

  /** 按当前 active DOM 节点更新指示条端点；instant 为 true 时直接落位（首次/换文档/尺寸变化） */
  const syncIndicator = useCallback(
    (instant: boolean) => {
      const list = outlineRef.current;
      const activeRow = list?.querySelector<HTMLElement>('[data-active="true"]') ?? null;

      if (!list || !activeRow || !activeKey) {
        stopIndicatorAnims();
        hasSnappedRef.current = false;
        if (instant || reduced) {
          barOpacity.jump(0);
        } else {
          opacityAnimRef.current = animate(barOpacity, 0, { duration: 0.14 });
        }
        return;
      }

      const item = activeRow.closest("li") ?? activeRow;
      const nextTop = item.offsetTop + RAIL_INSET;
      const nextBottom = Math.max(nextTop + 8, item.offsetTop + item.offsetHeight - RAIL_INSET);

      stopIndicatorAnims();

      if (instant || reduced || !hasSnappedRef.current) {
        hasSnappedRef.current = true;
        barTop.jump(nextTop);
        barBottom.jump(nextBottom);
        barOpacity.jump(1);
        return;
      }

      opacityAnimRef.current = animate(barOpacity, 1, { duration: 0.12 });

      const currTop = barTop.get();
      const currBottom = barBottom.get();
      const currCenter = (currTop + currBottom) * 0.5;
      const nextCenter = (nextTop + nextBottom) * 0.5;

      if (Math.abs(nextCenter - currCenter) < 1) {
        topAnimRef.current = animate(barTop, nextTop, { duration: 0.14, ease: [0.22, 1, 0.36, 1] });
        bottomAnimRef.current = animate(barBottom, nextBottom, {
          duration: 0.14,
          ease: [0.22, 1, 0.36, 1],
        });
        return;
      }

      const movingDown = nextCenter > currCenter;
      if (movingDown) {
        bottomAnimRef.current = animate(barBottom, nextBottom, READER_MOTION.indicatorLead);
        topAnimRef.current = animate(barTop, nextTop, READER_MOTION.indicatorTrail);
      } else {
        topAnimRef.current = animate(barTop, nextTop, READER_MOTION.indicatorLead);
        bottomAnimRef.current = animate(barBottom, nextBottom, READER_MOTION.indicatorTrail);
      }
    },
    [activeKey, barBottom, barOpacity, barTop, reduced, stopIndicatorAnims],
  );

  useLayoutEffect(() => {
    const nextDocId = reading?.id ?? null;
    const docChanged = docIdRef.current !== nextDocId;
    docIdRef.current = nextDocId;
    if (docChanged) {
      hasSnappedRef.current = false;
    }
    syncIndicator(docChanged);
    return () => stopIndicatorAnims();
  }, [reading?.id, rows, activeKey, syncIndicator, stopIndicatorAnims]);

  // 面板拖拽变宽/变窄时同步重测行高与位置，防止指示条错位
  useEffect(() => {
    const list = outlineRef.current;
    if (!list || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      syncIndicator(true);
    });
    observer.observe(list);
    return () => observer.disconnect();
  }, [syncIndicator, reading?.id, rows.length]);

  // 读到第 28 页时选中行可能落在列表视口外，看不见就不知道自己读到哪。
  // 用 nearest 而不是 center：只在真的看不见时挪最小的一段，别跟用户翻目录的动作抢
  useEffect(() => {
    if (!activeKey) return;
    const row = outlineRef.current?.querySelector('[data-active="true"]');
    row?.scrollIntoView({ block: "nearest" });
  }, [activeKey]);

  // 文件名横向溢出状态直接写 DOM 属性，仅在真实溢出方向显示边缘淡出
  const syncNameOverflow = useCallback(() => {
    const element = nameRef.current;
    if (!element) return;
    const maxScroll = element.scrollWidth - element.clientWidth;
    const overflowing = maxScroll > 1;
    element.dataset.overflow = overflowing ? "true" : "false";
    element.dataset.fadeLeft = overflowing && element.scrollLeft > 2 ? "true" : "false";
    element.dataset.fadeRight =
      overflowing && element.scrollLeft < maxScroll - 2 ? "true" : "false";
  }, []);

  useEffect(() => {
    const element = nameRef.current;
    if (!element) return;
    element.scrollLeft = 0;
    syncNameOverflow();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(syncNameOverflow);
    observer.observe(element);
    return () => observer.disconnect();
  }, [reading?.id, reading?.name, syncNameOverflow]);

  /** 名字放不下时可以直接按住左右拖，触控板横向滑也行 */
  function panName(event: ReactPointerEvent<HTMLDivElement>) {
    const element = nameRef.current;
    if (!element || element.scrollWidth <= element.clientWidth + 1) return;
    const startX = event.clientX;
    const startLeft = element.scrollLeft;
    element.setPointerCapture(event.pointerId);
    element.dataset.panning = "true";

    const move = (moveEvent: PointerEvent) => {
      element.scrollLeft = startLeft - (moveEvent.clientX - startX);
      syncNameOverflow();
    };
    const stop = () => {
      element.removeEventListener("pointermove", move);
      element.removeEventListener("pointerup", stop);
      element.removeEventListener("pointercancel", stop);
      delete element.dataset.panning;
      syncNameOverflow();
    };
    element.addEventListener("pointermove", move);
    element.addEventListener("pointerup", stop);
    element.addEventListener("pointercancel", stop);
  }

  const activeIndex = useMemo(() => {
    if (!activeKey) return -1;
    return rows.findIndex((row) => row.entry.key === activeKey);
  }, [activeKey, rows]);

  const outlineCounter =
    rows.length > 0
      ? activeIndex >= 0
        ? `${activeIndex + 1} / ${rows.length}`
        : `${rows.length} 章`
      : null;

  return (
    <div className={`card ${styles.panel}`}>
      <header className="cardHead">
        <span className="cardTitle">{reading ? "文献信息" : "项目概览"}</span>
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
          <div className={styles.headMeta}>
            <div className={styles.nameRow}>
              <div
                className={styles.nameTrack}
                ref={nameRef}
                title={reading.name}
                onPointerDown={panName}
                onScroll={syncNameOverflow}
              >
                {reading.name}
              </div>
              <span className={styles.statusWrap}>
                <Badge size="sm" tone={STATUS[reading.status].tone} dot>
                  {STATUS[reading.status].label}
                </Badge>
              </span>
            </div>

            <div className={styles.factsWell} aria-label="文献基础信息">
              <span className={styles.fact} title="文件大小">
                <HardDrive className={styles.factIcon} size={13} strokeWidth={1.7} aria-hidden />
                <span className={styles.factValue}>{formatSize(reading.size_bytes)}</span>
              </span>
              {blocks && !markdown && (
                <span className={styles.fact} title="页数">
                  <BookOpen className={styles.factIcon} size={13} strokeWidth={1.7} aria-hidden />
                  <span className={styles.factValue}>{blocks.page_count} 页</span>
                </span>
              )}
              {rows.length > 0 && (
                <span className={styles.fact} title="目录条目">
                  <ListTree className={styles.factIcon} size={13} strokeWidth={1.7} aria-hidden />
                  <span className={styles.factValue}>{rows.length} 章</span>
                </span>
              )}
              {blocks && (
                <span className={styles.fact} title={markdown ? "段落数" : "文字块数"}>
                  <Layers className={styles.factIcon} size={13} strokeWidth={1.7} aria-hidden />
                  <span className={styles.factValue}>
                    {blocks.blocks.length} {markdown ? "段" : "块"}
                  </span>
                </span>
              )}
            </div>
            <ExperimentDesk
              key={reading.id}
              file={reading}
              blocks={blocks}
              onJump={onJumpOutline}
            />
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
          </div>

          <section className={styles.outlineSection} aria-label="文献目录">
            <div className={styles.outlineHead}>
              <span className={styles.outlineHeadLabel}>目录</span>
              {outlineCounter ? (
                <span className={styles.outlineHeadMeta}>{outlineCounter}</span>
              ) : null}
            </div>

            <ScrollArea className={styles.outlineScroll} label="文献信息分区内容" fade={18}>
              {rows.length > 0 ? (
                <ol className={styles.outlineList} ref={outlineRef}>
                  <motion.span
                    className={styles.activeRailBar}
                    aria-hidden="true"
                    style={{
                      y: barTop,
                      height: barHeight,
                      opacity: barOpacity,
                    }}
                  />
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
                <p className={styles.outlineEmpty}>本文档无大纲</p>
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
          </section>
        </>
      ) : (
        summary
      )}
    </div>
  );
}
