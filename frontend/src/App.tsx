/** 应用入口：只负责状态与数据流，壳层与三块面板各自独立 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  hasPayload,
  type BlocksPayload,
  type DirNode,
  type FileNode,
  type Project,
  type Tree,
} from "@/api";
import {
  ResizablePanel,
  ResizablePanels,
} from "@/components/arc/resizable-panels/resizable-panels";
import {
  ToastStack,
  ToastStackProvider,
  useToastStack,
} from "@/components/arc/toast-stack/toast-stack";
import type { PDFViewerHandle } from "@/components/extend/pdf-viewer";
import type { ChatEffort, ChatRespond } from "@/components/arc/ai-chat/ai-chat";
import { MetaPanel } from "@/shell/MetaPanel";
import { SessionsPanel } from "@/shell/SessionsPanel";
import { SettingsDialog } from "@/shell/SettingsDialog";
import { toChatModels } from "@/shell/modelMarks";
import { PromptDialog, type PromptRequest } from "@/shell/PromptDialog";
import { ReaderPanel } from "@/shell/ReaderPanel";
import { SidePanel } from "@/shell/SidePanel";
import { findEvidence, type EvidenceHit } from "@/shell/evidence";
import { anchorTopPercent, frameOf, rotationOf } from "@/shell/geometry";
import { buildTree, type Shelf } from "@/shell/model";
import { buildOutline, outlineRows, type OutlineEntry } from "@/shell/outline";
import { useOutlineSpy } from "@/shell/useOutlineSpy";
import { noticeOf } from "@/shell/failureNotice";
import { useSessions } from "@/shell/useSessions";

/** 思考强度与思考开关只进提示：换了上游模型也不该改变它们的语义 */
function withPrefs(text: string, effort: ChatEffort, thinking: boolean): string {
  const parts = [text];
  if (effort === "fast") parts.push("（先给结论，越短越好。）");
  if (effort === "deep") parts.push("（把推理步骤写清楚，再给结论。）");
  if (!thinking) parts.push("（不用写思考过程，直接回答。）");
  return parts.join("\n\n");
}

/** 事件回调的签名是 void：异步处理器在这里显式丢掉返回的 Promise，出错由处理器自己 catch */
function fire<A extends unknown[]>(handler: (...args: A) => Promise<void>) {
  return (...args: A) => {
    void handler(...args);
  };
}

/** 造一个统一的失败出口：业务码决定提示语气与后续动作，没登记的码退回后端原话 */
export default function App() {
  return (
    <ToastStackProvider duration={5000}>
      <Shell />
      {/* 出错与删除都走同一条通知队列，右下角折叠成一条，悬停展开 */}
      <ToastStack position="top-center" />
    </ToastStackProvider>
  );
}

