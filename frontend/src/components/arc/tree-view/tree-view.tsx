"use client";

import { useId, useRef, useState } from "react";
import type { CSSProperties, KeyboardEvent, MouseEvent, ReactNode } from "react";
import { ChevronRight, File, Folder, FolderOpen } from "lucide-react";
import { AnimatePresence, motion, useIsPresent, useReducedMotion } from "motion/react";
import { motionTokens } from "../lib/motion-tokens";
import styles from "./tree-view.module.css";

export interface TreeNode {
  id: string;
  label: string;
  children?: TreeNode[];
  /** 显式类型：空文件夹没有子节点，靠 children 猜不出来 */
  kind?: "folder" | "file";
  icon?: ReactNode;
  /** 行右侧的附加内容，比如解析状态 */
  trailing?: ReactNode;
}

export interface TreeViewProps {
  nodes: TreeNode[];
  defaultExpandedIds?: string[];
  expandedIds?: string[];
  onExpandedChange?: (expandedIds: string[]) => void;
  onSelect?: (node: TreeNode) => void;
  /** 行内操作区：渲染在行按钮之外、同一行靠右的位置，悬停或聚焦时出现。注意：行本身是 button，操作区不能嵌进按钮里。 */
  renderActions?: (node: TreeNode) => ReactNode;
  /** 右键：坐标由调用方接管，行本身只上报事件 */
  onNodeContextMenu?: (node: TreeNode, event: MouseEvent<HTMLButtonElement>) => void;
  /** 拖拽：行可拖动，落点在另一行时上报，收尾由调用方处理 */
  onNodeDragStart?: (node: TreeNode) => void;
  onNodeDragOver?: (node: TreeNode) => void;
  onNodeDrop?: (node: TreeNode) => void;
  onNodeDragEnd?: () => void;
  /** 拖拽过程中高亮的落点行 */
  dropTargetId?: string | null;
  /** 受控选中：传了就以外部为准，fol.io 用它标出当前上传目标 */
  selectedId?: string | null;
  "aria-label"?: string;
}

type VisibleNode = {
  node: TreeNode;
  depth: number;
  parentId?: string;
  position: number;
  setSize: number;
};

/** A row is 36px plus the 2px gap above it; both collapse together, so nothing snaps when a row leaves. */
const rowHeight = 38;
const still = { duration: 0 } as const;
const fadeIn = {
  duration: motionTokens.duration.fast,
  ease: [...motionTokens.ease.enter],
} as const;
const fadeOut = {
  duration: motionTokens.duration.instant,
  ease: [...motionTokens.ease.standard],
} as const;
const blur = (px: number) => `blur(${px}px)`;

function flatten(
  nodes: TreeNode[],
  expanded: ReadonlySet<string>,
  depth = 1,
  parentId?: string,
): VisibleNode[] {
  return nodes.flatMap((node, index) => [
    { node, depth, parentId, position: index + 1, setSize: nodes.length },
    ...(node.children && expanded.has(node.id)
      ? flatten(node.children, expanded, depth + 1, node.id)
      : []),
  ]);
}

function fileTone(label: string, classNames: Record<string, string>) {
  const name = label.toLowerCase();
  if (name.endsWith(".tsx") || name.endsWith(".ts")) return classNames.typescript;
  if (name.endsWith(".css")) return classNames.stylesheet;
  if (name.endsWith(".md")) return classNames.markdown;
  if (name.endsWith(".json")) return classNames.json;
  return classNames.file;
}

/** Same markup with or without reduced motion, so the server render always hydrates cleanly; only the transition changes. */
function FolderIcon({ open, reduced }: { open: boolean; reduced: boolean }) {
  return (
    <AnimatePresence initial={false} mode="popLayout">
      <motion.span
        key={open ? "open" : "closed"}
        className={styles.folderGlyph}
        initial={
          reduced ? false : { opacity: 0, scale: 0.6, filter: blur(motionTokens.blur.subtle) }
        }
        animate={{ opacity: 1, scale: 1, filter: blur(0) }}
        exit={
          reduced
            ? { opacity: 0, transition: still }
            : {
                opacity: 0,
                scale: 0.6,
                filter: blur(motionTokens.blur.subtle),
                transition: fadeOut,
              }
        }
        transition={
          reduced ? still : { ...motionTokens.spring.snappy, opacity: fadeIn, filter: fadeIn }
        }
      >
        {open ? <FolderOpen size={16} strokeWidth={1.7} /> : <Folder size={16} strokeWidth={1.7} />}
      </motion.span>
    </AnimatePresence>
  );
}

