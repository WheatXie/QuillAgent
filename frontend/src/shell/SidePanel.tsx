/** 文献侧栏正文：项目切换在标题栏，文件树在正文；改名、删除、移动不占正面位置，当前阅读论文始终有标记 */
import { useRef, useState } from "react";
import {
  Check,
  Ellipsis,
  Eye,
  FileText,
  FolderOpen,
  FolderPlus,
  ListOrdered,
  Pencil,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import type { DirNode, FileNode, Project, Tree } from "@/api";
import { Button } from "@/components/arc/button/button";
import { ContextMenu, type ContextMenuItem } from "@/components/arc/context-menu/context-menu";
import { DropdownMenu, type DropdownItem } from "@/components/arc/dropdown-menu/dropdown-menu";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import { ScrollArea } from "@/components/arc/scroll-area/scroll-area";
import { TreeView, type TreeNode } from "@/components/arc/tree-view/tree-view";
import { IconAction } from "./IconAction";
import { SOURCE_ACCEPT } from "./markdownSource";

export interface SidePanelProps {
  projects: Project[];
  project: Project | null;
  tree: Tree;
  nodes: TreeNode[];
  /** 当前正在阅读的文献 ID，确保跨引用跳转或切回文件栏时高亮始终对齐 */
  readingId: string | null;
  expanded: string[];
  uploadDir: string | null;
  busy: boolean;
  onExpandedChange: (ids: string[]) => void;
  onPickFolder: (dirId: string | null) => void;
  onOpenFile: (file: FileNode) => void;
  onSwitchProject: (project: Project) => void;
  onCreateProject: () => void;
  onCreateDir: () => void;
  onRenameDir: (dir: DirNode) => void;
  onRemoveDir: (dir: DirNode) => void;
  onPapers: (trigger: Element | null) => void;
  onQueue: (trigger: Element | null) => void;
  onUpload: (files: File[], dirId: string | null) => void;
  onMove: (file: FileNode, dirId: string | null) => void;
  onRefresh: () => void;
  onRename: (file: FileNode) => void;
  onRemove: (file: FileNode) => void;
}

/** 右键菜单只是坐标加当次要显示的项目 */
interface MenuState {
  x: number;
  y: number;
  items: ContextMenuItem[];
}

/** 文献面板正文，状态都在上层，挂在公共左栏卡片的 .shelfPanes 内 */
export function SidePanel(props: SidePanelProps) {
  const { projects, project, tree, nodes, readingId, expanded, uploadDir, busy } = props;
  const reduced = useReducedMotion() ?? false;
  const more = useRef<HTMLSpanElement>(null);
  const menuTrigger = () => more.current?.querySelector("button") ?? null;
  const fileInput = useRef<HTMLInputElement>(null);
  const [menu, setMenu] = useState<MenuState | null>(null);
  // 只在本地面板里存在的拖拽状态：拖的是谁、当前压住哪一行、是否压在根空白区
  const [dragging, setDragging] = useState<string | null>(null);
  const [overId, setOverId] = useState<string | null>(null);
  const [overRoot, setOverRoot] = useState(false);

  const targetDir = uploadDir
    ? (tree.dirs.find((dir) => dir.id === uploadDir)?.name ?? null)
    : null;
  const dragFileId = dragging?.startsWith("file:") ? dragging.slice(5) : null;
  const dragFile = dragFileId ? (tree.files.find((item) => item.id === dragFileId) ?? null) : null;
  const selectedTreeId = readingId ? `file:${readingId}` : null;

  const projectItems: DropdownItem[] = [
    ...projects.map<DropdownItem>((item) => ({
      label: item.name,
      icon: item.id === project?.id ? <Check size={14} /> : undefined,
      onSelect: () => props.onSwitchProject(item),
    })),
    {
      label: "新建项目",
      icon: <FolderPlus size={14} />,
      separatorBefore: projects.length > 0,
      onSelect: props.onCreateProject,
    },
  ];

  const fileItems = (file: FileNode): ContextMenuItem[] => [
    { id: "open", label: "打开", icon: <Eye size={14} />, onSelect: () => props.onOpenFile(file) },
    {
      id: "rename",
      label: "重命名",
      icon: <Pencil size={14} />,
      onSelect: () => props.onRename(file),
    },
    {
      id: "remove",
      label: "删除",
      icon: <Trash2 size={14} />,
      destructive: true,
      onSelect: () => props.onRemove(file),
    },
  ];

  const dirItems = (dir: DirNode): ContextMenuItem[] => [
    {
      id: "upload",
      label: "上传到此文件夹",
      icon: <Upload size={14} />,
      onSelect: () => {
        props.onPickFolder(dir.id);
        fileInput.current?.click();
      },
    },
    {
      id: "rename",
      label: "重命名",
      icon: <Pencil size={14} />,
      onSelect: () => props.onRenameDir(dir),
    },
    {
      id: "remove",
      label: "删除",
      icon: <Trash2 size={14} />,
      destructive: true,
      onSelect: () => props.onRemoveDir(dir),
    },
  ];

  const blankItems: ContextMenuItem[] = [
    {
      id: "new-dir",
      label: "新建文件夹",
      icon: <FolderPlus size={14} />,
      onSelect: props.onCreateDir,
    },
    {
      id: "upload",
      label: "上传 PDF 或 Markdown",
      icon: <Upload size={14} />,
      onSelect: () => fileInput.current?.click(),
    },
    { id: "refresh", label: "刷新", icon: <RefreshCw size={14} />, onSelect: props.onRefresh },
  ];

  function clearDrag() {
    setDragging(null);
    setOverId(null);
    setOverRoot(false);
  }

  /** 落到某一行上：文件进文件夹，文件夹之间暂不搬动 */
  function dropOn(node: TreeNode) {
    const file = dragFile;
    clearDrag();
    if (!file) return;
    if (node.id.startsWith("dir:")) props.onMove(file, node.id.slice(4));
  }

  /** 落在空白处就是回到项目根目录，已经在根上的不用动 */
  function dropOnRoot() {
    const file = dragFile;
    clearDrag();
    if (file && file.dir_id) props.onMove(file, null);
  }

  return (
    <>
      <section className="shelfMain" aria-label="文献列表">
        <header className="cardHead">
          <DropdownMenu
            appearance="ghost"
            align="start"
            label={project ? project.name : "选择项目"}
            icon={
              <span className="projectMark" aria-hidden="true">
                {(project?.name ?? "未").slice(0, 1).toUpperCase()}
              </span>
            }
            items={projectItems}
          />

          <div className="headActions">
            <span className="headUpload">
              <IconAction
                label={targetDir ? `上传到「${targetDir}」` : "上传 PDF 或 Markdown"}
                onClick={() => fileInput.current?.click()}
                disabled={!project || busy}
              >
                <Upload size={15} strokeWidth={1.8} />
              </IconAction>
            </span>
            <span className="headSecondary">
              <IconAction label="新建文件夹" onClick={props.onCreateDir} disabled={!project}>
                <FolderPlus size={15} strokeWidth={1.8} />
              </IconAction>
              <IconAction label="刷新" onClick={props.onRefresh} disabled={!project}>
                <RefreshCw size={15} strokeWidth={1.8} />
              </IconAction>
            </span>
            {/* 常规窄栏收起低频新建与刷新、保留直达上传；极窄时统一收进更多菜单，优先保住项目名 */}
            <span className="headOverflow" ref={more}>
              <DropdownMenu
                appearance="icon"
                label="更多操作"
                icon={<Ellipsis size={15} strokeWidth={1.8} />}
                items={[
                  {
                    label: targetDir ? `上传到「${targetDir}」` : "上传 PDF 或 Markdown",
                    icon: <Upload size={15} strokeWidth={1.8} />,
                    onSelect: () => fileInput.current?.click(),
                    disabled: !project || busy,
                  },
                  {
                    label: "检索 arXiv",
                    icon: <Search size={15} strokeWidth={1.8} />,
                    onSelect: () => props.onPapers(menuTrigger()),
                    disabled: !project,
                  },
                  {
                    label: "解析队列",
                    icon: <ListOrdered size={15} strokeWidth={1.8} />,
                    onSelect: () => props.onQueue(menuTrigger()),
                    disabled: !project,
                  },
                  {
                    label: "新建文件夹",
                    separatorBefore: true,
                    icon: <FolderPlus size={15} strokeWidth={1.8} />,
                    onSelect: props.onCreateDir,
                    disabled: !project,
                  },
                  {
                    label: "刷新",
                    icon: <RefreshCw size={15} strokeWidth={1.8} />,
                    onSelect: props.onRefresh,
                    disabled: !project,
                  },
                ]}
              />
            </span>
          </div>
        </header>

        {/* 指定上传目标文件夹时，在标题栏下展开独立窄条，不挤占项目标题 */}
        <AnimatePresence initial={false}>
          {targetDir && (
            <motion.div
              key="upload-target"
              className="uploadBannerWrap"
              initial={reduced ? { opacity: 0 } : { height: 0, opacity: 0 }}
              animate={{ height: "auto", opacity: 1 }}
              exit={reduced ? { opacity: 0 } : { height: 0, opacity: 0 }}
              transition={reduced ? { duration: 0 } : { duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
            >
              <div className="uploadBanner">
                <Upload size={12} strokeWidth={1.9} className="uploadBannerIcon" aria-hidden />
                <span className="uploadBannerText" title={`上传到「${targetDir}」`}>
                  上传至 {targetDir}
                </span>
                <button
                  type="button"
                  className="uploadBannerClear"
                  aria-label="恢复上传到项目根目录"
                  title="恢复上传到项目根目录"
                  onClick={() => props.onPickFolder(null)}
                >
                  <X size={12} strokeWidth={2.1} aria-hidden="true" />
                </button>
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        <ScrollArea className="cardBody" label="文件树" fade={20}>
          <div
            className="treeSurface"
            data-drop-root={overRoot && Boolean(dragFile?.dir_id) ? "true" : undefined}
            onContextMenu={(event) => {
              if (!project) return;
              event.preventDefault();
              setMenu({ x: event.clientX, y: event.clientY, items: blankItems });
            }}
            onDragOver={(event) => {
              if (!dragging) return;
              event.preventDefault();
              setOverId(null);
              if (dragFile?.dir_id) setOverRoot(true);
            }}
            onDragLeave={(event) => {
              if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
              setOverRoot(false);
            }}
            onDrop={(event) => {
              event.preventDefault();
              dropOnRoot();
            }}
          >
            {nodes.length > 0 ? (
              <>
                <TreeView
                  nodes={nodes}
                  selectedId={selectedTreeId}
                  expandedIds={expanded}
                  dropTargetId={overId}
                  onExpandedChange={props.onExpandedChange}
                  onSelect={(node) => {
                    if (node.id.startsWith("dir:")) {
                      // 打开文件夹含义就是展开，不承担「上传去哪」的语义
                      const open = expanded.includes(node.id);
                      props.onExpandedChange(
                        open ? expanded.filter((id) => id !== node.id) : [...expanded, node.id],
                      );
                      return;
                    }
                    const file = tree.files.find((item) => item.id === node.id.slice(5));
                    if (file) props.onOpenFile(file);
                  }}
                  onNodeContextMenu={(node, event) => {
                    if (node.id.startsWith("file:")) {
                      const file = tree.files.find((item) => item.id === node.id.slice(5));
                      if (file)
                        setMenu({ x: event.clientX, y: event.clientY, items: fileItems(file) });
                      return;
                    }
                    const dir = tree.dirs.find((item) => item.id === node.id.slice(4));
                    if (dir) setMenu({ x: event.clientX, y: event.clientY, items: dirItems(dir) });
                  }}
                  onNodeDragStart={(node) => {
                    if (!node.id.startsWith("file:")) return;
                    setDragging(node.id);
                    setMenu(null);
                  }}
                  onNodeDragOver={(node) => {
                    if (!dragging) return;
                    if (node.id.startsWith("dir:")) {
                      setOverId(node.id);
                      setOverRoot(false);
                    } else {
                      setOverId(null);
                    }
                  }}
                  onNodeDrop={dropOn}
                  onNodeDragEnd={clearDrag}
                  renderActions={(node) => {
                    if (node.id.startsWith("file:")) {
                      const file = tree.files.find((item) => item.id === node.id.slice(5));
                      if (!file) return null;
                      return (
                        <DropdownMenu
                          appearance="icon"
                          label="文件操作"
                          icon={<Ellipsis size={15} strokeWidth={1.9} />}
                          items={[
                            {
                              label: "重命名",
                              icon: <Pencil size={14} />,
                              onSelect: () => props.onRename(file),
                            },
                            {
                              label: "删除",
                              icon: <Trash2 size={14} />,
                              destructive: true,
                              separatorBefore: true,
                              onSelect: () => props.onRemove(file),
                            },
                          ]}
                        />
                      );
                    }
                    const dir = tree.dirs.find((item) => item.id === node.id.slice(4));
                    if (!dir) return null;
                    return (
                      <DropdownMenu
                        appearance="icon"
                        label="文件夹操作"
                        icon={<Ellipsis size={15} strokeWidth={1.9} />}
                        items={[
                          {
                            label: "上传到此文件夹",
                            icon: <Upload size={14} />,
                            onSelect: () => {
                              props.onPickFolder(dir.id);
                              fileInput.current?.click();
                            },
                          },
                          {
                            label: "重命名",
                            icon: <Pencil size={14} />,
                            onSelect: () => props.onRenameDir(dir),
                          },
                          {
                            label: "删除",
                            icon: <Trash2 size={14} />,
                            destructive: true,
                            separatorBefore: true,
                            onSelect: () => props.onRemoveDir(dir),
                          },
                        ]}
                      />
                    );
                  }}
                  aria-label="文件树"
                />
                {overRoot && dragFile?.dir_id && (
                  <div className="treeDropRootHint" aria-live="polite">
                    松开移回项目根目录
                  </div>
                )}
              </>
            ) : project ? (
              <div className="shelfEmptyWrap">
                <EmptyState
                  icon={<FileText size={20} strokeWidth={1.7} />}
                  title="还没有文献"
                  description="上传 PDF 或 Markdown，即可阅读原文、查看目录并提问。"
                  action={
                    <>
                      <Button
                        variant="primary"
                        size="sm"
                        disabled={busy}
                        onClick={() => fileInput.current?.click()}
                      >
                        上传文献
                      </Button>
                      <Button variant="secondary" size="sm" onClick={props.onCreateDir}>
                        新建文件夹
                      </Button>
                    </>
                  }
                />
              </div>
            ) : (
              <div className="shelfEmptyWrap">
                <EmptyState
                  icon={<FolderOpen size={20} strokeWidth={1.7} />}
                  title="未选择项目"
                  description="新建一个研究项目，开始整理文献与对话。"
                  action={
                    <Button
                      variant="primary"
                      size="sm"
                      disabled={busy}
                      onClick={props.onCreateProject}
                    >
                      新建项目
                    </Button>
                  }
                />
              </div>
            )}
          </div>
        </ScrollArea>
      </section>

      <input
        ref={fileInput}
        type="file"
        accept={SOURCE_ACCEPT}
        multiple
        hidden
        onChange={(event) => {
          if (event.target.files?.length) props.onUpload(Array.from(event.target.files), uploadDir);
          event.target.value = "";
        }}
      />

      <ContextMenu
        anchor={menu ? { x: menu.x, y: menu.y } : null}
        items={menu?.items ?? []}
        label="文件操作菜单"
        onClose={() => setMenu(null)}
      />
    </>
  );
}
