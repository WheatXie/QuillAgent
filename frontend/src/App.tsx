/** 应用入口：只负责状态与数据流，壳层与三块面板各自独立 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiFailure,
  api,
  hasPayload,
  type BBox,
  type BlocksPayload,
  type ChatScope,
  type DirNode,
  type FileNode,
  type Project,
  type Tree,
} from "@/api";
import {
  ResizablePanel,
  ResizablePanels,
} from "@/components/arc/resizable-panels/resizable-panels";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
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
import { refChips, locateRef, type RefHighlight, type RefTarget } from "@/shell/refs";
import { SidePanel } from "@/shell/SidePanel";
import { anchorTopPercent, clipBox, frameOf, rotationOf, type FrameSize } from "@/shell/geometry";
import { buildTree, type Shelf } from "@/shell/model";
import { buildOutline, outlineBox, outlineRows, type OutlineEntry } from "@/shell/outline";
import { useOutlineSpy } from "@/shell/useOutlineSpy";
import { noticeOf } from "@/shell/failureNotice";
import { useSessions } from "@/shell/useSessions";

/** 检索范围开关：默认单篇文献，按需切到跨全项目检索 */
const CHAT_SCOPE_OPTIONS = [
  { value: "file", label: "当前文献" },
  { value: "project", label: "跨全项目" },
];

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

