/** 侧栏面板：图标列在左缘，项目切换在标题栏，文件树在正文；改名、删除、移动都不占正面位置 */
import { useRef, useState } from "react";
import {
  Check,
  Ellipsis,
  Eye,
  FolderPlus,
  MessageSquare,
  Pencil,
  RefreshCw,
  SquarePen,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import type { DirNode, FileNode, Project, Session, Tree } from "@/api";
import { ContextMenu, type ContextMenuItem } from "@/components/arc/context-menu/context-menu";
import { DropdownMenu, type DropdownItem } from "@/components/arc/dropdown-menu/dropdown-menu";
import { EmptyState } from "@/components/arc/empty-state/empty-state";
import { ScrollArea } from "@/components/arc/scroll-area/scroll-area";
import { TreeView, type TreeNode } from "@/components/arc/tree-view/tree-view";
import { ShelfRail } from "./ActivityRail";
import { IconAction } from "./IconAction";
import type { Shelf } from "./model";
import { formatSessionTime } from "./useSessions";

export interface SidePanelProps {
  shelf: Shelf;
  projects: Project[];
  project: Project | null;
  tree: Tree;
  nodes: TreeNode[];
  expanded: string[];
  uploadDir: string | null;
  busy: boolean;
  sessions: Session[];
  selectedSessionId: string | null;
  sessionLoading: boolean;
  sessionCreating: boolean;
  settingsOpen: boolean;
  onShelfChange: (shelf: Shelf) => void;
  onOpenSettings: () => void;
  onExpandedChange: (ids: string[]) => void;
  onPickFolder: (dirId: string | null) => void;
  onOpenFile: (file: FileNode) => void;
  onSwitchProject: (project: Project) => void;
  onCreateProject: () => void;
  onCreateDir: () => void;
  onRenameDir: (dir: DirNode) => void;
  onRemoveDir: (dir: DirNode) => void;
  onUpload: (file: File, dirId: string | null) => void;
  onMove: (file: FileNode, dirId: string | null) => void;
  onRefresh: () => void;
  onRename: (file: FileNode) => void;
  onRemove: (file: FileNode) => void;
  onSelectSession: (sessionId: string) => void;
  onCreateSession: () => void;
}

/** 右键菜单只是坐标加当次要显示的项目 */
interface MenuState {
  x: number;
  y: number;
  items: ContextMenuItem[];
}

/** 侧栏本体，状态都在上层，这里只负责摆位置 */
export function SidePanel(props: SidePanelProps) {
  const { shelf, projects, project, tree, nodes, expanded, uploadDir, busy } = props;
  const fileInput = useRef<HTMLInputElement>(null);
  const [menu, setMenu] = useState<MenuState | null>(null);
  // 只在本地面板里存在的拖拽状态：拖的是谁、当前压住哪一行
  const [dragging, setDragging] = useState<string | null>(null);
  const [overId, setOverId] = useState<string | null>(null);

  const targetDir = uploadDir
    ? (tree.dirs.find((dir) => dir.id === uploadDir)?.name ?? null)
    : null;
  const dragFileId = dragging?.startsWith("file:") ? dragging.slice(5) : null;

  const projectItems: DropdownItem[] = [
    ...projects.map<DropdownItem>((item) => ({
      label: item.name,
      icon: item.id === project?.id ? <Check size={14} /> : undefined,
      onSelect: () => props.onSwitchProject(item),
    })),
    {
      label: "新建项目",
      icon: <FolderPlus size={14} />,
      separatorBefore: true,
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
      label: "上传到这里",
      icon: <Upload size={14} />,
      onSelect: () => {
        props.onPickFolder(dir.id);
        fileInput.current?.click();
      },
    },
    {
      id: "rename",
      label: "重命名文件夹",
      icon: <Pencil size={14} />,
      onSelect: () => props.onRenameDir(dir),
    },
    {
      id: "remove",
      label: "删除文件夹",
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
      label: "上传 PDF",
      icon: <Upload size={14} />,
      onSelect: () => fileInput.current?.click(),
    },
    { id: "refresh", label: "刷新", icon: <RefreshCw size={14} />, onSelect: props.onRefresh },
  ];

  /** 落到某一行上：文件进文件夹，文件夹之间暂不搬动 */
  function dropOn(node: TreeNode) {
    setDragging(null);
    setOverId(null);
    if (!dragFileId) return;
    const file = tree.files.find((item) => item.id === dragFileId);
    if (!file) return;
    if (node.id.startsWith("dir:")) props.onMove(file, node.id.slice(4));
  }

  /** 落在空白处就是回到项目根目录，已经在根上的不用动 */
  function dropOnRoot() {
    setDragging(null);
    setOverId(null);
    if (!dragFileId) return;
    const file = tree.files.find((item) => item.id === dragFileId);
    if (file && file.dir_id) props.onMove(file, null);
  }

  return (
    <aside className="card shelfCard" aria-label="文件与会话">
      <ShelfRail
        shelf={shelf}
        onChange={props.onShelfChange}
        settingsOpen={props.settingsOpen}
        onOpenSettings={props.onOpenSettings}
      />

      <div className="shelfMain">
        <header className="cardHead" data-target={targetDir ? "true" : undefined}>
          {shelf === "sessions" ? (
            <>
              <span className="cardTitle">会话</span>
              <div className="headActions">
                <IconAction
                  label="新建会话"
                  onClick={props.onCreateSession}
                  disabled={!project || props.sessionCreating}
                >
                  <SquarePen size={15} strokeWidth={1.8} />
                </IconAction>
              </div>
            </>
          ) : (
            <>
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
              {/* 只有从菜单里明确点过「上传到这里」才出现，点文件夹本身不再改上传目标 */}
              {targetDir && (
                <button
                  type="button"
                  className="uploadTarget"
                  title={`上传到「${targetDir}」，点击改回项目根目录`}
                  onClick={() => props.onPickFolder(null)}
                >
                  <Upload size={11} strokeWidth={1.9} aria-hidden="true" />
                  <span className="uploadTargetName">{targetDir}</span>
                  <X size={11} strokeWidth={2.2} aria-hidden="true" className="uploadTargetX" />
                </button>
              )}
              <div className="headActions">
                <IconAction
                  label={targetDir ? `上传 PDF 到「${targetDir}」` : "上传 PDF 到项目根目录"}
                  onClick={() => fileInput.current?.click()}
                  disabled={!project || busy}
                >
                  <Upload size={15} strokeWidth={1.8} />
                </IconAction>
                <IconAction label="新建文件夹" onClick={props.onCreateDir} disabled={!project}>
                  <FolderPlus size={15} strokeWidth={1.8} />
                </IconAction>
                <IconAction label="刷新" onClick={props.onRefresh} disabled={!project}>
                  <RefreshCw size={15} strokeWidth={1.8} />
                </IconAction>
              </div>
            </>
          )}
        </header>

        {shelf === "files" ? (
          <ScrollArea className="cardBody" label="文件树" fade={20}>
            <div
              className="treeSurface"
              onContextMenu={(event) => {
                event.preventDefault();
                setMenu({ x: event.clientX, y: event.clientY, items: blankItems });
              }}
              onDragOver={(event) => {
                if (dragging) event.preventDefault();
              }}
              onDrop={(event) => {
                event.preventDefault();
                dropOnRoot();
              }}
            >
              {nodes.length > 0 ? (
                <TreeView
                  nodes={nodes}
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
                    setDragging(node.id);
                    setMenu(null);
                  }}
                  onNodeDragOver={(node) => {
                    if (!dragging || !node.id.startsWith("dir:")) return;
                    setOverId(node.id);
                  }}
                  onNodeDrop={dropOn}
                  onNodeDragEnd={() => {
                    setDragging(null);
                    setOverId(null);
                  }}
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
                              label: "改名",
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
              ) : (
                <EmptyState
                  title={project ? "项目还是空的" : "还没有项目"}
                  description={
                    project
                      ? "上传一篇 PDF 开始，解析完成会自动出现目录"
                      : "标题栏的项目名里可以新建一个项目"
                  }
                />
              )}
            </div>
          </ScrollArea>
        ) : props.sessions.length > 0 ? (
          <ScrollArea className="cardBody" label="会话列表" fade={20}>
            <TreeView
              nodes={props.sessions.map<TreeNode>((session) => ({
                id: session.id,
                label: session.title,
                kind: "file",
                icon: <MessageSquare size={16} strokeWidth={1.7} />,
                trailing: (
                  <span className="sessionTime">{formatSessionTime(session.updated_at)}</span>
                ),
              }))}
              selectedId={props.selectedSessionId}
              onSelect={(node) => props.onSelectSession(node.id)}
              aria-label="会话列表"
            />
          </ScrollArea>
        ) : (
          <div className="cardBody cardBodyCentered">
            {props.sessionLoading ? (
              <p className="sessionLoading">正在读取会话…</p>
            ) : project ? (
              <EmptyState
                title="还没有会话"
                description="标题栏的 + 新建一个，提问后自动用你的问题命名"
              />
            ) : (
              <EmptyState
                title="还没有项目"
                description="先在文件页新建一个项目，再回来开一个会话"
              />
            )}
          </div>
        )}
      </div>

      <input
        ref={fileInput}
        type="file"
        accept="application/pdf"
        hidden
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (file) props.onUpload(file, uploadDir);
          event.target.value = "";
        }}
      />

      <ContextMenu
        anchor={menu ? { x: menu.x, y: menu.y } : null}
        items={menu?.items ?? []}
        label="文件操作菜单"
        onClose={() => setMenu(null)}
      />
    </aside>
  );
}
