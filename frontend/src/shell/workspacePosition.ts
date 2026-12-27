/** 仅保留本标签页的位置。恢复前由调用方确认 ID 仍在当前列表中。 */
export function position(projectId?: string): string | null {
  try {
    return sessionStorage.getItem(keyFor(projectId));
  } catch {
    return null;
  }
}

export function rememberPosition(id: string, projectId?: string) {
  try {
    sessionStorage.setItem(keyFor(projectId), id);
  } catch {
    // 浏览器禁用存储时，仍可正常选择项目和会话。
  }
}

function keyFor(projectId?: string) {
  return projectId ? `quill.session.${projectId}` : "quill.project";
}