/** 引用拉产物失败时给一句话：删掉、没解析完，与其它失效分开 */
function refFailureTitle(error: unknown): string {
  if (error instanceof ApiFailure) {
    if (error.code === 40403 || error.code === 40404) return "文件已删除";
    if (error.code === 40906) return "解析还没完成";
  }
  return "引用已失效";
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
  // 引用定位到的原文范围；换文件或换项目就清掉，旧高亮不留在新文档上
  const [highlight, setHighlight] = useState<RefHighlight | null>(null);
  // 在等目标文件与阅读器就绪的那一次跳转：放 ref，就绪信号由现有状态变化带出来
  const pendingJump = useRef<{
    token: number;
    target: RefTarget;
    hit: Omit<RefHighlight, "token">;
  } | null>(null);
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
  // 问答检索范围：默认锁在当前文献，切到 project 时跨全项目检索且不锁死单篇
  const [chatScope, setChatScope] = useState<ChatScope>("file");
  const chatScopeRef = useRef<ChatScope>(chatScope);
  useEffect(() => {
    chatScopeRef.current = chatScope;
  }, [chatScope]);
  // 阅读器的滚动容器，目录跟随滚动要量页在屏幕上的位置
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [uploadDir, setUploadDir] = useState<string | null>(null);
  const [prompt, setPrompt] = useState<PromptRequest | null>(null);
  const seq = useRef(0);
  const viewer = useRef<PDFViewerHandle>(null);
  // 打开的文件与整棵树放 ref：发问与跳转都在异步回调里跑，不能读渲染时的旧值
  const treeRef = useRef(tree);
  const readingRef = useRef(reading);
  const jumpSeq = useRef(0);
  const jumpAbort = useRef<AbortController | null>(null);
  const highlightTimer = useRef(0);
  // 换文档后滚动插件要等页面量完才认得目标页，落地后再补两次，避免停在首页
  const settleTimers = useRef<number[]>([]);

  useEffect(() => {
    treeRef.current = tree;
  }, [tree]);
  useEffect(() => {
    readingRef.current = reading;
  }, [reading]);

  // 出错不再挤在面板里，统一进通知栏
  /** 统一的失败出口：业务码决定提示语气与后续动作，没登记的码退回后端原话 */
  // 不是 memo：它只被事件与只跑一次的挂载流程用，identity 抖动不该牵动 effect
  const fail = (error: unknown, title = "操作失败") => {
    const notice = noticeOf(error, title);
    if (!notice) return;
    if (notice.openSettings) setSettingsOpen(true);
    toast({ type: notice.type, title: notice.title, description: notice.description });
  };

  // 会话列表跟着项目加载：切到文件页再回来不会重拉，也不会改动在跑的那一轮
  const sessions = useSessions(project?.id ?? null, project !== null, fail);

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
      // 发问那一刻的范围与文件随这一轮定格：换文件、重试都只认这份快照
      const meta = last?.meta as { fileId?: string | null } | undefined;
      const isProjectScope = chatScopeRef.current === "project";
      const paperId = meta
        ? (meta.fileId ?? null)
        : isProjectScope
          ? null
          : (readingRef.current?.id ?? null);
      const turnScope: ChatScope | undefined = paperId
        ? "file"
        : isProjectScope
          ? "project"
          : undefined;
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
            ...(paperId ? { file_id: paperId } : {}),
            ...(turnScope ? { scope: turnScope } : {}),
          },
          options.signal,
        );
        for await (const event of stream) {
          if (event.type === "reasoning" || event.type === "text") yield event;
          else if (event.type === "error") {
            yield { type: "error", message: event.message };
            return;
          } else if (event.type === "done") {
            // 引用跟着这条回答走；文件名只在跨文件时才补，与此刻打开哪一篇无关
            const chips = refChips(event.assistant.refs, treeRef.current.files, paperId);
            if (chips.length) yield { type: "refs", refs: chips };
            scope.finishTurn(sessionId);
          }
        }
      } catch (error) {
        if (options.signal.aborted) return;
        const notice = noticeOf(error, "回答失败");
        // 有具体说明就用说明，业务码自带的那句常与说明重复
        yield { type: "error", message: notice?.description || notice?.title || "回答失败" };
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
        if (!live) return;
        setLoaded(null);
        // 正在等的引用跳转落不了地，给一句提示，别让它一直挂着
        if (pendingJump.current?.target.fileId === id) {
          pendingJump.current = null;
          toast({ type: "info", title: "引用已失效" });
        }
      });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 树每轮询都换新对象，只认「哪一篇」和「解析到哪一步」
  }, [current?.id, current?.status]);

  const blocks =
    current && hasPayload(current.status) && loaded?.id === current.id ? loaded.payload : null;

  const rows = useMemo(() => (blocks ? outlineRows(buildOutline(blocks)) : []), [blocks]);

  const activeKey = useOutlineSpy({
    viewport,
    payload: blocks,
    rows,
    enabled: rows.length > 0,
  });

  /** 按真实块框与页旋转把落点送到阅读器；缺页框或块框无效时退回页顶 */
  const scrollInFrame = useCallback(
    (page: number, box: BBox | null, frame: FrameSize | null, rotation: number) => {
      const view = viewer.current;
      if (!view) return;
      const clipped = box && frame ? clipBox(box, frame) : null;
      if (!clipped || !frame) {
        view.scrollToPage(page, { behavior: "smooth" });
        return;
      }
      const top = anchorTopPercent(clipped, frame, rotation);
      view.scrollToPageArea(page, { top }, { behavior: "smooth" });
    },
    [],
  );

  const jumpOutline = useCallback(
    (entry: OutlineEntry) => {
      const frame = blocks ? frameOf(blocks, entry.page) : null;
      const box = outlineBox(entry, blocks);
      scrollInFrame(entry.page, box, frame, blocks ? rotationOf(blocks, entry.page) : 0);
    },
    [blocks, scrollInFrame],
  );

  // 阅读器交回滚动容器才算文档挂上、能真正跳转；沿用现有信号，不另加状态
  const readerReady = viewport !== null;
  // 引用点击是异步的，回来后用 ref 判断阅读器此刻是否已经就绪
  const readerReadyRef = useRef(false);
  useEffect(() => {
    readerReadyRef.current = readerReady;
  }, [readerReady]);

  const cancelSettle = useCallback(() => {
    for (const timer of settleTimers.current) window.clearTimeout(timer);
    settleTimers.current = [];
  }, []);

  const clearHighlight = useCallback(() => {
    cancelSettle();
    if (highlightTimer.current) window.clearTimeout(highlightTimer.current);
    highlightTimer.current = 0;
    setHighlight(null);
  }, [cancelSettle]);

  useEffect(
    () => () => {
      if (highlightTimer.current) window.clearTimeout(highlightTimer.current);
      for (const timer of settleTimers.current) window.clearTimeout(timer);
      jumpAbort.current?.abort();
    },
    [],
  );

  /**
   * 打开文件就换上下文。同一篇重复点进来直接返回：阅读器不重跑，
   * 收回的就绪信号没人补，入口会永久消失。空值和换文件仍照常换上下文。
   */
  function openFile(file: FileNode | null, keepJump = false) {
    if (file && file.id === readingRef.current?.id) return;
    // 点开文件就把中间卡从设置页还回阅读区
    if (file) setSettingsOpen(false);
    // 手动换文档就作废在跑的引用请求与在等的跳转，旧位置不能画到新文档上。
    // 引用自己开的文件保留这一轮，等阅读器挂上再落位。
    if (!keepJump) jumpSeq.current += 1;
    jumpAbort.current?.abort();
    jumpAbort.current = null;
    pendingJump.current = null;
    clearHighlight();
    setReading(file);
    // 旧阅读器马上会被替换，就绪信号先收回，等新文档真正挂上
    setViewport(null);
  }

  /** 定位成功后画高亮并滚过去；缺框或退化时只跳页顶，计时到期只清高亮，不动阅读位置 */
  const applyHit = useCallback(
    (token: number, hit: Omit<RefHighlight, "token">) => {
      if (highlightTimer.current) window.clearTimeout(highlightTimer.current);
      highlightTimer.current = 0;
      if (hit.bbox && hit.frame) {
        setHighlight({ ...hit, token });
        highlightTimer.current = window.setTimeout(() => {
          setHighlight((active) => (active?.token === token ? null : active));
        }, 2600);
      } else {
        setHighlight(null);
      }
      scrollInFrame(hit.page, hit.bbox, hit.frame, hit.rotation);
      cancelSettle();
      // 新文档的页面尺寸可能晚一拍才量好，补两次滚动；只认这一轮与这一篇
      for (const delay of [160, 480]) {
        settleTimers.current.push(
          window.setTimeout(() => {
            if (token !== jumpSeq.current) return;
            if (readingRef.current?.id !== hit.fileId) return;
            scrollInFrame(hit.page, hit.bbox, hit.frame, hit.rotation);
          }, delay),
        );
      }
    },
    [scrollInFrame, cancelSettle],
  );

  // 目标文件与阅读器都就绪才落地；期间换文件或再点一次都会换掉这一条
  useEffect(() => {
    const pending = pendingJump.current;
    if (!pending) return;
    if (!current || current.id !== pending.target.fileId) return;
    if (!readerReady) return;
    pendingJump.current = null;
    applyHit(pending.token, pending.hit);
  }, [current, readerReady, applyHit]);

  /** 点引用：重新拉一次产物核对文件、快照、块与页，再决定直接跳还是先打开文件 */
  async function jumpToRef(target: RefTarget) {
    const token = ++jumpSeq.current;
    clearHighlight();
    // 连续点击只认这一次：作废上一次点击的请求与在等的目标
    pendingJump.current = null;
    jumpAbort.current?.abort();
    const file = treeRef.current.files.find((item) => item.id === target.fileId) ?? null;
    if (!file) {
      toast({ type: "info", title: "文件已删除" });
      return;
    }
    if (!hasPayload(file.status)) {
      toast({ type: "info", title: "解析还没完成" });
      return;
    }
    const controller = new AbortController();
    jumpAbort.current = controller;
    let doc: BlocksPayload;
    try {
      doc = await api.blocks(target.fileId, controller.signal);
    } catch (error) {
      if (controller.signal.aborted || token !== jumpSeq.current) return;
      toast({ type: "info", title: refFailureTitle(error) });
      return;
    }
    if (controller.signal.aborted || token !== jumpSeq.current) return;
    const hit = locateRef(target, doc);
    if (!hit) {
      toast({ type: "info", title: "引用已失效" });
      return;
    }
    if (readingRef.current?.id === target.fileId && readerReadyRef.current) {
      pendingJump.current = null;
      applyHit(token, hit);
      return;
    }
    const latest = treeRef.current.files.find((item) => item.id === target.fileId) ?? null;
    if (!latest) {
      toast({ type: "info", title: "文件已删除" });
      return;
    }
    if (readingRef.current?.id !== target.fileId) {
      openFile(latest, true);
      setLoaded({ id: target.fileId, payload: doc });
    }
    pendingJump.current = { token, target, hit };
  }

  const viewportReady = useCallback((element: HTMLDivElement | null) => setViewport(element), []);

  function createProject() {
    ask({
      title: "新建项目",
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
      .catch((error: unknown) => fail(error, "删除失败"));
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
          {/* 两块常驻，只切换显示：去文件页挑另一篇时不打断正在流式的这一轮 */}
          <div className="shelfPanes">
            <div className="shelfPane" hidden={shelf === "sessions"}>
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
                onSwitchProject={(next) => void switchProject(next)}
                onCreateProject={createProject}
                onCreateDir={createDir}
                onRenameDir={renameDir}
                onRemoveDir={removeDir}
                onUpload={(file, dirId) => void upload(file, dirId)}
                onMove={fire(move)}
                onRefresh={() => {
                  if (project)
                    loadTree(project.id).catch((error: unknown) => fail(error, "刷新失败"));
                }}
                onRename={rename}
                onRemove={remove}
              />
            </div>
            <div className="shelfPane" hidden={shelf !== "sessions"}>
              <div
                style={{
                  display: "flex",
                  flex: 1,
                  flexDirection: "column",
                  gap: "var(--space-2)",
                  minWidth: 0,
                  minHeight: 0,
                }}
              >
                {project && (
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: "var(--space-2)",
                      padding: "6px 8px",
                      border: "1px solid var(--border)",
                      borderRadius: "var(--radius-control)",
                      background: "var(--surface)",
                    }}
                  >
                    <SegmentedControl
                      label="检索范围"
                      options={CHAT_SCOPE_OPTIONS}
                      value={chatScope}
                      onValueChange={(next) => {
                        if (next === "file" || next === "project") setChatScope(next);
                      }}
                    />
                    <span
                      style={{
                        color: "var(--text-muted)",
                        fontSize: "var(--text-xs)",
                        whiteSpace: "nowrap",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                      }}
                      title={
                        chatScope === "project"
                          ? `跨全项目 ${tree.files.length} 篇文献检索`
                          : (current?.name ?? "未打开文献")
                      }
                    >
                      {chatScope === "project"
                        ? `全项目 ${tree.files.length} 篇`
                        : current
                          ? "单篇问答"
                          : "未选文献"}
                    </span>
                  </div>
                )}
                <SessionsPanel
                  shelf={shelf}
                  onShelfChange={changeShelf}
                  hasProject={project !== null}
                  sessions={sessions.sessions}
                  session={sessions.selected}
                  messages={sessions.messages}
                  files={tree.files}
                  paper={chatScope === "project" ? null : current}
                  models={chatModels}
                  modelId={modelId}
                  respond={respond}
                  onSelect={sessions.select}
                  onCreate={() => void sessions.create()}
                  onRefSelect={(target) => void jumpToRef(target)}
                  onModel={setModelId}
                  onPrefs={(next) => {
                    setEffort(next.effort);
                    setThinking(next.thinking);
                  }}
                  onOpenSettings={() => setSettingsOpen(true)}
                />
              </div>
            </div>
          </div>
        </ResizablePanel>

        <ResizablePanel id="reader" label="阅读区" defaultSize={54} minSize={380}>
          <ReaderPanel
            reading={current}
            src={current ? api.fileUrl(current.id) : ""}
            viewerRef={viewer}
            onViewportReady={viewportReady}
            highlight={highlight}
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
            onRename={rename}
            onRemove={remove}
            onJumpOutline={jumpOutline}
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