function Shell() {
  const { toast, update: updateToast } = useToastStack();
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [tree, setTree] = useState<Tree>({ dirs: [], files: [] });
  const [expanded, setExpanded] = useState<string[]>([]);
  const [reading, setReading] = useState<FileNode | null>(null);
  // 「看原文」定位到的证据行；换文件就清掉，不让旧高亮留在新文档上
  const [evidenceMark, setEvidenceMark] = useState<EvidenceHit | null>(null);
  // 解析产物跟着文件走：切走再切回来不用重拉
  const [loaded, setLoaded] = useState<{ id: string; payload: BlocksPayload } | null>(null);
  const [shelf, setShelf] = useState<Shelf>("files");
  /** 切到会话时把左卡放宽到 ai-chat 能正常排版的位置，文件视图不动 */
  const changeShelf = (next: Shelf) => {
    setShelf(next);
    if (next === "sessions") setShelfRequest([{ id: "shelf", size: 380 }]);
  };
  // 设置是独立弹窗，不再占中间卡
  const [settingsOpen, setSettingsOpen] = useState(false);
  // 会话卡要给 ai-chat 腾出可读宽度；信息栏折起来时靠一个按钮叫回来
  const [shelfRequest, setShelfRequest] = useState<{ id: string; size: number }[] | null>(null);
  const [metaHidden, setMetaHidden] = useState(false);
  const [expandRequest, setExpandRequest] = useState<{ id: string } | null>(null);
  const [modelIds, setModelIds] = useState<string[]>([]);
  const [modelId, setModelId] = useState("");
  const [effort, setEffort] = useState<ChatEffort>("balanced");
  const [thinking, setThinking] = useState(true);
  // 阅读器的滚动容器，目录跟随滚动要量页在屏幕上的位置
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [uploadDir, setUploadDir] = useState<string | null>(null);
  const [prompt, setPrompt] = useState<PromptRequest | null>(null);
  const seq = useRef(0);
  const viewer = useRef<PDFViewerHandle>(null);

  // 出错不再挤在面板里，统一进通知栏
  /** 统一的失败出口：业务码决定提示语气与后续动作，没登记的码退回后端原话 */
  // 不是 memo：它只被事件与只跑一次的挂载流程用，identity 抖动不该牵动 effect
  const fail = (error: unknown, title = "操作失败") => {
    const notice = noticeOf(error, title);
    if (!notice) return;
    if (notice.openSettings) setSettingsOpen(true);
    toast({ type: notice.type, title: notice.title, description: notice.description });
  };

  // 会话数据挂在项目下；切到会话页才拉列表，选中与失败草稿留在这里
  const sessions = useSessions(project?.id ?? null, shelf === "sessions", fail);

  // 模型清单与默认模型：进来拉一次，设置里改完再拉
  useEffect(() => {
    let live = true;
    void (async () => {
      try {
        const [config, ids] = await Promise.all([
          api.getModelSettings(),
          api.listModels({}).catch(() => [] as string[]),
        ]);
        if (!live) return;
        setModelId((current) => current || config.model);
        setModelIds(ids);
      } catch (error) {
        if (live) fail(error, "设置读取失败");
      }
    })();
    return () => {
      live = false;
    };
  }, []);

  const chatModels = useMemo(
    () => toChatModels(modelIds.length ? modelIds : modelId ? [modelId] : []),
    [modelIds, modelId],
  );

  // 偏好放 ref：改它不该让已经在跑的对话换掉 respond 的身份
  const prefs = useRef({ effort, thinking });
  useEffect(() => {
    prefs.current = { effort, thinking };
  }, [effort, thinking]);
  const sessionsRef = useRef(sessions);
  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  /** 一轮对话：没有会话就先建，然后按 SSE 把推理与正文流给 ai-chat */
  const respond = useCallback<ChatRespond>(
    async function* (messages, options) {
      const projectId = project?.id ?? null;
      if (!projectId) {
        yield { type: "error", message: "未选择项目" };
        return;
      }
      const last = [...messages].reverse().find((item) => item.role === "user");
      const text = last?.content?.trim() ?? "";
      if (!text) return;
      const scope = sessionsRef.current;
      let sessionId = scope.selected?.id ?? null;
      try {
        if (!sessionId) {
          const created = await api.createSession(projectId);
          sessionId = created.id;
          scope.select(created.id);
        }
        const stream = api.streamTurn(
          sessionId,
          {
            content: withPrefs(text, prefs.current.effort, prefs.current.thinking),
            model: options.model.id,
          },
          options.signal,
        );
        for await (const event of stream) {
          if (event.type === "reasoning" || event.type === "text") yield event;
          else if (event.type === "error") {
            yield { type: "error", message: event.message };
            return;
          } else scope.refresh();
        }
      } catch (error) {
        if (options.signal.aborted) return;
        yield {
          type: "error",
          message: error instanceof Error ? error.message : "回答失败",
        };
      }
    },
    [project?.id],
  );

  // 输入类操作统一走一个对话框，不再弹 window.prompt
  function ask(request: Omit<PromptRequest, "id">) {
    seq.current += 1;
    setPrompt({ ...request, id: seq.current });
  }

  const loadTree = useCallback(async (projectId: string) => {
    const next = await api.tree(projectId);
    setTree(next);
    return next;
  }, []);

  // 首次进来恢复最近一个项目
  useEffect(() => {
    api
      .listProjects()
      .then(async (list) => {
        setProjects(list);
        const last = list[0];
        if (!last) return;
        setProject(last);
        await loadTree(last.id);
      })
      .catch((error: unknown) => fail(error, "读取项目失败"));
  }, [loadTree]);

  // 解析中的文件每 1.5 秒刷新一次，状态变了就停
  useEffect(() => {
    if (!project) return;
    // 补公式表格期间产物会换一版，状态也要继续轮询才能等到 ready/hybrid
    const waiting = tree.files.some(
      (item) =>
        item.status === "pending" || item.status === "parsing" || item.status === "enriching",
    );
    if (!waiting) return;
    const timer = window.setInterval(() => {
      loadTree(project.id).catch(() => undefined);
    }, 1500);
    return () => window.clearInterval(timer);
  }, [project, tree, loadTree]);

  // 打开的文件跟着树刷新：状态和进度都是最新的那一份
  const current = useMemo(
    () => (reading ? (tree.files.find((item) => item.id === reading.id) ?? reading) : null),
    [reading, tree],
  );

  // 打开文件时拉解析产物；快通道那版落盘就得能用，不必等补结构跑完
  useEffect(() => {
    if (!current || !hasPayload(current.status)) return;
    const { id } = current;
    let live = true;
    api
      .blocks(id)
      .then((payload) => {
        if (live) setLoaded({ id, payload });
      })
      .catch(() => {
        if (live) setLoaded(null);
      });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 树每轮询都换新对象，只认「哪一篇」和「解析到哪一步」
  }, [current?.id, current?.status]);

  const blocks =
    current && hasPayload(current.status) && loaded?.id === current.id ? loaded.payload : null;

  // 只有样本文件名与第 5 页行文字同时对上才给入口，解析缺失时返回 null
  const evidence = useMemo(
    () => (current ? findEvidence(current, blocks) : null),
    [current, blocks],
  );

  const rows = useMemo(() => (blocks ? outlineRows(buildOutline(blocks)) : []), [blocks]);

  const activeKey = useOutlineSpy({
    viewport,
    payload: blocks,
    rows,
    enabled: rows.length > 0,
  });

  /**
   * 打开文件就换上下文。同一篇重复点进来直接返回：阅读器不重跑，
   * 收回的就绪信号没人补，入口会永久消失。空值和换文件仍照常换上下文。
   */
  function openFile(file: FileNode | null) {
    if (file && file.id === reading?.id) return;
    // 点开文件就把中间卡从设置页还回阅读区
    if (file) setSettingsOpen(false);
    setReading(file);
    setEvidenceMark(null);
    // 旧阅读器马上会被替换，就绪信号先收回，别让入口在新文档挂上前可点
    setViewport(null);
  }

  /**
   * 滚到页内某个纵向位置。scrollToPageArea 收的是相对页高的百分比，
   * 单位换算和旋转都在 geometry 里做，这里只管拿到就滚。
   */
  const scrollToPoint = useCallback(
    (page: number, topPt: number | null) => {
      const view = viewer.current;
      if (!view) return;
      const frame = blocks ? frameOf(blocks, page) : null;
      if (!blocks || !frame || topPt === null) {
        view.scrollToPage(page, { behavior: "smooth" });
        return;
      }
      const top = anchorTopPercent([0, topPt, frame.width, topPt], frame, rotationOf(blocks, page));
      view.scrollToPageArea(page, { top }, { behavior: "smooth" });
    },
    [blocks],
  );

  const jumpOutline = useCallback(
    (entry: OutlineEntry) => scrollToPoint(entry.page, entry.topPt),
    [scrollToPoint],
  );

  // 阅读器交回滚动容器才算文档挂上、能真正跳转；沿用现有信号，不另加状态
  const readerReady = viewport !== null;

  // 入口和目录条目共用页内跳转：先记下要高亮的行框，再滚到同一条行框的上边
  const showEvidence = useCallback(() => {
    if (!evidence || !readerReady) return;
    setEvidenceMark(evidence);
    scrollToPoint(evidence.page, evidence.bbox[1]);
  }, [evidence, readerReady, scrollToPoint]);

  // 产物换了一版或这次没核验上，旧高亮就不再画，避免指着一段不再成立的文字
  const activeEvidence = evidence ? evidenceMark : null;

  const viewportReady = useCallback((element: HTMLDivElement | null) => setViewport(element), []);

  function createProject() {
    ask({
      title: "新建项目",
      description: "项目在磁盘上有自己的目录，文件不会和别的项目混在一起。",
      label: "项目名",
      initial: "新的研究项目",
      confirmLabel: "创建",
      onConfirm: async (name) => {
        setBusy(true);
        try {
          const created = await api.createProject(name);
          setProjects(await api.listProjects());
          setProject(created);
          setTree({ dirs: [], files: [] });
          sessions.reset();
          setSettingsOpen(false);
          openFile(null);
          setUploadDir(null);
        } catch (error) {
          fail(error, "新建项目失败");
        } finally {
          setBusy(false);
        }
      },
    });
  }

  async function switchProject(next: Project) {
    setProject(next);
    sessions.reset();
    setSettingsOpen(false);
    openFile(null);
    setExpanded([]);
    setUploadDir(null);
    try {
      await loadTree(next.id);
    } catch (error) {
      fail(error, "切换项目失败");
    }
  }

  // 文件夹只做一层：新建永远落在项目根目录
  function createDir() {
    if (!project) return;
    ask({
      title: "新建文件夹",
      label: "文件夹名",
      initial: "新文件夹",
      confirmLabel: "创建",
      onConfirm: async (name) => {
        try {
          await api.createDir(project.id, name);
          await loadTree(project.id);
        } catch (error) {
          fail(error, "新建文件夹失败");
        }
      },
    });
  }

  async function upload(file: File, dirId: string | null) {
    if (!project) return;
    setBusy(true);
    try {
      const row = await api.upload(project.id, dirId, file);
      if (dirId)
        setExpanded((prev) => (prev.includes(`dir:${dirId}`) ? prev : [...prev, `dir:${dirId}`]));
      await loadTree(project.id);
      openFile(row);
    } catch (error) {
      fail(error, "上传失败");
    } finally {
      setBusy(false);
    }
  }

  function rename(item: FileNode) {
    ask({
      title: "改名",
      description: "只改显示名，解析产物留在原处。",
      label: "文件名",
      initial: item.name,
      confirmLabel: "保存",
      onConfirm: async (name) => {
        if (name === item.name) return;
        try {
          await api.updateFile(item.id, { name });
          if (project) await loadTree(project.id);
        } catch (error) {
          fail(error, "改名失败");
        }
      },
    });
  }

  function renameDir(dir: DirNode) {
    ask({
      title: "重命名文件夹",
      label: "文件夹名",
      initial: dir.name,
      confirmLabel: "保存",
      onConfirm: async (name) => {
        if (name === dir.name) return;
        try {
          await api.renameDir(dir.id, name);
          if (project) await loadTree(project.id);
        } catch (error) {
          fail(error, "重命名失败");
        }
      },
    });
  }

  // 文件夹删不掉时后端会说「不是空的」，原话进通知栏
  function removeDir(dir: DirNode) {
    if (!project) return;
    api
      .deleteDir(dir.id)
      .then(async () => {
        await loadTree(project.id);
        toast({ type: "success", title: `已删除文件夹 ${dir.name}`, duration: 2500 });
      })
      .catch((error: unknown) => fail(error, "删不掉这个文件夹"));
  }

  // 拖进文件夹或拖回根目录，都只改 dir_id
  async function move(file: FileNode, dirId: string | null) {
    if (!project) return;
    if (file.dir_id === dirId) return;
    try {
      await api.updateFile(file.id, { dir_id: dirId });
      if (dirId)
        setExpanded((prev) => (prev.includes(`dir:${dirId}`) ? prev : [...prev, `dir:${dirId}`]));
      await loadTree(project.id);
    } catch (error) {
      fail(error, "移动失败");
    }
  }

  // 删除先落软删，五秒内点撤回能救回来
  function remove(item: FileNode) {
    if (!project) return;
    const projectId = project.id;
    // 名字太长会在通知里折成两行并断开单词，先截断到一行
    const shortName = item.name.length > 16 ? `${item.name.slice(0, 16)}…` : item.name;
    api
      .deleteFile(item.id)
      .then(async () => {
        if (reading?.id === item.id) openFile(null);
        await loadTree(projectId);
        const id = toast({
          type: "info",
          title: "文件已删除",
          description: shortName,
          duration: 8000,
          action: {
            label: "撤回",
            onClick: () => {
              api
                .restoreFile(item.id)
                .then(async (restored) => {
                  updateToast(id, {
                    type: "success",
                    title: `已恢复 ${restored.name.length > 16 ? `${restored.name.slice(0, 16)}…` : restored.name}`,
                    description: undefined,
                    action: undefined,
                    duration: 2000,
                  });
                  await loadTree(projectId);
                })
                .catch((error: unknown) => fail(error, "恢复失败"));
            },
          },
        });
      })
      .catch((error: unknown) => fail(error, "删除失败"));
  }

  const nodes = useMemo(() => buildTree(tree), [tree]);

  return (
    <div className="app">
      <ResizablePanels
        label="工作区"
        className="split"
        requestSizes={shelfRequest}
        expandRequest={expandRequest}
        onCollapsedChange={(ids) => setMetaHidden(ids.includes("meta"))}
      >
        <ResizablePanel
          id="shelf"
          label="文件与会话"
          defaultSize={22}
          /* 会话模式里 ai-chat 要 300px 以上才排得开，文件树 208 够用 */
          minSize={shelf === "sessions" ? 300 : 208}
          maxSize={420}
        >
          {shelf === "sessions" ? (
            <SessionsPanel
              shelf={shelf}
              onShelfChange={changeShelf}
              hasProject={project !== null}
              sessions={sessions.sessions}
              session={sessions.selected}
              messages={sessions.messages}
              models={chatModels}
              modelId={modelId}
              respond={respond}
              onSelect={sessions.select}
              onCreate={() => void sessions.create()}
              onModel={setModelId}
              onPrefs={(next) => {
                setEffort(next.effort);
                setThinking(next.thinking);
              }}
              onOpenSettings={() => setSettingsOpen(true)}
            />
          ) : (
            <SidePanel
              shelf={shelf}
              projects={projects}
              project={project}
              tree={tree}
              nodes={nodes}
              expanded={expanded}
              uploadDir={uploadDir}
              busy={busy}
              settingsOpen={settingsOpen}
              onOpenSettings={() => setSettingsOpen(true)}
              onShelfChange={changeShelf}
              onExpandedChange={setExpanded}
              onPickFolder={setUploadDir}
              onOpenFile={openFile}
              onSwitchProject={fire(switchProject)}
              onCreateProject={createProject}
              onCreateDir={createDir}
              onRenameDir={renameDir}
              onRemoveDir={removeDir}
              onUpload={fire(upload)}
              onMove={fire(move)}
              onRefresh={() => {
                if (project)
                  loadTree(project.id).catch((error: unknown) => fail(error, "刷新失败"));
              }}
              onRename={rename}
              onRemove={remove}
            />
          )}
        </ResizablePanel>

        <ResizablePanel id="reader" label="阅读区" defaultSize={54} minSize={380}>
          <ReaderPanel
            reading={current}
            src={current ? api.fileUrl(current.id) : ""}
            viewerRef={viewer}
            onViewportReady={viewportReady}
            highlight={activeEvidence}
            metaHidden={metaHidden}
            onShowMeta={() => setExpandRequest({ id: "meta" })}
          />
        </ResizablePanel>

        <ResizablePanel
          id="meta"
          label="文献信息"
          defaultSize={24}
          minSize={228}
          maxSize={380}
          collapsible
        >
          <MetaPanel
            reading={current}
            blocks={blocks}
            rows={rows}
            activeKey={activeKey}
            evidence={evidence}
            evidenceActive={activeEvidence !== null}
            readerReady={readerReady}
            onRename={rename}
            onRemove={remove}
            onJumpOutline={jumpOutline}
            onShowEvidence={showEvidence}
          />
        </ResizablePanel>
      </ResizablePanels>
      <SettingsDialog
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        modelId={modelId}
        onModelId={setModelId}
        effort={effort}
        thinking={thinking}
        onPrefs={(next) => {
          setEffort(next.effort);
          setThinking(next.thinking);
        }}
      />
      {prompt && <PromptDialog key={prompt.id} request={prompt} onClose={() => setPrompt(null)} />}
    </div>
  );
}
