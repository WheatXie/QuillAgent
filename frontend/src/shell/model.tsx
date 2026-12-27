/** 侧栏与信息栏共用的展示模型：文件树拼装、大小格式化 */
import type { FileNode, Tree } from "@/api";
import { FileText } from "lucide-react";
import { isMarkdown } from "./markdownSource";
import type { TreeNode } from "@/components/arc/tree-view/tree-view";
import { StatusMark } from "./StatusMark";

/** 侧栏看的是文件还是会话 */
export type Shelf = "files" | "sessions";

/**
 * 文件夹只做一层，所以树上只有「根 → 文件夹 → 文件」这一种形状。
 * 指向未知目录或更深层目录的文件回到根，宁可位置奇怪，也不能从界面上消失。
 */
export function buildTree(tree: Tree): TreeNode[] {
  const dirs = [...tree.dirs].sort((a, b) => a.name.localeCompare(b.name));
  const known = new Set(dirs.map((dir) => dir.id));
  const filesByDir = new Map<string | null, FileNode[]>();
  for (const file of tree.files) {
    const key = file.dir_id && known.has(file.dir_id) ? file.dir_id : null;
    filesByDir.set(key, [...(filesByDir.get(key) ?? []), file]);
  }

  const fileNodes = (dirId: string | null): TreeNode[] =>
    (filesByDir.get(dirId) ?? [])
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((file) => ({
        id: `file:${file.id}`,
        label: file.name,
        kind: "file" as const,
        icon: isMarkdown(file.name) ? <FileText size={15} strokeWidth={1.7} /> : undefined,
        trailing: <StatusMark status={file.status} progress={file.progress} />,
      }));

  const dirNodes = dirs.map<TreeNode>((dir) => {
    const children = fileNodes(dir.id);
    return {
      id: `dir:${dir.id}`,
      label: dir.name,
      kind: "folder",
      children: children.length > 0 ? children : undefined,
    };
  });

  return [...dirNodes, ...fileNodes(null)];
}

/** 字节数转成人看的大小 */
export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
