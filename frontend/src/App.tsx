/** 应用入口：只负责状态与数据流，壳层与三块面板各自独立 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiFailure,
  api,
  hasPayload,
  teamReceipt,
  type BBox,
  type BlocksPayload,
  type ChatMode,
  type ChatScope,
  type DirNode,
  type FileNode,
  type NormalizedBox,
  type Project,
  type StudioPreview,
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
import type { StudioController } from "@/studio/Workbench";
import { MetaPanel } from "@/shell/MetaPanel";
import { ShelfRail } from "@/shell/ActivityRail";
import { SessionsPanel, SettingsDialog } from "@/shell/DeferredPanels";
import { PromptDialog, type PromptRequest } from "@/shell/PromptDialog";
import { ReadingStart, ProjectOverview } from "@/shell/ReadingStart";
import { ReaderPanel } from "@/shell/ReaderPanel";
import { isMarkdown, revealMarkdownBlock } from "@/shell/markdownSource";
import {
  buildReadingContextPayload,
  toggleAttachedMark,
  validateReadingContextBinding,
  type AttachedMark,
  type AttachedSelection,
  type ReaderBinding,
} from "@/shell/readingContext";
import { refChips, locateRef, type RefHighlight, type RefTarget } from "@/shell/refs";
import { LibraryDialog, type LibraryRequest } from "@/shell/LibraryDialog";
import { SidePanel } from "@/shell/SidePanel";
import { anchorTopPercent, clipBox, frameOf, rotationOf, type FrameSize } from "@/shell/geometry";
import { buildTree, type Shelf } from "@/shell/model";
import { buildOutline, outlineBox, outlineRows, type OutlineEntry } from "@/shell/outline";
import { useOutlineSpy } from "@/shell/useOutlineSpy";
import { noticeOf } from "@/shell/failureNotice";
import { runResumableTurn } from "@/shell/runControl";
import { useSessions } from "@/shell/useSessions";
import { position, rememberPosition } from "@/shell/workspacePosition";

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
  const activeProject = useRef<string | null>(null);
  const treeRequest = useRef(0);
  const [repair, setRepair] = useState<{ id: string; kind: "parse" | "index" } | null>(null);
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
  const [outlineFailure, setOutlineFailure] = useState<string | null>(null);
  const [outlineAttempt, setOutlineAttempt] = useState(0);
  const [shelf, setShelf] = useState<Shelf>("files");
  // 会话卡要给 ai-chat 腾出可读宽度；信息栏折起来时靠一个按钮叫回来
  const [shelfRequest, setShelfRequest] = useState<{ id: string; size: number }[] | null>(null);
  /** 切到会话时把左卡放宽到 ai-chat 能正常排版的位置，文件视图不动 */
  const changeShelf = useCallback((next: Shelf) => {
    setShelf(next);
    if (next === "sessions") setShelfRequest([{ id: "shelf", size: 380 }]);
  }, []);
  // 设置是独立弹窗，不再占中间卡
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [skillsRefreshKey, setSkillsRefreshKey] = useState(0);
  const [metaHidden, setMetaHidden] = useState(false);
  const [expandRequest, setExpandRequest] = useState<{ id: string } | null>(null);
  const [modelIds, setModelIds] = useState<string[]>([]);
  const [modelId, setModelId] = useState("");
  const [savedModelSpec, setSavedModelSpec] = useState<{
    baseUrl: string;
    model: string;
    supportsVision: boolean;
  } | null>(null);
  const [effort, setEffort] = useState<ChatEffort>("balanced");
  // 问答检索范围：默认锁在当前文献，切到 project 时跨全项目检索且不锁死单篇
  const [chatScope, setChatScope] = useState<ChatScope>("file");
  const chatScopeRef = useRef<ChatScope>(chatScope);
  useEffect(() => {
    chatScopeRef.current = chatScope;
  }, [chatScope]);
  // 对话模式：默认开启研究 Agent，关闭时回切快速单轮 RAG 便于对比
  const [chatMode, setChatMode] = useState<ChatMode>("agent");
  const chatModeRef = useRef<ChatMode>(chatMode);
  useEffect(() => {
    chatModeRef.current = chatMode;
  }, [chatMode]);
  // 审批 ID 到所属会话 ID 的映射，保证首轮新建会话期间也能准确提交审批裁决
  const approvalSessionsRef = useRef<Map<string, string>>(new Map());
  // 阅读区与统一对话共享的 PDF 页码、图层版本、临时选区、多选标注与单轮视觉授权
  const [readerPageState, setReaderPageState] = useState<{ fileId: string; page: number } | null>(
    null,
  );
  const [notesMeta, setNotesMeta] = useState<{
    fileId: string;
    sourceHash: string;
    version: number;
  } | null>(null);
  const [attachedSelectionState, setAttachedSelectionState] = useState<{
    fileId: string;
    selection: AttachedSelection;
  } | null>(null);
  const [attachedMarksState, setAttachedMarksState] = useState<{
    fileId: string;
    marks: AttachedMark[];
  }>({ fileId: "", marks: [] });
  const [visualConsentFor, setVisualConsentFor] = useState<string | null>(null);
  const [draftRequest, setDraftRequest] = useState<{ seq: number; text: string } | null>(null);
  const draftSeqRef = useRef(0);
  const studioRef = useRef<StudioController | null>(null);
  const pendingStudioAction = useRef<
    | {
        kind: "reload";
        fileId: string;
        layerKind: "notes" | "draft";
        page?: number | null;
        box?: NormalizedBox | null;
      }
    | {
        kind: "locate";
        fileId: string;
        layerKind?: "notes" | "draft";
        page: number;
        box?: NormalizedBox | null;
      }
    | null
  >(null);
  // 阅读器的滚动容器，目录跟随滚动要量页在屏幕上的位置
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [library, setLibrary] = useState<LibraryRequest | null>(null);
  const [uploadDir, setUploadDir] = useState<string | null>(null);
  const [prompt, setPrompt] = useState<PromptRequest | null>(null);
  const seq = useRef(0);
  const viewer = useRef<PDFViewerHandle>(null);
  const revealPdf = useRef<(() => void) | null>(null);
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
  const fail = useCallback(
    (error: unknown, title = "操作失败") => {
      const notice = noticeOf(error, title);
      if (!notice) return;
      if (notice.openSettings) setSettingsOpen(true);
      toast({ type: notice.type, title: notice.title, description: notice.description });
    },
    [toast, setSettingsOpen],
  );

  // 会话列表跟着项目加载：切到文件页再回来不会重拉，也不会改动在跑的那一轮
  const sessions = useSessions(project?.id ?? null, project !== null, fail);

  const settingsOpenRef = useRef(settingsOpen);
  useEffect(() => {
    settingsOpenRef.current = settingsOpen;
  }, [settingsOpen]);
  const providerSigRef = useRef<{ sig: string; listed: boolean } | null>(null);
  const modelSyncRef = useRef<{ seq: number; controller: AbortController | null }>({
    seq: 0,
    controller: null,
  });
  const mountedRef = useRef(true);

  const syncModelCatalog = useCallback(
    async (options: { forceList: boolean; onError?: (error: unknown) => void }) => {
      if (!mountedRef.current) return;
      const syncState = modelSyncRef.current;
      syncState.controller?.abort();
      const controller = new AbortController();
      const seq = syncState.seq + 1;
      syncState.seq = seq;
      syncState.controller = controller;
      try {
        const config = await api.getModelSettings(controller.signal);
        if (!mountedRef.current || controller.signal.aborted || syncState.seq !== seq) {
          return;
        }
        const hasConfiguredProvider = Boolean(
          config.base_url.trim() || config.model.trim() || config.has_api_key,
        );
        if (!hasConfiguredProvider) {
          providerSigRef.current = null;
          setSavedModelSpec(null);
          setModelId("");
          setModelIds([]);
          return;
        }
        setSavedModelSpec({
          baseUrl: config.base_url.trim(),
          model: config.model.trim(),
          supportsVision: Boolean(config.supports_vision),
        });

        const nextProviderSig = JSON.stringify([config.base_url.trim(), config.has_api_key]);
        const prevProvider = providerSigRef.current;
        const providerChanged = prevProvider?.sig !== nextProviderSig;
        const providerSwitched = prevProvider !== null && providerChanged;
        if (providerChanged) {
          providerSigRef.current = { sig: nextProviderSig, listed: false };
        }

        setModelId((current) => (providerSwitched ? config.model : current || config.model));
        if (providerSwitched) {
          setModelIds([]);
        }

        // 仅在首次加载、服务连接配置变更或上次清单未拉完时再向 provider 拉取模型列表
        if (!options.forceList && !providerChanged && prevProvider?.listed) {
          return;
        }
        const ids = await api.listModels({}).catch(() => [] as string[]);
        if (!mountedRef.current || controller.signal.aborted || syncState.seq !== seq) {
          return;
        }
        providerSigRef.current = { sig: nextProviderSig, listed: true };
        setModelIds(ids);
      } catch (error) {
        if (!mountedRef.current || controller.signal.aborted || syncState.seq !== seq) {
          return;
        }
        options.onError?.(error);
      } finally {
        if (syncState.controller === controller) {
          syncState.controller = null;
        }
      }
    },
    [],
  );

  function handleSettingsOpenChange(next: boolean) {
    const wasOpen = settingsOpenRef.current;
    settingsOpenRef.current = next;
    setSettingsOpen(next);
    if (wasOpen && !next) {
      setSkillsRefreshKey((count) => count + 1);
      void syncModelCatalog({ forceList: false });
    }
  }

  // 模型清单与默认模型：进来拉一次，设置里改完再拉
  useEffect(() => {
    let live = true;
    mountedRef.current = true;
    const syncState = modelSyncRef.current;
    void Promise.resolve().then(() => {
      if (!live || !mountedRef.current) return;
      void syncModelCatalog({
        forceList: true,
        onError: (error) => fail(error, "设置读取失败"),
      });
    });
    return () => {
      live = false;
      mountedRef.current = false;
      syncState.seq += 1;
      syncState.controller?.abort();
      syncState.controller = null;
    };
  }, [syncModelCatalog, fail]);

  // 偏好放 ref：改它不该让已经在跑的对话换掉 respond 的身份
  const prefs = useRef({ effort });
  useEffect(() => {
    prefs.current = { effort };
  }, [effort]);
  const sessionsRef = useRef(sessions);
  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  // 视觉能力严格按已保存模型与地址判定：未声明或临时换模型默认禁图（对齐 service.py _turn_settings）
  const modelSupportsVision = Boolean(
    savedModelSpec?.supportsVision &&
    savedModelSpec.baseUrl &&
    modelId &&
    modelId === savedModelSpec.model,
  );
  const activeProjectId = project?.id ?? null;
  const readerPageRef = useRef(1);

  /** 一轮对话：没有会话就先建，然后按 SSE 把推理与正文流给 ai-chat */
  const respond = useCallback<ChatRespond>(
    async function* (messages, options) {
      const projectId = activeProjectId;
      if (!projectId) {
        yield { type: "error", message: "未选择项目" };
        return;
      }
      const last = [...messages].reverse().find((item) => item.role === "user");
      const text = last?.content?.trim() ?? "";
      if (!text) return;
      // 发问那一刻的范围、文件与模式随这一轮定格：换文件、切模式或重试都只认这份快照
      const meta = last?.meta as
        | {
            fileId?: string | null;
            activeFileId?: string | null;
            scope?: ChatScope;
            mode?: ChatMode;
            savedEffort?: typeof effort;
            team?: boolean;
            readingBinding?: ReaderBinding | null;
          }
        | undefined;
      const snapshotScope = meta?.scope ?? chatScopeRef.current;
      const snapshotMode = meta?.mode ?? chatModeRef.current;
      const paperId =
        meta && "fileId" in meta
          ? (meta.fileId ?? null)
          : snapshotScope === "project"
            ? null
            : (readingRef.current?.id ?? null);
      const turnScope: ChatScope | undefined = paperId
        ? "file"
        : snapshotScope === "project"
          ? "project"
          : undefined;
      if (!turnScope && snapshotMode === "agent") {
        yield { type: "error", message: "请先打开一篇文献，或切换到全项目再提问。" };
        return;
      }
      const scope = sessionsRef.current;
      if (scope.listLoading || scope.messageLoading || scope.creating) {
        yield { type: "error", message: "会话还在加载，请稍后重试。" };
        return;
      }
      const preference = prefs.current;
      let sessionId = scope.selected?.id ?? null;
      try {
        // 构造活动 PDF 最小阅读上下文（仅在非 rag 且为 PDF 时附带；Markdown / rag 老路径不受影响）
        let activeBinding: ReaderBinding | null = meta?.readingBinding ?? null;
        if (activeBinding && turnScope === "file" && paperId && activeBinding.fileId !== paperId) {
          activeBinding = null;
        }
        if (!activeBinding && snapshotMode !== "rag" && readingRef.current) {
          const opened = readingRef.current;
          if (!isMarkdown(opened.name) && (!paperId || opened.id === paperId)) {
            activeBinding = {
              fileId: opened.id,
              fileName: opened.name,
              isPdf: true,
              page: readerPageRef.current,
              sourceHash: null,
              notesVersion: null,
              selection: null,
              selectedMarks: [],
              visualAllowOnce: false,
            };
          }
        }
        if (
          activeBinding?.isPdf &&
          snapshotMode !== "rag" &&
          (activeBinding.selection || activeBinding.selectedMarks.length > 0)
        ) {
          if (activeBinding.fileId === readingRef.current?.id && studioRef.current) {
            const flushed = await studioRef.current.flushNotes();
            if (options.signal.aborted || activeProject.current !== projectId) return;
            if (flushed) {
              activeBinding = {
                ...activeBinding,
                sourceHash: flushed.sourceHash,
                notesVersion: flushed.version,
              };
            } else {
              activeBinding = {
                ...activeBinding,
                sourceHash: null,
                notesVersion: null,
              };
            }
          }
          const bindingCheck = validateReadingContextBinding({
            binding: activeBinding,
            mode: snapshotMode,
          });
          if (!bindingCheck.ok) {
            yield { type: "error", message: bindingCheck.message };
            return;
          }
        }

        if (!sessionId) {
          const created = await api.createSession(projectId);
          sessionId = created.id;
          if (options.signal.aborted || activeProject.current !== projectId) return;
          scope.adopt(created);
        }

        const effectiveModelId = options.model?.id || undefined;
        const turnSupportsVision = Boolean(
          savedModelSpec?.supportsVision &&
          savedModelSpec.baseUrl &&
          savedModelSpec.model &&
          (!effectiveModelId || effectiveModelId === savedModelSpec.model),
        );
        const readerWire = buildReadingContextPayload({
          binding: activeBinding,
          mode: snapshotMode,
          resumeId: options.resumeId,
          modelSupportsVision: turnSupportsVision,
        });

        const useResumableAgent = snapshotMode === "agent" && Boolean(turnScope);
        const turnInput = {
          content: text,
          effort: options.resumeId ? (meta?.savedEffort ?? preference.effort) : preference.effort,
          resume_id: options.resumeId,
          ...(effectiveModelId ? { model: effectiveModelId } : {}),
          ...(paperId ? { file_id: paperId } : {}),
          ...(turnScope ? { scope: turnScope } : {}),
          mode: snapshotMode,
          team: meta?.team,
          trace: true,
          ...(useResumableAgent ? { resumable: true, activity: true } : {}),
          ...(readerWire.active_file_id ? { active_file_id: readerWire.active_file_id } : {}),
          ...(readerWire.reading_context ? { reading_context: readerWire.reading_context } : {}),
        };

        const stream = useResumableAgent
          ? runResumableTurn(sessionId, turnInput, { signal: options.signal })
          : api.streamTurn(sessionId, turnInput, options.signal);

        for await (const event of stream) {
          if (event.type === "approval_resolved")
            approvalSessionsRef.current.delete(event.approval_id);
          if (
            event.type === "run_started" ||
            event.type === "trace" ||
            event.type === "steering" ||
            event.type === "progress" ||
            event.type === "crop_response" ||
            event.type === "stream_disconnected" ||
            event.type === "stream_reconnected" ||
            event.type === "text" ||
            event.type === "tool_call" ||
            event.type === "tool_result" ||
            event.type === "approval_resolved"
          ) {
            yield event;
          } else if (event.type === "approval_required" || event.type === "approval_reverified") {
            approvalSessionsRef.current.set(event.approval_id, sessionId);
            yield event;
          } else if (
            event.type === "stream_invalid" ||
            event.type === "run_stopped" ||
            event.type === "run_ended"
          ) {
            yield event;
            return;
          } else if (event.type === "error") {
            yield { type: "error", message: event.message };
            return;
          } else if (event.type === "done") {
            // 引用跟着这条回答走；文件名只在跨文件时才补，与此刻打开哪一篇无关
            const chips = refChips(event.assistant.refs, treeRef.current.files, paperId);
            if (chips.length) yield { type: "refs", refs: chips };
            scope.finishTurn(event);
            yield {
              type: "saved",
              assistantId: event.assistant.id,
              team: teamReceipt(event.assistant),
              resumed: event.assistant.research_context?.resumed_steps !== undefined,
            };
            return;
          }
        }
        if (!options.signal.aborted)
          yield { type: "error", message: "连接中断，未收到保存回执。请先查看会话记录再重试。" };
      } catch (error) {
        if (options.signal.aborted) return;
        const notice = noticeOf(error, "回答失败");
        // 有具体说明就用说明，业务码自带的那句常与说明重复
        yield { type: "error", message: notice?.description || notice?.title || "回答失败" };
      } finally {
        for (const [id, sid] of approvalSessionsRef.current) {
          if (sid === sessionId) approvalSessionsRef.current.delete(id);
        }
      }
    },
    [activeProjectId, savedModelSpec],
  );

  const handleApprovalDecision = useCallback(
    async (approvalId: string, approved: boolean, acceptedSteps?: number[]) => {
      const sessionId =
        approvalSessionsRef.current.get(approvalId) ?? sessionsRef.current.selected?.id ?? null;
      if (!sessionId) {
        throw new Error("未找到对应会话，无法提交审批结果");
      }
      const result = await api.decideApproval(
        sessionId,
        approvalId,
        approved,
        approved ? acceptedSteps : undefined,
      );
      if (!result.ok) {
        throw new Error("审批提交未生效，请重试");
      }
    },
    [],
  );

  // 输入类操作统一走一个对话框，不再弹 window.prompt
  function ask(request: Omit<PromptRequest, "id">) {
    seq.current += 1;
    setPrompt({ ...request, id: seq.current });
  }

  const activateProject = useCallback((next: Project) => {
    activeProject.current = next.id;
    rememberPosition(next.id);
    treeRequest.current += 1;
    setLibrary(null);
    setProject(next);
    setTree({ dirs: [], files: [] });
    setRepair(null);
  }, []);

  const loadTree = useCallback(async (projectId: string) => {
    if (activeProject.current !== projectId) return;
    const request = ++treeRequest.current;
    const next = await api.tree(projectId);
    if (request === treeRequest.current) setTree(next);
  }, []);

  // 首次进来恢复最近一个项目
  useEffect(() => {
    api
      .listProjects()
      .then(async (list) => {
        if (activeProject.current) return;
        setProjects(list);
        const previous = position();
        const last = list.find((item) => item.id === previous) ?? list[0];
        if (!last) return;
        activateProject(last);
        await loadTree(last.id);
      })
      .catch((error: unknown) => fail(error, "读取项目失败"));
  }, [activateProject, loadTree, fail]);

  // 阅读就绪后检索索引仍可能在构建。上次请求结束后才安排下一次，避免慢响应倒灌。
  useEffect(() => {
    if (!project) return;
    // 补公式表格期间产物会换一版，状态也要继续轮询才能等到 ready/hybrid
    const waiting = tree.files.some(
      (item) =>
        item.status === "pending" ||
        item.status === "parsing" ||
        item.status === "enriching" ||
        item.index_status === "indexing",
    );
    if (!waiting) return;
    let live = true;
    const id = project.id;
    let timer = window.setTimeout(refresh, 1500);
    function refresh() {
      loadTree(id).catch(() => {
        if (live) timer = window.setTimeout(refresh, 3000);
      });
    }
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [project, tree, loadTree]);

  // 打开的文件跟着树刷新：状态和进度都是最新的那一份
  const current = useMemo(
    () => (reading ? (tree.files.find((item) => item.id === reading.id) ?? reading) : null),
    [reading, tree],
  );

  // 当前活动 PDF 的页码、选区、多选标注与单轮视觉授权（按文件/会话/模型/选区自动隔离失效）
  const activeFileId = current?.id ?? "";
  const readerPage = readerPageState?.fileId === activeFileId ? readerPageState.page : 1;
  useEffect(() => {
    readerPageRef.current = readerPage;
  }, [readerPage]);
  const attachedSelection =
    attachedSelectionState?.fileId === activeFileId ? attachedSelectionState.selection : null;
  const attachedMarks = useMemo(
    () => (attachedMarksState.fileId === activeFileId ? attachedMarksState.marks : []),
    [attachedMarksState, activeFileId],
  );
  const visualConsentKey = JSON.stringify([
    project?.id ?? "",
    sessions.selected?.id ?? "",
    activeFileId,
    modelId,
    modelSupportsVision,
    chatMode,
    attachedSelection?.page ?? 0,
    attachedSelection?.box ?? null,
    attachedMarks.map((item) => item.id),
  ]);
  const visualConsent = visualConsentFor !== null && visualConsentFor === visualConsentKey;

  const handleReaderPageChange = useCallback(
    (nextPage: number) => {
      if (!activeFileId) return;
      setReaderPageState({ fileId: activeFileId, page: nextPage });
    },
    [activeFileId],
  );

  const handleSelectRegion = useCallback(
    (selection: AttachedSelection | null) => {
      if (!activeFileId) return;
      setVisualConsentFor(null);
      setAttachedSelectionState(selection ? { fileId: activeFileId, selection } : null);
    },
    [activeFileId],
  );

  const handleToggleAttachedMark = useCallback(
    (mark: AttachedMark) => {
      if (!activeFileId) return;
      setVisualConsentFor(null);
      setAttachedMarksState((prev) => {
        const base = prev.fileId === activeFileId ? prev.marks : [];
        return { fileId: activeFileId, marks: toggleAttachedMark(base, mark) };
      });
    },
    [activeFileId],
  );

  const handleRemoveMark = useCallback(
    (markId: string) => {
      if (!activeFileId) return;
      setVisualConsentFor(null);
      setAttachedMarksState((prev) => {
        if (prev.fileId !== activeFileId) return prev;
        return { fileId: activeFileId, marks: prev.marks.filter((item) => item.id !== markId) };
      });
    },
    [activeFileId],
  );

  const handlePruneAttachedMarks = useCallback(
    (existingIds: ReadonlySet<string>) => {
      if (!activeFileId) return;
      setAttachedMarksState((prev) => {
        if (prev.fileId !== activeFileId || prev.marks.length === 0) return prev;
        const kept = prev.marks.filter((item) => existingIds.has(item.id));
        return kept.length === prev.marks.length ? prev : { fileId: activeFileId, marks: kept };
      });
    },
    [activeFileId],
  );

  const handleClearReadingContext = useCallback(() => {
    setVisualConsentFor(null);
    setAttachedSelectionState(null);
    setAttachedMarksState({ fileId: activeFileId, marks: [] });
  }, [activeFileId]);

  const handleDraftInChat = useCallback(
    (draft: { text: string; mark?: AttachedMark; selection?: AttachedSelection }) => {
      if (activeFileId && draft.mark) {
        setAttachedMarksState((prev) => {
          const base = prev.fileId === activeFileId ? prev.marks : [];
          if (base.some((item) => item.id === draft.mark!.id)) return prev;
          return { fileId: activeFileId, marks: toggleAttachedMark(base, draft.mark!) };
        });
      }
      if (activeFileId && draft.selection) {
        setAttachedSelectionState({ fileId: activeFileId, selection: draft.selection });
      }
      setVisualConsentFor(null);
      changeShelf("sessions");
      draftSeqRef.current += 1;
      setDraftRequest({ seq: draftSeqRef.current, text: draft.text });
    },
    [activeFileId, changeShelf],
  );

  const handleLocateSelection = useCallback(
    (target: { page: number; box?: NormalizedBox | null }) => {
      studioRef.current?.locateBox({ page: target.page, box: target.box, kind: "notes" });
    },
    [],
  );

  // 打开文件时拉解析产物；快通道那版落盘就得能用，不必等补结构跑完
  const outlineRequest = current
    ? JSON.stringify([current.id, current.parse_revision, current.status, outlineAttempt])
    : null;
  useEffect(() => {
    if (!current || !hasPayload(current.status)) return;
    const { id } = current;
    const controller = new AbortController();
    api
      .blocks(id, controller.signal)
      .then((payload) => {
        if (controller.signal.aborted) return;
        if (current.parse_revision && payload.parse_revision !== current.parse_revision) {
          if (activeProject.current) void loadTree(activeProject.current).catch(() => {});
          throw new Error("文献版本已更新");
        }
        setOutlineFailure(null);
        setLoaded({ id, payload });
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setOutlineFailure(outlineRequest);
        setLoaded(null);
        // 正在等的引用跳转落不了地，给一句提示，别让它一直挂着
        if (pendingJump.current?.target.fileId === id) {
          pendingJump.current = null;
          toast({ type: "info", title: "引用已失效" });
        }
      });
    return () => {
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 轮询会更换对象，只需跟踪文件、解析状态与版本
  }, [outlineRequest, loadTree]);

  const blocks =
    current &&
    hasPayload(current.status) &&
    loaded?.id === current.id &&
    (!current.parse_revision || loaded.payload.parse_revision === current.parse_revision)
      ? loaded.payload
      : null;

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
      revealPdf.current?.();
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
      if (entry.paragraph && entry.blockId) {
        revealMarkdownBlock(viewport, entry.blockId);
        return;
      }
      const frame = blocks ? frameOf(blocks, entry.page) : null;
      const box = outlineBox(entry, blocks);
      scrollInFrame(entry.page, box, frame, blocks ? rotationOf(blocks, entry.page) : 0);
    },
    [blocks, scrollInFrame, viewport],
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
  const openFile = useCallback(
    (file: FileNode | null, keepJump = false) => {
      if (file && file.id === readingRef.current?.id) return;
      // 点开文件就把中间卡从设置页还回阅读区
      if (file) setSettingsOpen(false);
      // 手动换文档就作废在跑的引用请求与在等的跳转，旧位置不能画到新文档上。
      // 引用自己开的文件保留这一轮，等阅读器挂上再落位。
      if (!keepJump) {
        jumpSeq.current += 1;
        pendingStudioAction.current = null;
      }
      jumpAbort.current?.abort();
      jumpAbort.current = null;
      pendingJump.current = null;
      clearHighlight();
      setVisualConsentFor(null);
      setReading(file);
      if (file && activeProject.current)
        rememberPosition(file.id, "reader." + activeProject.current);
      // 旧阅读器马上会被替换，就绪信号先收回，等新文档真正挂上
      setViewport(null);
    },
    [clearHighlight],
  );

  const handleLocatePreview = useCallback(
    (target: {
      fileId: string;
      kind: "notes" | "draft";
      page: number | null;
      box?: NormalizedBox | null;
    }) => {
      const targetPage = target.page ?? 1;
      if (readingRef.current?.id === target.fileId && studioRef.current) {
        studioRef.current.locateBox({
          page: targetPage,
          box: target.box,
          kind: target.kind,
        });
        return;
      }
      const file = treeRef.current.files.find((item) => item.id === target.fileId);
      if (!file) {
        toast({ type: "info", title: "目标文献已删除或不在当前项目" });
        return;
      }
      pendingStudioAction.current = {
        kind: "locate",
        fileId: target.fileId,
        layerKind: target.kind,
        page: targetPage,
        box: target.box,
      };
      openFile(file, true);
    },
    [openFile, toast],
  );

  const handleStudioApplied = useCallback(
    (preview: StudioPreview, acceptedSteps?: number[]) => {
      const firstIndex = acceptedSteps?.[0] ?? 0;
      const first = preview.steps[firstIndex] ?? preview.steps[0];
      if (readingRef.current?.id === preview.file_id && studioRef.current) {
        void studioRef.current.reloadLayer(preview.kind, {
          page: first?.page ?? null,
          box: first?.box ?? null,
        });
        return;
      }
      const file = treeRef.current.files.find((item) => item.id === preview.file_id);
      if (!file) return;
      pendingStudioAction.current = {
        kind: "reload",
        fileId: preview.file_id,
        layerKind: preview.kind,
        page: first?.page ?? null,
        box: first?.box ?? null,
      };
      openFile(file, true);
    },
    [openFile],
  );

  const handleReloadStudioLayer = useCallback(
    (fileId: string, kind: "notes" | "draft") => {
      if (readingRef.current?.id === fileId && studioRef.current) {
        void studioRef.current.reloadLayer(kind);
        return;
      }
      const file = treeRef.current.files.find((item) => item.id === fileId);
      if (!file) return;
      pendingStudioAction.current = { kind: "reload", fileId, layerKind: kind };
      openFile(file, true);
    },
    [openFile],
  );

  /** 定位成功后画高亮并滚过去；缺框或退化时只跳页顶，计时到期只清高亮，不动阅读位置 */
  const applyHit = useCallback(
    (token: number, hit: Omit<RefHighlight, "token">) => {
      if (highlightTimer.current) window.clearTimeout(highlightTimer.current);
      highlightTimer.current = 0;
      if (hit.blockId || (hit.bbox && hit.frame)) {
        setHighlight({ ...hit, token });
        highlightTimer.current = window.setTimeout(() => {
          setHighlight((active) => (active?.token === token ? null : active));
        }, 2600);
      } else {
        setHighlight(null);
      }
      cancelSettle();
      if (hit.blockId) {
        revealMarkdownBlock(viewport, hit.blockId);
        return;
      }
      scrollInFrame(hit.page, hit.bbox, hit.frame, hit.rotation);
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
    [scrollInFrame, cancelSettle, viewport],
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

  // 跨文件预演定位或采纳后重载：等目标文献阅读器挂载完成立即落位
  useEffect(() => {
    const action = pendingStudioAction.current;
    if (!action || !current || current.id !== action.fileId || !studioRef.current) return;
    if (action.kind === "locate" && !readerReady && action.layerKind !== "draft") return;
    pendingStudioAction.current = null;
    if (action.kind === "reload") {
      void studioRef.current.reloadLayer(action.layerKind, {
        page: action.page,
        box: action.box,
      });
    } else {
      studioRef.current.locateBox({
        page: action.page,
        box: action.box,
        kind: action.layerKind,
      });
    }
  }, [current, readerReady]);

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
          activateProject(created);
          approvalSessionsRef.current.clear();
          sessions.reset();
          setNotesMeta(null);
          setAttachedSelectionState(null);
          setAttachedMarksState({ fileId: "", marks: [] });
          setVisualConsentFor(null);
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
    activateProject(next);
    approvalSessionsRef.current.clear();
    sessions.reset();
    setNotesMeta(null);
    setAttachedSelectionState(null);
    setAttachedMarksState({ fileId: "", marks: [] });
    setVisualConsentFor(null);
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

  function refreshTree() {
    if (project) void loadTree(project.id).catch((error: unknown) => fail(error, "刷新失败"));
  }

  function openPapers(trigger: Element | null = document.activeElement) {
    setLibrary({ view: "papers", trigger });
  }

  async function upload(files: File[], dirId: string | null) {
    if (!project || !files.length) return;
    if (files.length > 1) {
      setLibrary({ view: "queue", batch: { files, dirId }, trigger: document.activeElement });
      return;
    }
    const [file] = files;
    setBusy(true);
    try {
      const row = await api.upload(project.id, dirId, file);
      if (activeProject.current !== project.id) return;
      if (dirId)
        setExpanded((prev) => (prev.includes(`dir:${dirId}`) ? prev : [...prev, `dir:${dirId}`]));
      await loadTree(project.id);
      if (activeProject.current === project.id) openFile(row);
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

  async function repairFile(file: FileNode, kind: "parse" | "index") {
    if (!project || repair) return;
    const action = { id: file.id, kind };
    setRepair(action);
    try {
      if (kind === "parse") await api.reparseFile(file.id);
      else await api.reindexFile(file.id);
      if (activeProject.current === project.id && kind === "index") {
        toast({ type: "success", title: "检索索引已更新", description: file.name });
      }
    } catch (error) {
      if (activeProject.current === project.id)
        fail(error, kind === "parse" ? "重新解析失败" : "重建索引失败");
    } finally {
      await loadTree(project.id).catch((error: unknown) => fail(error, "刷新失败"));
      setRepair((pending) => (pending === action ? null : pending));
    }
  }

  // 删除先落软删，在通知消失前可以撤回。
  function remove(item: FileNode) {
    if (!project) return;
    const projectId = project.id;
    // 名字太长会在通知里折成两行并断开单词，先截断到一行
    const shortName = item.name.length > 16 ? `${item.name.slice(0, 16)}…` : item.name;
    api
      .deleteFile(item.id)
      .then(async () => {
        if (readingRef.current?.id === item.id) openFile(null);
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
          {/* 导航轨常驻保留键盘焦点。会话首次打开后持续挂载，保留流与草稿。 */}
          <aside className="card shelfCard" data-shelf={shelf} aria-label="文件与会话">
            <ShelfRail
              shelf={shelf}
              onChange={changeShelf}
              settingsOpen={settingsOpen}
              onOpenSettings={() => setSettingsOpen(true)}
            />
            <div className="shelfPanes">
              <div className="shelfPane" hidden={shelf === "sessions"}>
                <SidePanel
                  projects={projects}
                  project={project}
                  tree={tree}
                  nodes={nodes}
                  readingId={current?.id ?? null}
                  expanded={expanded}
                  uploadDir={uploadDir}
                  busy={busy}
                  onExpandedChange={setExpanded}
                  onPickFolder={setUploadDir}
                  onOpenFile={openFile}
                  onSwitchProject={(next) => void switchProject(next)}
                  onCreateProject={createProject}
                  onCreateDir={createDir}
                  onRenameDir={renameDir}
                  onRemoveDir={removeDir}
                  onUpload={(files, dirId) => void upload(files, dirId)}
                  onPapers={openPapers}
                  onQueue={(trigger) => setLibrary({ view: "queue", trigger })}
                  onMove={(file, dirId) => void move(file, dirId)}
                  onRefresh={refreshTree}
                  onRename={rename}
                  onRemove={remove}
                />
              </div>
              <div className="shelfPane" hidden={shelf !== "sessions"}>
                <SessionsPanel
                  onPapers={openPapers}
                  active={shelf === "sessions"}
                  hasProject={project !== null}
                  projectId={project?.id ?? null}
                  sessions={sessions.sessions}
                  session={sessions.selected}
                  messages={sessions.messages}
                  files={tree.files}
                  paper={current}
                  chatScope={chatScope}
                  onChatScopeChange={setChatScope}
                  chatMode={chatMode}
                  onChatModeChange={(next) => {
                    setVisualConsentFor(null);
                    setChatMode(next);
                  }}
                  onSaveMemory={sessions.saveMemory}
                  modelIds={modelIds}
                  modelId={modelId}
                  respond={respond}
                  onApprovalDecision={handleApprovalDecision}
                  onSelect={(id) => {
                    setVisualConsentFor(null);
                    sessions.select(id);
                  }}
                  onCreate={() => {
                    setVisualConsentFor(null);
                    void sessions.create();
                  }}
                  onRefSelect={(target) => void jumpToRef(target)}
                  onModel={(nextModel) => {
                    setVisualConsentFor(null);
                    setModelId(nextModel);
                  }}
                  preferences={{ effort }}
                  onPrefs={(next) => setEffort(next.effort)}
                  onOpenSettings={() => setSettingsOpen(true)}
                  skillsRefreshKey={skillsRefreshKey}
                  readerPage={readerPage}
                  notesMeta={notesMeta}
                  attachedSelection={attachedSelection}
                  attachedMarks={attachedMarks}
                  visualConsent={visualConsent}
                  modelSupportsVision={modelSupportsVision}
                  onVisualConsentChange={(next) =>
                    setVisualConsentFor(next ? visualConsentKey : null)
                  }
                  onRemoveSelection={() => handleSelectRegion(null)}
                  onRemoveMark={handleRemoveMark}
                  onClearReadingContext={handleClearReadingContext}
                  onLocateSelection={handleLocateSelection}
                  onLocatePreview={handleLocatePreview}
                  onStudioApplied={handleStudioApplied}
                  onReloadStudioLayer={handleReloadStudioLayer}
                  draftRequest={draftRequest}
                  onTurnDispatched={() => setVisualConsentFor(null)}
                  onVerifySession={sessions.refreshMessages}
                />
              </div>
            </div>
          </aside>
        </ResizablePanel>

        <ResizablePanel id="reader" label="阅读区" defaultSize={54} minSize={380}>
          <ReaderPanel
            start={
              <ReadingStart
                key={project?.id}
                project={project}
                files={tree.files}
                busy={busy}
                upload={(files) => void upload(files, null)}
                open={openFile}
                create={createProject}
              />
            }
            reading={current}
            blocks={blocks}
            loadFailed={outlineRequest !== null && outlineFailure === outlineRequest}
            src={current ? api.fileUrl(current.id) : ""}
            viewerRef={viewer}
            revealPdf={revealPdf}
            onViewportReady={viewportReady}
            highlight={highlight}
            metaHidden={metaHidden}
            onShowMeta={() => setExpandRequest({ id: "meta" })}
            studioRef={studioRef}
            onPageChange={handleReaderPageChange}
            onNotesMetaChange={setNotesMeta}
            attachedSelection={attachedSelection}
            onSelectRegion={handleSelectRegion}
            attachedMarks={attachedMarks}
            onToggleAttachedMark={handleToggleAttachedMark}
            onPruneAttachedMarks={handlePruneAttachedMarks}
            onDraftInChat={handleDraftInChat}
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
            summary={
              <ProjectOverview
                files={tree.files}
                sessions={sessions.sessions}
                onSession={(id) => {
                  sessions.select(id);
                  changeShelf("sessions");
                }}
              />
            }
            reading={current}
            blocks={blocks}
            outlineFailed={outlineRequest !== null && outlineFailure === outlineRequest}
            onReloadOutline={() => setOutlineAttempt((n) => n + 1)}
            repair={repair}
            onRepair={(file, kind) => void repairFile(file, kind)}
            rows={rows}
            activeKey={activeKey}
            onRename={rename}
            onRemove={remove}
            onJumpOutline={jumpOutline}
          />
        </ResizablePanel>
      </ResizablePanels>
      <SettingsDialog
        project={project}
        open={settingsOpen}
        onOpenChange={handleSettingsOpenChange}
        modelId={modelId}
        onModelId={setModelId}
        effort={effort}
        onPrefs={(next) => setEffort(next.effort)}
      />
      {library && project && (
        <LibraryDialog
          key={project.id}
          project={project}
          tree={tree}
          request={library}
          onRefresh={refreshTree}
          onClose={() => setLibrary(null)}
        />
      )}
      {prompt && <PromptDialog key={prompt.id} request={prompt} onClose={() => setPrompt(null)} />}
    </div>
  );
}