/**
 * The selection fill glides between rows through a shared layoutId. A row that is leaving drops its fill at once: left
 * in place, it held the row's exit open, so the row stayed in the tree with pointer events off and the next click on it
 * after reopening its folder did nothing.
 */
function Selection({ layoutId, reduced }: { layoutId: string; reduced: boolean }) {
  const present = useIsPresent();
  if (!present) return null;
  return (
    <motion.span
      aria-hidden="true"
      layoutId={layoutId}
      className={styles.selection}
      transition={reduced ? still : motionTokens.spring.morph}
    />
  );
}

export function TreeView({
  nodes,
  defaultExpandedIds = [],
  expandedIds,
  onExpandedChange,
  onSelect,
  renderActions,
  onNodeContextMenu,
  onNodeDragStart,
  onNodeDragOver,
  onNodeDrop,
  onNodeDragEnd,
  dropTargetId,
  selectedId: selectedIdProp,
  "aria-label": ariaLabel = "File tree",
}: TreeViewProps) {
  const reduced = useReducedMotion() ?? false;
  const selectionLayoutId = `tree-selection-${useId()}`;
  const [internalExpanded, setInternalExpanded] = useState(() => new Set(defaultExpandedIds));
  const [focusedId, setFocusedId] = useState<string | null>(nodes[0]?.id ?? null);
  const [internalSelectedId, setInternalSelectedId] = useState<string | null>(null);
  const selectedId = selectedIdProp !== undefined ? selectedIdProp : internalSelectedId;
  /** The folder that opened last; its new children fade in one after another, then everything else stays still. */
  const [openedId, setOpenedId] = useState<string | null>(null);
  const refs = useRef(new Map<string, HTMLButtonElement>());
  const expanded = expandedIds ? new Set(expandedIds) : internalExpanded;
  const visible = flatten(nodes, expanded);
  const focusableId = visible.some(({ node }) => node.id === focusedId)
    ? focusedId
    : (visible[0]?.node.id ?? null);
  const openedIndex = visible.findIndex(({ node }) => node.id === openedId);

  function setExpanded(next: Set<string>) {
    if (!expandedIds) setInternalExpanded(next);
    onExpandedChange?.([...next]);
  }

  function toggle(node: TreeNode) {
    if (!node.children?.length) return;
    const next = new Set(expanded);
    if (next.has(node.id)) next.delete(node.id);
    else {
      next.add(node.id);
      setOpenedId(node.id);
    }
    setExpanded(next);
  }

  function focus(id: string) {
    setFocusedId(id);
    const row = refs.current.get(id);
    if (row) row.focus();
    else requestAnimationFrame(() => refs.current.get(id)?.focus());
  }

  function select(node: TreeNode) {
    setInternalSelectedId(node.id);
    onSelect?.(node);
  }

  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>, item: VisibleNode, index: number) {
    const { node } = item;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focus(visible[Math.min(index + 1, visible.length - 1)].node.id);
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      focus(visible[Math.max(index - 1, 0)].node.id);
      return;
    }
    if (event.key === "Home") {
      event.preventDefault();
      focus(visible[0].node.id);
      return;
    }
    if (event.key === "End") {
      event.preventDefault();
      focus(visible[visible.length - 1].node.id);
      return;
    }
    if (event.key === "ArrowRight" && node.children?.length) {
      event.preventDefault();
      if (!expanded.has(node.id)) toggle(node);
      else if (visible[index + 1]?.parentId === node.id) focus(visible[index + 1].node.id);
      return;
    }
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      if (node.children?.length && expanded.has(node.id)) toggle(node);
      else if (item.parentId) focus(item.parentId);
      return;
    }
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      select(node);
      if (node.children?.length) toggle(node);
    }
  }

  return (
    <div className={styles.tree} role="tree" aria-label={ariaLabel} aria-multiselectable="false">
      <AnimatePresence initial={false} mode="sync">
        {visible.map((item, index) => {
          // 文件夹的判定以 kind 为准，空文件夹没有子节点也要按文件夹画。
          const isFolder = item.node.kind
            ? item.node.kind === "folder"
            : Boolean(item.node.children?.length);
          const hasChildren = Boolean(item.node.children?.length);
          const isDropTarget = dropTargetId === item.node.id;
          const isExpanded = hasChildren && expanded.has(item.node.id);
          const isSelected = selectedId === item.node.id;
          // 本地加的行内操作区，渲染在按钮外，悬停或聚焦时才出现。
          const actions = renderActions?.(item.node);
          // Only rows that mount use this delay: the space opens in one motion and the new children follow in order.
          const delay =
            openedIndex >= 0 && index > openedIndex
              ? Math.min(index - openedIndex - 1, 7) * motionTokens.stagger.item
              : 0;
          return (
            <motion.div
              key={item.node.id}
              className={styles.row}
              layout={reduced ? false : "position"}
              initial={reduced ? false : { height: 0, opacity: 0, x: -6, overflow: "hidden" }}
              animate={{
                height: rowHeight,
                opacity: 1,
                x: 0,
                pointerEvents: "auto",
                transitionEnd: { overflow: "visible" },
                transition: reduced
                  ? still
                  : {
                      height: motionTokens.spring.smooth,
                      opacity: { ...fadeIn, delay },
                      x: { ...motionTokens.spring.smooth, delay },
                    },
              }}
              exit={
                reduced
                  ? { opacity: 0, transition: still }
                  : {
                      height: 0,
                      opacity: 0,
                      x: -4,
                      overflow: "hidden",
                      pointerEvents: "none",
                      transition: {
                        height: motionTokens.spring.smooth,
                        opacity: fadeOut,
                        x: fadeOut,
                      },
                    }
              }
              transition={reduced ? still : { layout: motionTokens.spring.smooth }}
            >
              <button
                ref={(element) => {
                  if (element) refs.current.set(item.node.id, element);
                  else refs.current.delete(item.node.id);
                }}
                type="button"
                className={styles.item}
                role="treeitem"
                aria-level={item.depth}
                aria-posinset={item.position}
                aria-setsize={item.setSize}
                aria-expanded={isFolder && hasChildren ? isExpanded : undefined}
                aria-selected={isSelected}
                tabIndex={focusableId === item.node.id ? 0 : -1}
                style={{ "--tree-depth": item.depth } as CSSProperties}
                data-drop={isDropTarget || undefined}
                draggable={Boolean(onNodeDragStart) || undefined}
                onDragStart={onNodeDragStart ? () => onNodeDragStart(item.node) : undefined}
                onDragEnd={onNodeDragEnd}
                onDragOver={
                  onNodeDragOver
                    ? (event) => {
                        event.preventDefault();
                        event.stopPropagation();
                        onNodeDragOver(item.node);
                      }
                    : undefined
                }
                onDrop={
                  onNodeDrop
                    ? (event) => {
                        event.preventDefault();
                        event.stopPropagation();
                        onNodeDrop(item.node);
                      }
                    : undefined
                }
                onContextMenu={
                  onNodeContextMenu
                    ? (event) => {
                        event.preventDefault();
                        event.stopPropagation();
                        onNodeContextMenu(item.node, event);
                      }
                    : undefined
                }
                onFocus={() => setFocusedId(item.node.id)}
                onKeyDown={(event) => onKeyDown(event, item, index)}
                onClick={() => {
                  setFocusedId(item.node.id);
                  select(item.node);
                  if (hasChildren) toggle(item.node);
                }}
              >
                {isSelected && <Selection layoutId={selectionLayoutId} reduced={reduced} />}
                {item.depth > 1 && (
                  <motion.span
                    aria-hidden="true"
                    className={styles.branch}
                    initial={reduced ? false : { opacity: 0, scaleY: 0 }}
                    animate={{ opacity: 1, scaleY: 1 }}
                    transition={
                      reduced
                        ? still
                        : {
                            duration: motionTokens.duration.standard,
                            ease: [...motionTokens.ease.enter],
                            delay,
                          }
                    }
                  />
                )}
                <motion.span
                  className={styles.disclosure}
                  aria-hidden="true"
                  initial={false}
                  animate={{ rotate: isExpanded ? 90 : 0 }}
                  transition={reduced ? still : motionTokens.spring.snappy}
                >
                  {hasChildren ? <ChevronRight size={14} strokeWidth={1.9} /> : null}
                </motion.span>
                <span
                  className={[
                    styles.icon,
                    isFolder ? styles.folder : fileTone(item.node.label, styles),
                  ].join(" ")}
                  aria-hidden="true"
                >
                  {item.node.icon ??
                    (isFolder ? (
                      <FolderIcon open={isExpanded} reduced={reduced} />
                    ) : (
                      <File size={16} strokeWidth={1.7} />
                    ))}
                </span>
                <span className={styles.label} title={item.node.label}>
                  {item.node.label}
                </span>
                {item.node.trailing ? (
                  <span className={styles.trailing}>{item.node.trailing}</span>
                ) : null}
              </button>
              {actions ? <span className={styles.actions}>{actions}</span> : null}
            </motion.div>
          );
        })}
      </AnimatePresence>
    </div>
  );
}

export default TreeView;
