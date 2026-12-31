(function () {
  "use strict";

  var STORAGE_KEY = "folio-study-reader-v1";
  var SVG_NS = "http://www.w3.org/2000/svg";

  var TOPIC_LABELS = {
    retrieval: "检索与上下文",
    evaluation: "评测与审计",
    memory: "记忆与学习",
    backend: "后台链路",
    runtime: "调度与运行",
    contract: "数据契约"
  };

  var STATUS_LABELS = {
    observed: "已实测",
    archived: "已归档",
    not_run: "未实测"
  };

  var KIND_LABELS = {
    frozen_case: "冻结单题回放",
    preregistered_holdout: "预登记独立确认集",
    aggregate_audit: "跨套件汇总审计",
    archive_note: "归档复盘说明",
    preregistered_paired: "预登记配对对照",
    synthetic_regression: "合成回归测试",
    archive_audit: "历史报告核验",
    preregistered_pilot: "预登记小样本试点",
    synthetic_mechanism_observation: "合成任务机制观察",
    partial_online_field_observation: "不完整在线配对记录",
    paired_parse: "同批文档配对解析记录",
    paired_parse_recovery: "本地解析恢复配对记录",
    synthetic_replay: "合成事件离线回放",
    stub_review: "模拟替身摘要复核",
    paired_selection: "本地同题集合对照",
    reviewed_runtime_observation: "已审运行记录",
    routing_diagnostic: "工具路由的小范围诊断",
    paired_steering: "追加指令配对对照",
    static_replay_observation: "静态小样本离线回放观察",
    synthetic_protocol_observation: "合成续接协议观察",
    paired_synthetic_projection_observation: "合成历史配对投影观察",
    paired_online_synthetic_observation: "真实模型合成请求配对观察",
    sandbox_diagnostic_observation: "沙箱停机诊断",
    mechanism_observation: "运行机制记录",
    pure_function_observation: "纯函数边界验证观察",
    registered_local_observation: "预登记的本地对照观察"
  };

  var EXEC_LABELS = {
    live_model_on_synthetic: "真实模型在合成数据上执行",
    live_model_on_public: "真实模型在公开数据上执行",
    frozen_replay: "冻结归档回放",
    local_execution: "本地执行",
    mixed_suites: "多套件混合来源",
    strict_window: "严格预算内的证据留存",
    synthetic_asgi: "本地模拟模型与真实服务接口",
    marker_and_state: "标记与最终状态核对",
    isolated_cli: "隔离命令行模型",
    provider_recorded_online: "服务商记录的在线模型调用",
    local_http_sse_synthetic_model_sqlite: "本机 HTTP、SSE 与 SQLite 模拟环境",
    synthetic_loopback: "本机回环替身执行",
    local_synthetic_diagnostic: "本地合成小范围诊断执行",
    local_synthetic_http_sse: "本机合成 HTTP 与 SSE 流程",
    local_graph_preprocessing: "本地图状态预处理执行",
    local_synthetic_execution: "本地纯函数合成数据执行",
    online_api: "在线外部接口单次查询"
  };

  var GRADING_LABELS = {
    deterministic_rules: "确定性规则判定",
    structured_findings: "逐条核对冻结记录",
    reference_agreement: "与预标逐项核对",
    blind_model_pair: "两个模型独立匿名评审",
    interval_containment: "半开区间包含判定",
    coordinate_rule: "坐标规则判定",
    control_review: "负控逐项审查",
    strict_window: "严格预算内的证据留存",
    synthetic_asgi: "本地模拟模型与真实服务接口",
    marker_and_state: "标记与最终状态核对",
    isolated_cli: "隔离命令行模型",
    local_execution: "本地执行",
    conditional_per_arm_registered_expectations: "按组核对预登记条件",
    tool_preamble_reinjection: "工具前导与追踪校验",
    recorded_field_pass: "已记录预设字段通过判定",
    checkpoint_counts_and_mechanism_boundaries: "检查点计数与机制边界核对",
    segment_match: "解析片段匹配核对",
    strict_segment_and_page_counts: "严格片段与内容页分项计数",
    exact_set: "集合精确匹配",
    review_summary: "审阅摘要字段核对",
    reviewed_status: "分组评审状态统计",
    plan_membership: "计划工具包含判定",
    protocol: "协议层规则与回退建议评审",
    static_prompt_assessment: "静态提示材料盲式评估",
    received_and_applied_order: "接收与实际采用次序核对",
    fixed_anchor_visibility: "固定锚点内容可见性核对",
    tool_choice_and_reported_usage: "工具选择与服务端报告用量核对",
    error_and_output_budget: "异常终态与输出预算分项核对",
    marked_reads_and_display_gate: "标记读取与展示拦截核对",
    shape_binding_and_approval_gate: "形状绑定与审批拦截核对",
    boundary_and_anchor_indices: "切分边界与锚点位置核对",
    append_scope_and_preview_counts: "追加范围收窄与预演计数",
    catalog_receipts_and_readonly_selection: "目录回执与只读选择分项核对",
    writes_replay_and_read_scope: "写入重放与读取范围分项计数",
    selected_edit_and_version: "逐条修改采纳与版本核对",
    source_receipt: "外部候选来源回执核对",
    sdk_checks_by_mode: "按会话模式核对 SDK 检查项",
    source_content_hash_pairs: "来源内容指纹配对核对",
    qualification_and_revision: "生效资格与修订记录核对",
    row_categories: "解析差异分类",
    missing_image_stop: "缺镜像停机校验",
    paired_window_visibility: "配对窗口内标记可见性核对",
    next_action: "单步后续动作选择判定",
    memory_exact_pair: "对象与数值成对匹配"
  };

  var INTENT_LABELS = {
    history_only: "仅作历史复盘，不作上线依据"
  };

  var WINDOW_LABELS = {
    full: "原窗",
    prefix: "靠前裁剪",
    query: "贴近提问",
    semantic: "语义窗口",
    center: "等长居中"
  };

  var STEP_LABELS = {
    passed: "执行通过",
    failed: "执行失败",
    skipped: "跳过步骤",
    errors: "执行异常"
  };

  var COVERAGE_LABELS = {
    total_trials: "总覆盖题次",
    negative_controls: "负控题次",
    measurement_only: "仅度量项",
    excluded: "排除项",
    unknown_judgment: "判定未知",
    missing_result: "结果缺失",
    human_review: "人工复核"
  };

  var FINDING_LABELS = {
    satisfied: "符合预期",
    failed: "任务失败",
    excluded: "排除项",
    unverified: "待核实",
    detected: "检出异常",
    missing_result: "结果缺失"
  };

  var VARIANT_LABELS = {
    bm25: "BM25（独立词法对照）",
    rrf_03_07: "RRF（0.3 / 0.7 融合）"
  };

  var CORPUS_METRIC_LABELS = {
    unique_cases: "独立题数",
    trials: "题次",
    eligible_cases: "可评估题数",
    complete_cases: "整题完整命中",
    eligible_spans: "可评估片段数",
    complete_spans: "片段完整命中",
    unknown_judgment_cases: "判定未知题数",
    missing_unknown_cases: "缺测或未知题数"
  };

  /* ---------- Safe DOM Helpers ---------- */

  function isPlainObject(v) {
    return v !== null && typeof v === "object" && !Array.isArray(v);
  }

  function clearEl(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        var v = attrs[k];
        if (v === null || v === undefined || v === false) continue;
        if (k === "className") {
          node.className = v;
        } else if (k === "text") {
          node.textContent = String(v);
        } else if (k === "hidden") {
          node.hidden = Boolean(v);
        } else if (k === "disabled") {
          node.disabled = Boolean(v);
        } else if (k === "value") {
          node.value = String(v);
        } else {
          node.setAttribute(k, v === true ? "" : String(v));
        }
      }
    }
    if (children !== undefined && children !== null) {
      appendChildren(node, children);
    }
    return node;
  }

  function appendChildren(parent, children) {
    if (Array.isArray(children)) {
      for (var i = 0; i < children.length; i++) {
        appendChildren(parent, children[i]);
      }
    } else if (children instanceof Node) {
      parent.appendChild(children);
    } else if (children !== null && children !== undefined && children !== false) {
      parent.appendChild(document.createTextNode(String(children)));
    }
  }

  function svgEl(tag, attrs, children) {
    var node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        var v = attrs[k];
        if (v === null || v === undefined || v === false) continue;
        if (k === "text") {
          node.textContent = String(v);
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    if (children !== undefined && children !== null) {
      appendChildren(node, children);
    }
    return node;
  }

  function appendHighlightedText(parent, text, query) {
    var source = String(text || "");
    var q = String(query || "").trim();
    if (!q) {
      parent.appendChild(document.createTextNode(source));
      return;
    }
    var lowerSource = source.toLowerCase();
    var lowerQ = q.toLowerCase();
    var pos = 0;
    var idx = lowerSource.indexOf(lowerQ, pos);
    if (idx === -1) {
      parent.appendChild(document.createTextNode(source));
      return;
    }
    while (idx !== -1) {
      if (idx > pos) {
        parent.appendChild(document.createTextNode(source.slice(pos, idx)));
      }
      parent.appendChild(el("mark", { text: source.slice(idx, idx + q.length) }));
      pos = idx + q.length;
      idx = lowerSource.indexOf(lowerQ, pos);
    }
    if (pos < source.length) {
      parent.appendChild(document.createTextNode(source.slice(pos)));
    }
  }

  function firstSentence(text, maxLen) {
    var s = String(text || "").trim().replace(/\s+/g, " ");
    if (!s) return "";
    var match = s.match(/^[^。！？!?\n]{4,}/);
    var head = match ? match[0] : s;
    var limit = maxLen || 28;
    if (head.length > limit) {
      return head.slice(0, limit) + "…";
    }
    return head;
  }

  function formatNumber(val) {
    if (typeof val === "number" && Number.isFinite(val)) {
      return String(val);
    }
    return String(val === null || val === undefined ? "—" : val);
  }

  function formatReadingLabel(rawLabel) {
    var s = String(rawLabel || "").trim();
    if (!s) return "";
    var parentMatch = s.match(/^parent_(\d+)$/i);
    if (parentMatch) {
      return "父块目标 " + parentMatch[1] + " 字符";
    }
    return s;
  }

  function hasLeadingNumber(text) {
    var s = String(text || "").trim();
    return /^(\d+\s*[.、)）:：\-—]|[A-Za-z]\s*[.、)）]|[①②③④⑤⑥⑦⑧⑨⑩]|第[一二三四五六七八九十\d]+[章节步篇]|方案\s*[A-Za-z\d])/.test(s);
  }

  function normalizeText(text) {
    return String(text || "").replace(/\s+/g, " ").trim();
  }

  function topicLabel(topic) {
    return TOPIC_LABELS[topic] || String(topic || "未分类");
  }

  function prefersReducedMotion() {
    return Boolean(
      window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  }

  function isNarrowViewport() {
    return window.innerWidth <= 919;
  }

  function safeDecodeHash(raw) {
    var str = String(raw || "").replace(/^#/, "");
    if (!str) return "";
    try {
      return decodeURIComponent(str);
    } catch (_) {
      return str;
    }
  }

  function encodeAnchorId(id) {
    if (/^[A-Za-z0-9_.:-]+$/.test(id)) {
      return id;
    }
    return encodeURIComponent(id);
  }

  /* ---------- Storage with In-Memory Fallback ---------- */

  var memoryStore = {
    read: [],
    lastId: null,
    collapsedGroups: [],
    sidebarCollapsed: false
  };

  function loadStore() {
    try {
      var raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return cloneStore(memoryStore);
      var parsed = JSON.parse(raw);
      if (!isPlainObject(parsed)) return cloneStore(memoryStore);
      return {
        read: Array.isArray(parsed.read) ? parsed.read.filter(function (x) { return typeof x === "string"; }) : [],
        lastId: typeof parsed.lastId === "string" ? parsed.lastId : null,
        collapsedGroups: Array.isArray(parsed.collapsedGroups) ? parsed.collapsedGroups.filter(function (x) { return typeof x === "string"; }) : [],
        sidebarCollapsed: Boolean(parsed.sidebarCollapsed)
      };
    } catch (_) {
      return cloneStore(memoryStore);
    }
  }

  function cloneStore(s) {
    return {
      read: s.read.slice(),
      lastId: s.lastId,
      collapsedGroups: s.collapsedGroups.slice(),
      sidebarCollapsed: Boolean(s.sidebarCollapsed)
    };
  }

  function saveStore(data) {
    memoryStore = cloneStore(data);
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(memoryStore));
    } catch (_) {
      /* Memory fallback already updated */
    }
  }

  /* ---------- Payload & State ---------- */

  function parsePayload() {
    var scriptEl = document.getElementById("study-payload");
    if (!scriptEl) {
      return { ok: false, error: "未找到数据载体。", nodes: [], evidence: {}, titles: {}, glossary: [], quiz: {}, display: {} };
    }
    var rawText = (scriptEl.textContent || "").trim();
    if (!rawText || rawText === "__STUDY_JSON__") {
      return { ok: false, error: "当前为未注入数据的模板文件，请由构建脚本合成后再打开。", nodes: [], evidence: {}, titles: {}, glossary: [], quiz: {}, display: {} };
    }
    try {
      var parsed = JSON.parse(rawText);
      if (!isPlainObject(parsed)) {
        return { ok: false, error: "数据格式无效。", nodes: [], evidence: {}, titles: {}, glossary: [], quiz: {}, display: {} };
      }
      return {
        ok: true,
        error: null,
        schema: parsed.schema || 1,
        nodes: Array.isArray(parsed.nodes) ? parsed.nodes.filter(isPlainObject) : [],
        evidence: isPlainObject(parsed.evidence) ? parsed.evidence : {},
        titles: isPlainObject(parsed.titles) ? parsed.titles : {},
        glossary: Array.isArray(parsed.glossary)
          ? parsed.glossary.filter(function (g) { return isPlainObject(g) && typeof g.term === "string" && g.term.trim() && typeof g.definition === "string"; })
          : [],
        quiz: isPlainObject(parsed.quiz) ? parsed.quiz : {},
        display: isPlainObject(parsed.display) ? parsed.display : {}
      };
    } catch (_) {
      return { ok: false, error: "数据解析失败，请检查注入的 JSON 内容。", nodes: [], evidence: {}, titles: {}, glossary: [], quiz: {}, display: {} };
    }
  }

  var payload = parsePayload();
  var persisted = loadStore();

  var state = {
    readSet: new Set(persisted.read),
    collapsedGroups: new Set(persisted.collapsedGroups),
    sidebarCollapsed: Boolean(persisted.sidebarCollapsed),
    unreadOnly: false,
    topicFilter: "all",
    searchQuery: "",
    isComposing: false,
    active: null, /* { type: 'node'|'article', id: string, anchorId: string|null } */
    initialId: null,
    dagExpanded: false,
    drawerTrigger: null,
    lastModalTrigger: null,
    pendingMatch: null,
    inPrintMode: false,
    printOpenedDetails: [],
    resetConfirmTimer: null
  };

  /* ---------- Indexes ---------- */

  var nodesById = new Map();
  var childrenById = new Map();
  var depthById = new Map();

  function resolveNodeTitle(node) {
    if (typeof payload.titles[node.id] === "string" && payload.titles[node.id].trim()) {
      return payload.titles[node.id].trim();
    }
    return topicLabel(node.topic) + " · 第 " + (payload.nodes.indexOf(node) + 1) + " 节";
  }

  function buildNodeIndexes() {
    for (var i = 0; i < payload.nodes.length; i++) {
      var n = payload.nodes[i];
      if (typeof n.id !== "string" || !n.id) continue;
      nodesById.set(n.id, n);
      childrenById.set(n.id, []);
    }
    for (var j = 0; j < payload.nodes.length; j++) {
      var node = payload.nodes[j];
      var parents = Array.isArray(node.parents) ? node.parents : [];
      var maxParentDepth = -1;
      for (var p = 0; p < parents.length; p++) {
        var pid = parents[p];
        if (childrenById.has(pid)) {
          childrenById.get(pid).push(node.id);
        }
        if (depthById.has(pid)) {
          var pd = depthById.get(pid);
          if (pd > maxParentDepth) maxParentDepth = pd;
        }
      }
      depthById.set(node.id, maxParentDepth + 1);
    }
  }

  var articles = [];
  var articlesBySlug = new Map();
  var anchorToArticleSlug = new Map();

  function buildArticleIndexes() {
    var host = document.getElementById("study-articles-host");
    if (!host) return;
    var els = host.querySelectorAll("[data-study-article]");
    for (var i = 0; i < els.length; i++) {
      var art = els[i];
      var slug = (art.getAttribute("data-study-article") || art.id || ("article-" + (i + 1))).trim();
      if (!slug || articlesBySlug.has(slug)) continue;
      if (!art.id) art.id = slug;
      var heading = art.querySelector("h1, h2, h3");
      var title = (art.getAttribute("data-title") || (heading ? heading.textContent : "") || slug).trim();
      var group = (art.getAttribute("data-group") || "专题归档").trim();
      art.hidden = true;
      var textContent = (art.textContent || "").replace(/\s+/g, " ").trim();
      var record = {
        slug: slug,
        title: title,
        group: group,
        el: art,
        searchText: title + " " + group + " " + textContent
      };
      articles.push(record);
      articlesBySlug.set(slug, record);
      anchorToArticleSlug.set(slug, slug);
      if (art.id) anchorToArticleSlug.set(art.id, slug);

      var anchors = art.querySelectorAll("[id], a[name]");
      for (var k = 0; k < anchors.length; k++) {
        var anchorEl = anchors[k];
        var aid = anchorEl.getAttribute("id") || anchorEl.getAttribute("name");
        if (aid && !anchorToArticleSlug.has(aid)) {
          anchorToArticleSlug.set(aid, slug);
        }
      }
    }
    if (articles.length > 0) {
      host.classList.add("has-articles");
    }
  }

  var readingOrder = [];

  function buildReadingOrder() {
    readingOrder = [];
    for (var i = 0; i < payload.nodes.length; i++) {
      var n = payload.nodes[i];
      if (!n.id) continue;
      readingOrder.push({
        type: "node",
        id: n.id,
        title: resolveNodeTitle(n),
        groupKey: "topic:" + (n.topic || "other"),
        groupLabel: topicLabel(n.topic),
        number: i + 1,
        status: n.status || (n.evidence ? "observed" : "not_run")
      });
    }
    for (var j = 0; j < articles.length; j++) {
      var a = articles[j];
      readingOrder.push({
        type: "article",
        id: a.slug,
        title: a.title,
        groupKey: "article:" + a.group,
        groupLabel: a.group,
        number: readingOrder.length + 1,
        status: "article"
      });
    }
  }

  function buildNodeSearchText(node) {
    var parts = [
      resolveNodeTitle(node),
      topicLabel(node.topic),
      node.problem,
      node.decision,
      node.reason,
      node.verification,
      node.failure,
      node.retest,
      node.conclusion
    ];
    if (Array.isArray(node.options)) {
      parts = parts.concat(node.options);
    }
    if (node.evidence && payload.evidence[node.evidence]) {
      var ev = payload.evidence[node.evidence];
      parts.push(node.evidence, ev.version, KIND_LABELS[ev.kind] || ev.kind);
      if (Array.isArray(ev.tags)) parts = parts.concat(ev.tags);
      if (isPlainObject(ev.refs)) parts = parts.concat(Object.keys(ev.refs));
      var disp = payload.display[node.evidence];
      if (isPlainObject(disp)) {
        parts.push(disp.label, disp.scope, disp.note);
        if (Array.isArray(disp.readings)) {
          for (var r = 0; r < disp.readings.length; r++) {
            var rd = disp.readings[r];
            if (isPlainObject(rd)) {
              parts.push(rd.label, formatReadingLabel(rd.label), rd.value, rd.unit, rd.note);
            }
          }
        }
        if (Array.isArray(disp.series)) {
          for (var s = 0; s < disp.series.length; s++) {
            var pt = disp.series[s];
            if (isPlainObject(pt)) {
              parts.push(pt.label, formatReadingLabel(pt.label), pt.value, pt.unit);
            }
          }
        }
      }
    }
    parts.push(node.id);
    return parts.filter(function (x) { return x !== null && x !== undefined && String(x).trim() !== ""; }).join(" ");
  }

  /* ---------- DOM References ---------- */

  var els = {
    skipLink: document.querySelector(".skip-link"),
    topbar: document.querySelector(".topbar"),
    workspace: document.getElementById("workspace"),
    sidebar: document.getElementById("sidebar"),
    drawerBackdrop: document.getElementById("drawer-backdrop"),
    btnSidebarToggle: document.getElementById("btn-sidebar-toggle"),
    btnDrawerClose: document.getElementById("btn-drawer-close"),
    btnSearchFocus: document.getElementById("btn-search-focus"),
    btnGlossary: document.getElementById("btn-glossary"),
    btnPrint: document.getElementById("btn-print"),
    topbarContext: document.getElementById("topbar-context"),
    progressLabel: document.getElementById("progress-label"),
    progressBar: document.getElementById("progress-bar"),
    progressBarFill: document.getElementById("progress-bar-fill"),
    searchInput: document.getElementById("search-input"),
    searchClear: document.getElementById("search-clear"),
    filterStrip: document.getElementById("filter-strip"),
    searchStatus: document.getElementById("search-status"),
    searchResults: document.getElementById("search-results"),
    tocNav: document.getElementById("toc-nav"),
    btnUnreadFilter: document.getElementById("btn-unread-filter"),
    btnResetRead: document.getElementById("btn-reset-read"),
    mainContent: document.getElementById("main-content"),
    articleHeaderBar: document.getElementById("article-header-bar"),
    nodeView: document.getElementById("node-view"),
    articlesHost: document.getElementById("study-articles-host"),
    chapterPager: document.getElementById("chapter-pager"),
    evidenceRail: document.getElementById("evidence-rail"),
    printBook: document.getElementById("print-book"),
    printAppendix: document.getElementById("print-appendix"),
    glossaryModal: document.getElementById("glossary-modal"),
    glossarySearch: document.getElementById("glossary-search"),
    glossaryList: document.getElementById("glossary-list"),
    btnGlossaryClose: document.getElementById("btn-glossary-close"),
    liveRegion: document.getElementById("live-region")
  };

  function announce(msg) {
    if (!els.liveRegion) return;
    els.liveRegion.textContent = "";
    window.setTimeout(function () {
      els.liveRegion.textContent = String(msg || "");
    }, 20);
  }

  /* ---------- Sidebar & Progress ---------- */

  function persistState() {
    saveStore({
      read: Array.from(state.readSet),
      lastId: state.active ? state.active.id : persisted.lastId,
      collapsedGroups: Array.from(state.collapsedGroups),
      sidebarCollapsed: state.sidebarCollapsed
    });
  }

  function updateProgressUI() {
    var total = readingOrder.length;
    var readCount = 0;
    for (var i = 0; i < readingOrder.length; i++) {
      if (state.readSet.has(readingOrder[i].id)) readCount++;
    }
    els.progressLabel.textContent = readCount + " / " + total;
    var pct = total > 0 ? Math.round((readCount / total) * 100) : 0;
    els.progressBar.setAttribute("aria-valuenow", String(pct));
    els.progressBarFill.style.width = pct + "%";
  }

  function renderFilterStrip() {
    clearEl(els.filterStrip);
    var groups = new Map();
    readingOrder.forEach(function (item) {
      groups.set(item.groupKey, item.groupLabel);
    });
    els.filterStrip.appendChild(el("option", { value: "all", text: "全部章节" }));
    groups.forEach(function (label, key) {
      els.filterStrip.appendChild(el("option", { value: key, text: label }));
    });
    els.filterStrip.value = state.topicFilter;
    els.filterStrip.disabled = groups.size <= 1;
  }

  function makeReadIcon() {
    return svgEl("svg", { viewBox: "0 0 16 16", width: 16, height: 16, "aria-hidden": "true" }, [
      svgEl("circle", { cx: 8, cy: 8, r: 6.5, fill: "none", stroke: "currentColor", "stroke-width": 1.3 }),
      svgEl("path", { d: "M5.2 8.2l2 2 3.8-4", fill: "none", stroke: "currentColor", "stroke-width": 1.5, "stroke-linecap": "round", "stroke-linejoin": "round" })
    ]);
  }

  function makeChevronIcon() {
    return svgEl("svg", { class: "toc-chevron", viewBox: "0 0 12 12", width: 11, height: 11, "aria-hidden": "true" }, [
      svgEl("path", { d: "M2.5 4.2L6 7.8l3.5-3.6", fill: "none", stroke: "currentColor", "stroke-width": 1.5, "stroke-linecap": "round", "stroke-linejoin": "round" })
    ]);
  }

  function renderTOC() {
    clearEl(els.tocNav);
    var groupMap = new Map();
    var groupOrder = [];

    for (var i = 0; i < readingOrder.length; i++) {
      var item = readingOrder[i];
      if (state.topicFilter !== "all" && item.groupKey !== state.topicFilter) continue;
      if (state.unreadOnly && state.readSet.has(item.id)) continue;
      if (!groupMap.has(item.groupKey)) {
        groupMap.set(item.groupKey, { key: item.groupKey, label: item.groupLabel, items: [] });
        groupOrder.push(item.groupKey);
      }
      groupMap.get(item.groupKey).items.push(item);
    }

    if (groupOrder.length === 0) {
      var emptyWrap = el("div", { className: "search-empty" }, [
        el("p", { text: state.unreadOnly ? "当前筛选下已全部读完。" : "当前筛选下暂无条目。" })
      ]);
      var resetBtn = el("button", { type: "button", className: "action-btn action-btn-subtle", text: "显示全部书目" });
      resetBtn.addEventListener("click", function () {
        state.topicFilter = "all";
        state.unreadOnly = false;
        els.btnUnreadFilter.setAttribute("aria-pressed", "false");
        renderFilterStrip();
        renderSearchResults();
      });
      emptyWrap.appendChild(resetBtn);
      els.tocNav.appendChild(emptyWrap);
      return;
    }

    for (var g = 0; g < groupOrder.length; g++) {
      (function (group) {
        var isCollapsed = state.collapsedGroups.has(group.key);
        var listId = "toc-group-" + g;
        var section = el("div", { className: "toc-group" });
        var toggle = el("button", {
          type: "button",
          className: "toc-group-toggle",
          "aria-expanded": isCollapsed ? "false" : "true",
          "aria-controls": listId
        }, [
          el("span", { className: "toc-group-left" }, [
            el("span", { text: group.label }),
            makeChevronIcon()
          ]),
          el("span", { className: "toc-group-count", text: String(group.items.length) })
        ]);

        var ul = el("ul", { className: "toc-list", id: listId, hidden: isCollapsed });

        toggle.addEventListener("click", function () {
          var nextCollapsed = !state.collapsedGroups.has(group.key);
          if (nextCollapsed) {
            state.collapsedGroups.add(group.key);
          } else {
            state.collapsedGroups.delete(group.key);
          }
          toggle.setAttribute("aria-expanded", nextCollapsed ? "false" : "true");
          ul.hidden = nextCollapsed;
          persistState();
        });

        for (var j = 0; j < group.items.length; j++) {
          var item = group.items[j];
          var isRead = state.readSet.has(item.id);
          var isActive = Boolean(state.active && state.active.id === item.id);
          var link = el("a", {
            className: "toc-link" + (isRead ? " is-read" : ""),
            href: "#" + encodeAnchorId(item.id),
            "aria-current": isActive ? "page" : null
          }, [
            el("span", {
              className: "toc-status-dot",
              "aria-label": isRead ? "已读" : "未读"
            }, [isRead ? makeReadIcon() : String(item.number).padStart(2, "0")]),
            el("span", { className: "toc-link-body" }, [
              el("span", { className: "toc-link-title", text: item.title }),
              item.status === "not_run" ? el("span", { className: "toc-link-tag", text: "未测" }) : null
            ])
          ]);
          ul.appendChild(el("li", { className: "toc-item" }, [link]));
        }

        section.appendChild(toggle);
        section.appendChild(ul);
        els.tocNav.appendChild(section);
      })(groupMap.get(groupOrder[g]));
    }
  }

  function extractSnippet(text, query) {
    var clean = normalizeText(text);
    var idx = clean.toLowerCase().indexOf(query.toLowerCase());
    if (idx === -1) return clean.slice(0, 72) + (clean.length > 72 ? "…" : "");
    var start = Math.max(0, idx - 22);
    var end = Math.min(clean.length, idx + query.length + 46);
    return (start > 0 ? "…" : "") + clean.slice(start, end) + (end < clean.length ? "…" : "");
  }

  var ARTICLE_BLOCK_SELECTOR = "h1, h2, h3, h4, h5, h6, p, li, dt, dd, blockquote, pre, tr, figcaption, summary";

  function getArticleCandidateBlocks(artEl) {
    if (!artEl) return [];
    var raw = artEl.querySelectorAll(ARTICLE_BLOCK_SELECTOR);
    var list = [];
    for (var i = 0; i < raw.length; i++) {
      if (raw[i].closest(".print-article-header")) continue;
      list.push(raw[i]);
    }
    return list;
  }

  function getValidAnchorIdOnElement(art, node) {
    if (!node || node === art.el) return null;
    var aid = node.getAttribute("id") || (node.tagName && node.tagName.toLowerCase() === "a" ? node.getAttribute("name") : null);
    if (aid && anchorToArticleSlug.get(aid) === art.slug) {
      var found = findAnchorElement(art.el, aid);
      if (found === node) return aid;
    }
    return null;
  }

  function findNearestAnchorId(art, targetEl) {
    if (!art || !targetEl || !art.el.contains(targetEl)) return art ? art.slug : "";
    var own = getValidAnchorIdOnElement(art, targetEl);
    if (own) return own;

    var innerAnchor = targetEl.querySelector("[id], a[name]");
    if (innerAnchor) {
      var innerId = getValidAnchorIdOnElement(art, innerAnchor);
      if (innerId) return innerId;
    }

    var cur = targetEl;
    while (cur && cur !== art.el) {
      var ancId = getValidAnchorIdOnElement(art, cur);
      if (ancId) return ancId;

      var prev = cur.previousElementSibling;
      while (prev) {
        if (!prev.classList.contains("print-article-header")) {
          var prevOwn = getValidAnchorIdOnElement(art, prev);
          if (prevOwn) return prevOwn;
          var prevHeadings = prev.querySelectorAll("h1[id], h2[id], h3[id], h4[id]");
          if (prevHeadings.length > 0) {
            var lastH = getValidAnchorIdOnElement(art, prevHeadings[prevHeadings.length - 1]);
            if (lastH) return lastH;
          }
        }
        prev = prev.previousElementSibling;
      }
      cur = cur.parentNode;
    }
    return art.slug;
  }

  function findNearestSectionTitle(art, targetEl) {
    if (!art || !targetEl || !art.el.contains(targetEl)) return "";
    var cur = targetEl;
    while (cur && cur !== art.el) {
      if (cur.tagName && cur.tagName.toLowerCase() === "details") {
        var sum = cur.querySelector(":scope > summary");
        if (sum && sum !== targetEl) {
          var sumText = normalizeText(sum.textContent);
          if (sumText) return firstSentence(sumText, 18);
        }
      }
      var prev = cur.previousElementSibling;
      while (prev) {
        if (!prev.classList.contains("print-article-header")) {
          if (/^H[2-4]$/.test(prev.tagName)) {
            var hText = normalizeText(prev.textContent);
            if (hText) return firstSentence(hText, 18);
          }
          var nestedH = prev.querySelectorAll("h2, h3, h4");
          if (nestedH.length > 0) {
            var nhText = normalizeText(nestedH[nestedH.length - 1].textContent);
            if (nhText) return firstSentence(nhText, 18);
          }
        }
        prev = prev.previousElementSibling;
      }
      cur = cur.parentNode;
    }
    return "";
  }

  function findArticleMatches(art, query, maxHits) {
    var lowerQ = query.toLowerCase();
    var limit = maxHits || 4;
    var blocks = getArticleCandidateBlocks(art.el);
    var rawHits = [];

    for (var i = 0; i < blocks.length; i++) {
      var blk = blocks[i];
      var text = normalizeText(blk.textContent);
      if (!text) continue;
      if (text.toLowerCase().indexOf(lowerQ) !== -1) {
        rawHits.push({ el: blk, blockIndex: i, text: text });
      }
    }

    /* Prefer innermost matching block so outer containers do not shadow exact paragraph/row */
    var specific = [];
    for (var j = 0; j < rawHits.length; j++) {
      var cand = rawHits[j];
      var hasChildHit = false;
      for (var k = j + 1; k < rawHits.length; k++) {
        if (cand.el.contains(rawHits[k].el)) {
          hasChildHit = true;
          break;
        }
      }
      if (!hasChildHit) {
        specific.push(cand);
      }
    }

    /* Fallback to TextNode TreeWalker when matching text sits directly in a container without block tags */
    if (specific.length === 0) {
      var walker = document.createTreeWalker(art.el, NodeFilter.SHOW_TEXT, null);
      var seenEls = new Set();
      var tNode = walker.nextNode();
      while (tNode && specific.length < limit) {
        var parentEl = tNode.parentElement;
        if (parentEl && !seenEls.has(parentEl) && !parentEl.closest("script, style, .print-article-header")) {
          var pText = normalizeText(parentEl.textContent);
          if (pText.toLowerCase().indexOf(lowerQ) !== -1) {
            seenEls.add(parentEl);
            specific.push({ el: parentEl, blockIndex: -1, text: pText });
          }
        }
        tNode = walker.nextNode();
      }
    }

    if (specific.length === 0) {
      return [{
        matchEl: null,
        blockIndex: -1,
        anchorId: art.slug,
        sectionLabel: "",
        snippet: extractSnippet(art.searchText, query),
        hitIndex: 0,
        totalHits: 1
      }];
    }

    var totalHits = specific.length;
    var capped = specific.slice(0, limit);
    var out = [];
    for (var m = 0; m < capped.length; m++) {
      var h = capped[m];
      out.push({
        matchEl: h.el,
        blockIndex: h.blockIndex,
        anchorId: findNearestAnchorId(art, h.el),
        sectionLabel: findNearestSectionTitle(art, h.el),
        snippet: extractSnippet(h.text, query),
        hitIndex: m + 1,
        totalHits: totalHits
      });
    }
    return out;
  }

  function renderSearchResults() {
    var q = normalizeText(state.searchQuery);
    els.searchClear.hidden = !state.searchQuery.trim();

    if (!q) {
      els.searchStatus.hidden = true;
      els.searchResults.hidden = true;
      els.tocNav.hidden = false;
      renderTOC();
      return;
    }

    var lowerQ = q.toLowerCase();
    var matches = [];

    for (var i = 0; i < readingOrder.length; i++) {
      var item = readingOrder[i];
      if (state.topicFilter !== "all" && item.groupKey !== state.topicFilter) continue;
      if (state.unreadOnly && state.readSet.has(item.id)) continue;

      if (item.type === "node") {
        var haystack = buildNodeSearchText(nodesById.get(item.id));
        if (haystack.toLowerCase().indexOf(lowerQ) !== -1) {
          matches.push({
            item: item,
            targetId: item.id,
            metaLabel: item.groupLabel,
            snippet: extractSnippet(haystack, q),
            matchEl: null,
            blockIndex: -1
          });
        }
      } else {
        var art = articlesBySlug.get(item.id);
        if (!art || art.searchText.toLowerCase().indexOf(lowerQ) === -1) continue;
        var artHits = findArticleMatches(art, q, 6);
        for (var h = 0; h < artHits.length; h++) {
          var hit = artHits[h];
          var metaText = item.groupLabel;
          if (hit.totalHits > 1) {
            metaText = (hit.sectionLabel ? hit.sectionLabel + " · " : "") + hit.hitIndex + "/" + hit.totalHits;
          } else if (hit.sectionLabel) {
            metaText = hit.sectionLabel;
          }
          matches.push({
            item: item,
            targetId: hit.anchorId || item.id,
            metaLabel: metaText,
            snippet: hit.snippet,
            matchEl: hit.matchEl,
            blockIndex: hit.blockIndex
          });
        }
      }
    }

    els.tocNav.hidden = true;
    els.searchResults.hidden = false;
    els.searchStatus.hidden = false;
    els.searchStatus.textContent = matches.length > 0
      ? "匹配 " + matches.length + " 处"
      : "未找到与“" + q + "”相关的内容";

    clearEl(els.searchResults);

    if (matches.length === 0) {
      var empty = el("div", { className: "search-empty" }, [
        el("p", { text: "没有找到匹配的章节或归档正文。" })
      ]);
      var btn = el("button", { type: "button", className: "action-btn action-btn-subtle", text: "清空检索" });
      btn.addEventListener("click", function () {
        clearSearch(true);
      });
      empty.appendChild(btn);
      els.searchResults.appendChild(empty);
      return;
    }

    for (var m = 0; m < matches.length; m++) {
      (function (entry) {
        var btn = el("button", { type: "button", className: "search-result-item" });
        var titleSpan = el("span", { className: "search-result-title" });
        appendHighlightedText(titleSpan, entry.item.title, q);
        var head = el("div", { className: "search-result-head" }, [
          titleSpan,
          el("span", { className: "search-result-meta", text: entry.metaLabel })
        ]);
        var snip = el("p", { className: "search-result-snippet" });
        appendHighlightedText(snip, entry.snippet, q);
        btn.appendChild(head);
        btn.appendChild(snip);
        btn.addEventListener("click", function () {
          var wasDrawer = isMobileDrawerOpen();
          closeDrawerIfMobile(false);
          if (entry.item.type === "article" && entry.matchEl) {
            navigateToArticleMatch(entry.targetId, entry.item.id, entry.matchEl, entry.blockIndex);
          } else {
            navigateToSearchHit(entry.targetId, lowerQ);
            if (wasDrawer && els.mainContent) {
              try {
                els.mainContent.focus({ preventScroll: true });
              } catch (_) {
                els.mainContent.focus();
              }
            }
          }
        });
        els.searchResults.appendChild(btn);
      })(matches[m]);
    }
  }

  function clearSearch(focusInput) {
    state.searchQuery = "";
    els.searchInput.value = "";
    els.searchClear.hidden = true;
    renderSearchResults();
    if (focusInput) {
      els.searchInput.focus();
    }
  }

  /* ---------- Causal Graph & Lineage ---------- */

  function buildFullDagSvg(currentId) {
    var nodes = payload.nodes;
    if (!nodes.length) return null;

    var cols = new Map();
    var maxDepth = 0;
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      var d = depthById.get(n.id) || 0;
      if (d > maxDepth) maxDepth = d;
      if (!cols.has(d)) cols.set(d, []);
      cols.get(d).push(n);
    }

    var boxW = 166;
    var boxH = 44;
    var colGap = 54;
    var rowGap = 16;
    var padX = 14;
    var padY = 14;

    var maxRows = 1;
    cols.forEach(function (arr) {
      if (arr.length > maxRows) maxRows = arr.length;
    });

    var width = padX * 2 + (maxDepth + 1) * boxW + maxDepth * colGap;
    var height = padY * 2 + maxRows * boxH + (maxRows - 1) * rowGap;

    var posMap = new Map();
    for (var col = 0; col <= maxDepth; col++) {
      var colNodes = cols.get(col) || [];
      var colHeight = colNodes.length * boxH + Math.max(0, colNodes.length - 1) * rowGap;
      var startY = (height - colHeight) / 2;
      for (var r = 0; r < colNodes.length; r++) {
        var x = padX + col * (boxW + colGap);
        var y = startY + r * (boxH + rowGap);
        posMap.set(colNodes[r].id, { x: x, y: y, node: colNodes[r] });
      }
    }

    var svg = svgEl("svg", {
      class: "dag-svg",
      width: width,
      height: height,
      viewBox: "0 0 " + width + " " + height,
      role: "group",
      "aria-label": "演进脉络图，共 " + nodes.length + " 节"
    });

    var defs = svgEl("defs", null, [
      svgEl("marker", {
        id: "dag-arrow-line",
        viewBox: "0 0 8 8",
        refX: 7,
        refY: 4,
        markerWidth: 6,
        markerHeight: 6,
        orient: "auto"
      }, [
        svgEl("path", { d: "M0 1L7 4L0 7z", fill: "#94a3b8" })
      ]),
      svgEl("marker", {
        id: "dag-arrow-active",
        viewBox: "0 0 8 8",
        refX: 7,
        refY: 4,
        markerWidth: 6,
        markerHeight: 6,
        orient: "auto"
      }, [
        svgEl("path", { d: "M0 1L7 4L0 7z", fill: "#2b5de3" })
      ])
    ]);
    svg.appendChild(defs);

    /* Draw edges first */
    for (var e = 0; e < nodes.length; e++) {
      var child = nodes[e];
      var parents = Array.isArray(child.parents) ? child.parents : [];
      var to = posMap.get(child.id);
      if (!to) continue;
      for (var p = 0; p < parents.length; p++) {
        var from = posMap.get(parents[p]);
        if (!from) continue;
        var x1 = from.x + boxW;
        var y1 = from.y + boxH / 2;
        var x2 = to.x - 2;
        var y2 = to.y + boxH / 2;
        var mx = (x1 + x2) / 2;
        var isRelated = child.id === currentId || parents[p] === currentId;
        var isUntested = child.status === "not_run";
        svg.appendChild(svgEl("path", {
          d: "M" + x1 + " " + y1 + " C" + mx + " " + y1 + " " + mx + " " + y2 + " " + x2 + " " + y2,
          fill: "none",
          stroke: isRelated ? "#2b5de3" : "#adb9cf",
          "stroke-width": isRelated ? 1.8 : 1.2,
          "stroke-dasharray": isUntested ? "4 3" : null,
          "marker-end": isRelated ? "url(#dag-arrow-active)" : "url(#dag-arrow-line)"
        }));
      }
    }

    /* Draw clickable node boxes */
    posMap.forEach(function (info, id) {
      var isCurrent = id === currentId;
      var isUntested = info.node.status === "not_run";
      var label = resolveNodeTitle(info.node);
      var shortLabel = label.length > 11 ? label.slice(0, 11) + "…" : label;

      var link = svgEl("a", {
        href: "#" + encodeAnchorId(id),
        class: "dag-node-link",
        tabindex: "0",
        "data-node-id": id,
        "aria-current": isCurrent ? "page" : null,
        "aria-label": label + (isUntested ? "（尚未实测）" : "")
      });
      link.appendChild(svgEl("title", { text: label }));

      link.appendChild(svgEl("rect", {
        x: info.x,
        y: info.y,
        width: boxW,
        height: boxH,
        rx: 8,
        fill: isCurrent ? "#eef3ff" : (isUntested ? "#fffaf1" : "#fff"),
        stroke: isCurrent ? "#2b5de3" : (isUntested ? "#bd8556" : "#cfd7e6"),
        "stroke-width": isCurrent ? 1.8 : 1.1,
        "stroke-dasharray": isUntested && !isCurrent ? "4 2.5" : null
      }));

      link.appendChild(svgEl("text", {
        x: info.x + 10,
        y: info.y + 18,
        fill: isCurrent ? "#184ac2" : "#1d2a40",
        "font-size": 12,
        "font-weight": isCurrent ? 700 : 500,
        text: shortLabel
      }));

      link.appendChild(svgEl("text", {
        x: info.x + 10,
        y: info.y + 34,
        fill: isUntested ? "#944c12" : "#58677e",
        "font-size": 10.5,
        text: topicLabel(info.node.topic) + (isUntested ? " · 未测" : "")
      }));

      svg.appendChild(link);
    });

    return svg;
  }

  function renderCausalSection(node) {
    var box = el("section", { className: "causal-box", "aria-label": "演进脉络" });
    var head = el("div", { className: "causal-head" }, [
      el("span", { className: "causal-kicker", text: "演进脉络" })
    ]);

    var dagPanel = el("div", { className: "dag-panel", hidden: !state.dagExpanded });
    if (payload.nodes.length > 1) {
      var mapBtn = el("button", {
        type: "button",
        className: "causal-map-btn",
        "aria-expanded": state.dagExpanded ? "true" : "false",
        text: state.dagExpanded ? "收起全图" : "查看全图"
      });
      mapBtn.addEventListener("click", function () {
        state.dagExpanded = !state.dagExpanded;
        mapBtn.setAttribute("aria-expanded", state.dagExpanded ? "true" : "false");
        mapBtn.textContent = state.dagExpanded ? "收起全图" : "查看全图";
        dagPanel.hidden = !state.dagExpanded;
        if (state.dagExpanded) {
          if (!dagPanel.firstChild) {
            populateDagPanel(dagPanel, node.id);
          } else {
            refreshDagScrollIndicators(dagPanel);
          }
        }
      });
      head.appendChild(mapBtn);
    }
    box.appendChild(head);

    var parents = Array.isArray(node.parents) ? node.parents.filter(function (pid) { return nodesById.has(pid); }) : [];
    var children = (childrenById.get(node.id) || []).filter(function (cid) { return nodesById.has(cid); });

    var flow = el("div", { className: "lineage-flow" });
    function addLinks(ids, label) {
      if (!ids.length) return;
      var column = el("div", { className: "lineage-col" }, [
        el("span", { className: "lineage-col-label", text: label })
      ]);
      ids.forEach(function (id) {
        var related = nodesById.get(id);
        column.appendChild(el("a", {
          className: "lineage-node",
          href: "#" + encodeAnchorId(id),
          text: resolveNodeTitle(related) + (related.status === "not_run" ? "（未测）" : "")
        }));
      });
      flow.appendChild(column);
    }
    addLinks(parents, "前一步");
    addLinks(children, "后续相关");
    if (flow.childNodes.length) box.appendChild(flow);

    if (state.dagExpanded && payload.nodes.length > 1) {
      populateDagPanel(dagPanel, node.id);
    }
    box.appendChild(dagPanel);
    return box;
  }

  function ensureDagNodeVisible(frame, linkEl) {
    if (!frame || !linkEl) return;
    var fRect = frame.getBoundingClientRect();
    var nRect = linkEl.getBoundingClientRect();
    if (!fRect.width || !nRect.width) return;
    var pad = 20;
    if (nRect.left < fRect.left + pad) {
      frame.scrollLeft -= (fRect.left + pad - nRect.left);
    } else if (nRect.right > fRect.right - pad) {
      frame.scrollLeft += (nRect.right - (fRect.right - pad));
    }
  }

  function refreshDagScrollIndicators(scopeEl) {
    var root = scopeEl || document;
    var frames = root.querySelectorAll(".dag-scroll-frame");
    for (var i = 0; i < frames.length; i++) {
      var frame = frames[i];
      var canScroll = frame.scrollWidth > frame.clientWidth + 2;
      frame.setAttribute("data-can-scroll", canScroll ? "true" : "false");
      frame.setAttribute("data-scroll-left", canScroll && frame.scrollLeft > 4 ? "true" : "false");
      frame.setAttribute("data-scroll-right", canScroll && (frame.scrollLeft + frame.clientWidth < frame.scrollWidth - 4) ? "true" : "false");
      var panel = frame.closest(".dag-panel");
      var hint = panel ? panel.querySelector(".dag-scroll-hint") : null;
      if (hint) {
        hint.hidden = !canScroll;
      }
    }
  }

  function populateDagPanel(container, currentId) {
    clearEl(container);
    var hint = el("p", {
      className: "dag-scroll-hint",
      hidden: true,
      text: "可左右拖动或用方向键浏览"
    });
    container.appendChild(el("div", { className: "dag-caption-row" }, [
      el("p", {
        className: "dag-caption",
        text: "实线表示已有记录，虚线表示尚未实测，点按节点可跳转。"
      }),
      hint
    ]));

    var frame = el("div", {
      className: "scroll-frame dag-scroll-frame",
      tabindex: "0",
      role: "region",
      "aria-label": "演进全图，可左右滚动"
    });
    var svg = buildFullDagSvg(currentId);
    if (svg) frame.appendChild(svg);

    frame.addEventListener("scroll", function () {
      refreshDagScrollIndicators(container);
    });

    frame.addEventListener("keydown", function (e) {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      var step = 120;
      var behavior = prefersReducedMotion() ? "auto" : "smooth";
      if (e.key === "ArrowRight") {
        e.preventDefault();
        frame.scrollBy({ left: step, behavior: behavior });
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        frame.scrollBy({ left: -step, behavior: behavior });
      } else if (e.key === "Home") {
        e.preventDefault();
        frame.scrollTo({ left: 0, behavior: behavior });
      } else if (e.key === "End") {
        e.preventDefault();
        frame.scrollTo({ left: frame.scrollWidth, behavior: behavior });
      }
    });

    frame.addEventListener("focusin", function (e) {
      var linkEl = e.target && e.target.closest ? e.target.closest(".dag-node-link") : null;
      if (linkEl) {
        ensureDagNodeVisible(frame, linkEl);
        refreshDagScrollIndicators(container);
      }
    });

    container.appendChild(frame);

    window.requestAnimationFrame(function () {
      var activeLink = frame.querySelector('.dag-node-link[aria-current="page"]');
      if (activeLink) {
        ensureDagNodeVisible(frame, activeLink);
      }
      refreshDagScrollIndicators(container);
    });
  }

  /* ---------- Evidence Charts & Tables (100% Dynamic) ---------- */

  function renderIntervalPlate(result, interactive) {
    if (!isPlainObject(result) || !Array.isArray(result.target) || result.target.length < 3 || !isPlainObject(result.windows)) {
      return null;
    }
    if (result.target[1] == null || result.target[2] == null) return null;
    var pageRef = String(result.target[0]);
    var tStart = Number(result.target[1]);
    var tEnd = Number(result.target[2]);
    if (!Number.isFinite(tStart) || !Number.isFinite(tEnd) || tEnd <= tStart) return null;

    var winEntries = [];
    var winKeys = Object.keys(result.windows);
    var minCoord = tStart;
    var maxCoord = tEnd;

    for (var i = 0; i < winKeys.length; i++) {
      var k = winKeys[i];
      var pair = result.windows[k];
      if (!Array.isArray(pair) || pair[0] == null || pair[1] == null) continue;
      var ws = Number(pair[0]);
      var we = Number(pair[1]);
      if (!Number.isFinite(ws) || !Number.isFinite(we) || we < ws) continue;
      if (ws < minCoord) minCoord = ws;
      if (we > maxCoord) maxCoord = we;
      winEntries.push({
        key: k,
        label: WINDOW_LABELS[k] ? (WINDOW_LABELS[k] + " (" + k + ")") : k,
        shortLabel: WINDOW_LABELS[k] || k,
        start: ws,
        end: we,
        contained: ws <= tStart && tEnd <= we
      });
    }
    if (!winEntries.length) return null;

    var plate = el("div", { className: "evidence-plate" }, [
      el("div", { className: "plate-head" }, [
        el("h2", { className: "plate-title", text: "窗口半开区间保留对照" }),
        el("span", { className: "plate-scope", text: "目标位置 " + pageRef + " [" + tStart + "," + tEnd + ")" })
      ])
    ]);
    var controls = el("div", {
      className: "interval-controls",
      role: "group",
      "aria-label": "查看单个窗口坐标核对"
    });
    var readout = el("div", { className: "interval-readout", "aria-live": "polite" });
    function describeWindow(w) {
      var detail = w.label + "：区间 [" + w.start + "," + w.end + ")，对照目标 [" + tStart + "," + tEnd + ")。";
      if (w.contained) {
        return detail + "起点不晚于目标起点且终点不早于目标终点，目标区间完整保留。";
      }
      var reasons = [];
      if (w.start > tStart) reasons.push("左端起点 " + w.start + " 晚于目标起点 " + tStart);
      if (w.end < tEnd) reasons.push("右端终点 " + w.end + " 早于目标终点 " + tEnd);
      return detail + "未完整包住目标（" + reasons.join("，") + "）。";
    }

    // Only the plot scales. Its labels and exact coordinates stay at reading size.
    var span = maxCoord - minCoord;
    function scale(distance) {
      return 100 * distance / span + "%";
    }
    var axis = el("div", { className: "interval-axis", "aria-hidden": "true" }, [
      el("span", { text: minCoord }), el("span", { text: maxCoord })
    ]);
    plate.appendChild(axis);
    winEntries.forEach(function (w, index) {
      var plot = svgEl("svg", {
        class: "interval-svg", width: "100%", height: 36, "aria-hidden": "true"
      }, [
        svgEl("rect", { x: 0, y: 13, width: "100%", height: 10, rx: 4, fill: "#e4eaf4" }),
        svgEl("rect", {
          x: scale(w.start - minCoord), y: 13, width: scale(w.end - w.start),
          height: 10, rx: 4, fill: w.contained ? "#3869ed" : "#8595af"
        }),
        svgEl("rect", {
          x: scale(tStart - minCoord), y: 0, width: scale(tEnd - tStart),
          height: 36, fill: "#2a55c6", "fill-opacity": 0.13,
          stroke: "#234ebb", "stroke-dasharray": "3 3"
        })
      ]);
      var row = el(interactive ? "button" : "div", {
        type: interactive ? "button" : null,
        className: "interval-chip",
        "aria-pressed": interactive ? String(index === 0) : null
      }, [
        el("span", { text: w.shortLabel }),
        plot,
        el("span", { className: "window-range", text: "[" + w.start + "," + w.end + ")" }),
        el("span", { className: w.contained ? "retained" : null, text: w.contained ? "完整保留" : "未留齐" })
      ]);
      if (interactive) {
        row.addEventListener("click", function () {
          controls.querySelector('[aria-pressed="true"]').setAttribute("aria-pressed", "false");
          row.setAttribute("aria-pressed", "true");
          readout.textContent = describeWindow(w);
        });
      }
      controls.appendChild(row);
    });
    plate.appendChild(controls);
    if (interactive) {
      readout.textContent = describeWindow(winEntries[0]);
      plate.appendChild(readout);
    }

    plate.appendChild(el("p", {
      className: "plate-note",
      text: "按半开区间 [起点,终点) 坐标绘制，仅反映本题各窗口覆盖范围。"
    }));
    return plate;
  }

  function buildRawBars(entries, captionLabel) {
    var maxValue = entries.reduce(function (max, entry) {
      return Math.max(max, entry.value);
    }, 0) || 1;
    var bars = el("div", { className: "raw-bars", role: "group", "aria-label": captionLabel });
    entries.forEach(function (item) {
      var value = formatNumber(item.value) + (item.unit ? " " + item.unit : "");
      bars.appendChild(el("div", { className: "bar-row" }, [
        el("span", { text: item.label }),
        svgEl("svg", { class: "bars-svg", width: "100%", height: 10, "aria-hidden": "true" }, [
          svgEl("rect", { width: "100%", height: 10, rx: 4, fill: "#e4eaf4" }),
          svgEl("rect", {
            width: Math.max(0, item.value / maxValue) * 100 + "%",
            height: 10, rx: 4, fill: item.tone === "ochre" ? "#ac632b" : "#3869ed"
          })
        ]),
        el("span", { className: "bar-value", text: value })
      ]));
    });
    return bars;
  }

  function buildKVTable(obj, labelDict) {
    var table = el("table", { className: "data-table" });
    var thead = el("thead", null, [
      el("tr", null, [
        el("th", { text: "统计项" }),
        el("th", { className: "num-cell", text: "原始计数" })
      ])
    ]);
    var tbody = el("tbody");
    var keys = Object.keys(obj);
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      tbody.appendChild(el("tr", null, [
        el("td", { text: (labelDict && labelDict[k]) ? labelDict[k] : k }),
        el("td", { className: "num-cell", text: formatNumber(obj[k]) })
      ]));
    }
    table.appendChild(thead);
    table.appendChild(tbody);
    return table;
  }

  function renderAuditPlate(result, interactive) {
    if (!isPlainObject(result) || !isPlainObject(result.by_finding)) return null;
    var plate = el("div", { className: "evidence-plate" });

    var headChildren = [
      el("h2", { className: "plate-title", text: "审计与负控明细" })
    ];
    if (typeof result.blocked === "boolean") {
      headChildren.push(el("span", {
        className: result.blocked ? "badge badge-ochre" : "badge badge-observed",
        text: result.blocked ? "审查状态：阻断" : "审查状态：未阻断"
      }));
    }
    plate.appendChild(el("div", { className: "plate-head" }, headChildren));

    var grid = el("div", { className: "audit-grid" });
    if (isPlainObject(result.steps)) {
      grid.appendChild(el("div", null, [
        el("h3", { className: "audit-subtable-title", text: "步骤执行" }),
        el("div", { className: "scroll-frame" }, [buildKVTable(result.steps, STEP_LABELS)])
      ]));
    }
    if (isPlainObject(result.coverage)) {
      grid.appendChild(el("div", null, [
        el("h3", { className: "audit-subtable-title", text: "覆盖统计" }),
        el("div", { className: "scroll-frame" }, [buildKVTable(result.coverage, COVERAGE_LABELS)])
      ]));
    }
    plate.appendChild(el("h3", { className: "audit-subtable-title", text: "负控发现分布" }));
    var findingKeys = Object.keys(result.by_finding);
    var barEntries = [];
    for (var i = 0; i < findingKeys.length; i++) {
      var fk = findingKeys[i];
      var fv = Number(result.by_finding[fk]);
      if (result.by_finding[fk] != null && Number.isFinite(fv)) {
        var tone = (fk === "failed" || fk === "unverified" || fk === "missing_result" || fk === "detected") ? "ochre" : "blue";
        barEntries.push({
          label: FINDING_LABELS[fk] || fk,
          value: fv,
          unit: "",
          tone: tone
        });
      }
    }
    if (barEntries.length) {
      plate.appendChild(buildRawBars(barEntries, "负控发现原始题次分布图"));
    }
    var tables = interactive ? el("details", { className: "audit-tables" }, [
      el("summary", { text: "步骤、覆盖与负控原始计数" })
    ]) : plate;
    if (grid.childNodes.length) tables.appendChild(grid);
    tables.appendChild(el("div", { className: "scroll-frame" }, [buildKVTable(result.by_finding, FINDING_LABELS)]));
    if (interactive) plate.appendChild(tables);
    plate.appendChild(el("p", {
      className: "plate-note",
      text: "各项按原始口径分别计数，不合并计算总通过率。"
    }));
    return plate;
  }

  function renderHoldoutPlate(result) {
    if (!isPlainObject(result) || !isPlainObject(result.full_corpus)) return null;
    var variants = Object.keys(result.full_corpus).filter(function (v) {
      return isPlainObject(result.full_corpus[v]);
    });
    if (!variants.length) return null;

    var plate = el("div", { className: "evidence-plate" }, [
      el("div", { className: "plate-head" }, [
        el("h2", { className: "plate-title", text: "独立确认集对照" }),
        el("span", { className: "plate-scope", text: "原始分项计数" })
      ])
    ]);

    var strip = el("div", { className: "metric-strip" });
    if (result.registered_unique_cases !== undefined) {
      strip.appendChild(el("div", { className: "metric-item" }, [
        el("span", { className: "metric-label", text: "预登记独立题数" }),
        el("span", { className: "metric-value", text: formatNumber(result.registered_unique_cases) })
      ]));
    }
    if (result.completed_trials !== undefined) {
      strip.appendChild(el("div", { className: "metric-item" }, [
        el("span", { className: "metric-label", text: "已完成题次" }),
        el("span", { className: "metric-value", text: formatNumber(result.completed_trials) })
      ]));
    }
    if (strip.childNodes.length) {
      plate.appendChild(strip);
    }

    var metricOrder = [];
    var seenMetrics = new Set();
    for (var v = 0; v < variants.length; v++) {
      var mKeys = Object.keys(result.full_corpus[variants[v]]);
      for (var mk = 0; mk < mKeys.length; mk++) {
        if (!seenMetrics.has(mKeys[mk])) {
          seenMetrics.add(mKeys[mk]);
          metricOrder.push(mKeys[mk]);
        }
      }
    }

    var table = el("table", { className: "data-table" });
    var headRow = el("tr", null, [el("th", { text: "统计口径" })]);
    for (var h = 0; h < variants.length; h++) {
      headRow.appendChild(el("th", {
        className: "num-cell",
        text: VARIANT_LABELS[variants[h]] || variants[h]
      }));
    }
    table.appendChild(el("thead", null, [headRow]));

    var tbody = el("tbody");
    for (var r = 0; r < metricOrder.length; r++) {
      var field = metricOrder[r];
      var tr = el("tr", null, [
        el("td", { text: CORPUS_METRIC_LABELS[field] || field })
      ]);
      for (var c = 0; c < variants.length; c++) {
        var val = result.full_corpus[variants[c]][field];
        tr.appendChild(el("td", { className: "num-cell", text: formatNumber(val) }));
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    plate.appendChild(el("div", { className: "scroll-frame" }, [table]));
    plate.appendChild(el("p", {
      className: "plate-note",
      text: "各方案分别统计，不作跨项合并，也不代表上线结论。"
    }));
    return plate;
  }

  function renderDisplayPlate(disp) {
    if (!isPlainObject(disp)) return null;
    var hasReadings = Array.isArray(disp.readings) && disp.readings.length > 0;
    var hasSeries = Array.isArray(disp.series) && disp.series.length > 0;
    if (!hasReadings && !hasSeries) return null;

    var plate = el("div", { className: "evidence-plate" }, [
      el("div", { className: "plate-head" }, [
        el("h2", { className: "plate-title", text: disp.label || "实测读数" }),
        disp.scope ? el("span", { className: "plate-scope", text: disp.scope }) : null
      ])
    ]);

    if (hasReadings) {
      var strip = el("div", { className: "metric-strip" });
      for (var i = 0; i < disp.readings.length; i++) {
        var rd = disp.readings[i];
        if (!isPlainObject(rd)) continue;
        var valText = formatNumber(rd.value) + (rd.unit ? " " + String(rd.unit) : "");
        strip.appendChild(el("div", { className: "metric-item" }, [
          el("span", { className: "metric-label", text: formatReadingLabel(rd.label) }),
          el("span", { className: "metric-value", text: valText }),
          rd.note ? el("span", { className: "metric-note", text: rd.note }) : null
        ]));
      }
      plate.appendChild(strip);
    }

    if (hasSeries) {
      var entries = [];
      for (var s = 0; s < disp.series.length; s++) {
        var pt = disp.series[s];
        if (!isPlainObject(pt)) continue;
        var num = Number(pt.value);
        if (pt.value == null || pt.value === "" || !Number.isFinite(num)) continue;
        entries.push({
          label: formatReadingLabel(pt.label),
          value: num,
          unit: pt.unit ? String(pt.unit) : "",
          tone: "blue"
        });
      }
      if (entries.length) {
        plate.appendChild(buildRawBars(entries, disp.label || "实测读数对比图"));
      }
    }

    if (typeof disp.note === "string" && disp.note.trim()) {
      plate.appendChild(el("p", { className: "plate-note", text: disp.note.trim() }));
    }

    return plate;
  }

  function renderEvidencePlates(evidenceKey, interactive) {
    var container = document.createDocumentFragment();
    if (!evidenceKey) return container;
    var ev = payload.evidence[evidenceKey];
    var disp = payload.display[evidenceKey];
    var hasSpecialPlate = false;

    if (isPlainObject(ev) && isPlainObject(ev.result)) {
      var res = ev.result;
      if (Array.isArray(res.target) && isPlainObject(res.windows)) {
        var intervalPlate = renderIntervalPlate(res, interactive);
        if (intervalPlate) {
          container.appendChild(intervalPlate);
          hasSpecialPlate = true;
        }
      }
      if (isPlainObject(res.by_finding)) {
        var auditPlate = renderAuditPlate(res, interactive);
        if (auditPlate) {
          container.appendChild(auditPlate);
          hasSpecialPlate = true;
        }
      }
      if (isPlainObject(res.full_corpus)) {
        var holdoutPlate = renderHoldoutPlate(res);
        if (holdoutPlate) {
          container.appendChild(holdoutPlate);
          hasSpecialPlate = true;
        }
      }
    }
    if (isPlainObject(disp)) {
      var dispPlate = renderDisplayPlate(disp);
      if (dispPlate) {
        if (interactive && hasSpecialPlate) {
          container.appendChild(el("details", { className: "reading-details" }, [
            el("summary", { text: "详细读数" }),
            dispPlate
          ]));
        } else {
          container.appendChild(dispPlate);
        }
      }
    }
    return container;
  }

  /* ---------- Self-Test Quiz ---------- */

  function normalizeQuizEntry(entry) {
    if (!isPlainObject(entry)) return null;
    var q = entry.question || entry.q || entry.prompt;
    var a = entry.answer !== undefined ? entry.answer
      : (entry.a !== undefined ? entry.a
        : (entry.reference !== undefined ? entry.reference : entry.expected));
    if (!q || a === undefined || a === null) return null;
    if (Array.isArray(a)) {
      var pts = [];
      for (var i = 0; i < a.length; i++) {
        if (typeof a[i] === "string" && a[i].trim()) {
          pts.push({ label: "", text: a[i].trim() });
        } else if (isPlainObject(a[i]) && a[i].text) {
          pts.push({ label: String(a[i].label || ""), text: String(a[i].text) });
        }
      }
      if (!pts.length) return null;
      return { question: String(q).trim(), answer: null, points: pts, isOfficial: true };
    }
    var ansStr = String(a).trim();
    if (!ansStr) return null;
    return { question: String(q).trim(), answer: ansStr, points: null, isOfficial: true };
  }

  function getQuizItems(node) {
    var raw = payload.quiz[node.id];
    var list = null;
    if (Array.isArray(raw)) {
      list = raw;
    } else if (isPlainObject(raw)) {
      if (Array.isArray(raw.items)) {
        list = raw.items;
      } else if (Array.isArray(raw.questions)) {
        list = raw.questions;
      } else {
        list = [raw];
      }
    }

    var items = [];
    if (list) {
      for (var i = 0; i < list.length; i++) {
        var norm = normalizeQuizEntry(list[i]);
        if (norm) items.push(norm);
      }
    }

    if (items.length > 0) return items;

    /* Fallback recall exercise derived strictly from existing node decision/reason/conclusion */
    var isNotRun = node.status === "not_run" || !node.evidence;
    var qText = isNotRun
      ? "合上正文回忆：针对“" + resolveNodeTitle(node) + "”，计划如何对照验证，为什么目前不写结论？"
      : "合上正文回忆：针对“" + resolveNodeTitle(node) + "”，最终选了什么方案，依据与结论边界分别是什么？";

    var points = [];
    if (node.decision) points.push({ label: "最终选定", text: node.decision });
    if (node.reason) points.push({ label: "选择理由", text: node.reason });
    if (node.conclusion) {
      points.push({ label: "结论与边界", text: node.conclusion });
    } else if (isNotRun) {
      points.push({ label: "当前状态", text: "尚未执行实测，暂不记录结果与结论。" });
    }

    return [{ question: qText, answer: null, points: points, isOfficial: false }];
  }

  function renderQuizSection(node) {
    var items = getQuizItems(node);
    if (!items.length) return null;

    var sec = el("section", { className: "quiz-section", "aria-label": "回忆自测" }, [
      el("h2", { className: "quiz-heading", text: "先回忆，再核对" })
    ]);

    for (var i = 0; i < items.length; i++) {
      (function (q, idx) {
        var answerId = "quiz-ans-" + node.id + "-" + idx;
        var itemEl = el("div", { className: "quiz-item" }, [
          el("p", { className: "quiz-question", text: q.question }),
          el("label", { className: "sr-only", for: "quiz-draft-" + node.id + "-" + idx, text: "记录你的作答思路" }),
          el("textarea", {
            id: "quiz-draft-" + node.id + "-" + idx,
            className: "quiz-draft",
            rows: 2,
            placeholder: "先记下思路，再展开核对…"
          })
        ]);

        var toggleBtn = el("button", {
          type: "button",
          className: "quiz-toggle-btn",
          "aria-expanded": "false",
          "aria-controls": answerId,
          text: "展开参考答案"
        });

        var ansBox = el("div", { id: answerId, className: "quiz-answer", hidden: true });
        if (q.answer) {
          ansBox.appendChild(el("p", { className: "quiz-answer-point", text: q.answer }));
        } else if (q.points) {
          for (var p = 0; p < q.points.length; p++) {
            ansBox.appendChild(el("p", { className: "quiz-answer-point" }, [
              q.points[p].label ? el("span", { className: "quiz-answer-label", text: q.points[p].label }) : null,
              q.points[p].text
            ]));
          }
        }

        toggleBtn.addEventListener("click", function () {
          var expanded = toggleBtn.getAttribute("aria-expanded") === "true";
          var next = !expanded;
          toggleBtn.setAttribute("aria-expanded", next ? "true" : "false");
          toggleBtn.textContent = next ? "收起参考答案" : "展开参考答案";
          ansBox.hidden = !next;
        });

        itemEl.appendChild(toggleBtn);
        itemEl.appendChild(ansBox);
        sec.appendChild(itemEl);
      })(items[i], i);
    }

    return sec;
  }

  /* ---------- Copy Anchor Helper ---------- */

  function copyAnchor(id, feedbackEl) {
    var anchorText = "#" + encodeAnchorId(id);

    function finish(ok) {
      var msg = ok ? "已复制锚点 " + anchorText : "当前锚点：" + anchorText;
      if (feedbackEl) {
        feedbackEl.textContent = msg;
        window.setTimeout(function () {
          if (feedbackEl.textContent === msg) feedbackEl.textContent = "";
        }, 2600);
      }
      announce(msg);
    }

    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(anchorText).then(
        function () { finish(true); },
        function () { fallbackCopy(anchorText, finish); }
      );
      return;
    }
    fallbackCopy(anchorText, finish);
  }

  function fallbackCopy(text, cb) {
    var prevFocus = document.activeElement;
    try {
      var ta = el("textarea", {
        className: "sr-only",
        "aria-hidden": "true",
        tabindex: "-1",
        value: text
      });
      document.body.appendChild(ta);
      ta.select();
      var ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (prevFocus && typeof prevFocus.focus === "function") {
        prevFocus.focus();
      }
      cb(Boolean(ok));
    } catch (_) {
      if (prevFocus && typeof prevFocus.focus === "function") {
        prevFocus.focus();
      }
      cb(false);
    }
  }

  /* ---------- Main Node View & Evidence Rail ---------- */

  function renderChapterActions(id) {
    var isRead = state.readSet.has(id);
    var feedback = el("span", { className: "action-feedback", "aria-live": "polite" });

    var readLabel = el("span", { text: isRead ? "已读" : "标记已读" });
    var readBtn = el("button", {
      type: "button",
      className: "action-btn",
      "aria-pressed": String(isRead)
    }, [makeReadIcon(), readLabel]);
    readBtn.addEventListener("click", function () {
      var next = !state.readSet.has(id);
      if (next) state.readSet.add(id);
      else state.readSet.delete(id);
      readBtn.setAttribute("aria-pressed", String(next));
      readLabel.textContent = next ? "已读" : "标记已读";
      announce(next ? "已标记本节为已读" : "已取消已读标记");
      persistState();
      updateProgressUI();
      renderSearchResults();
    });

    var copyBtn = el("button", {
      type: "button",
      className: "action-btn",
      title: "复制锚点",
      "aria-label": "复制锚点"
    }, [
      svgEl("svg", { viewBox: "0 0 20 20", width: 17, height: 17, "aria-hidden": "true" }, [
        svgEl("path", {
          d: "M8 12l4-4M7 8l-3 3a3.54 3.54 0 0 0 5 5l3-3M8 7l3-3a3.54 3.54 0 0 1 5 5l-3 3",
          fill: "none", stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round"
        })
      ])
    ]);
    copyBtn.addEventListener("click", function () {
      copyAnchor(id, feedback);
    });
    return el("div", { className: "chapter-actions" }, [readBtn, copyBtn, feedback]);
  }

  function chapterHeader(id, title, group, status, date) {
    return el("header", { className: "chapter-header" }, [
      el("div", { className: "chapter-meta-row" }, [
        el("span", { className: "chapter-topic", text: group }),
        el("span", { className: status === "not_run" ? "badge-not-run" : null, text: STATUS_LABELS[status] || status }),
        date ? el("time", { className: "meta-date", text: date }) : null,
        renderChapterActions(id)
      ]),
      el("h1", { className: "chapter-title", text: title })
    ]);
  }

  function renderNodeView(node) {
    var view = els.nodeView;
    clearEl(view);
    var status = node.status || (node.evidence ? "observed" : "not_run");
    view.appendChild(chapterHeader(node.id, resolveNodeTitle(node), topicLabel(node.topic), status, node.date));
    if (node.problem) view.appendChild(el("p", { className: "chapter-lead", text: node.problem }));

    if (Array.isArray(node.options) && node.options.length) {
      var list = el("ol", { className: "options-list" });
      if (node.options.some(hasLeadingNumber)) list.classList.add("options-plain");
      node.options.forEach(function (option) {
        list.appendChild(el("li", { text: option }));
      });
      view.appendChild(el("section", { className: "note-section" }, [
        el("h2", { text: "候选方案" }), list
      ]));
    }

    function addSection(title, paragraphs, style) {
      var lines = paragraphs.filter(Boolean);
      if (!lines.length) return;
      var section = el("section", { className: style || "note-section" }, [
        el("h2", { text: title })
      ]);
      lines.forEach(function (line) {
        section.appendChild(el("p", { className: "prose-para", text: line }));
      });
      view.appendChild(section);
    }

    addSection("方案与理由", [node.decision, node.reason]);
    var measured = status !== "not_run" && node.evidence;
    if (!measured) {
      addSection("尚未实测", ["尚未执行实测，暂不记录结果与结论。"], "untested-notice");
    } else {
      addSection("验证方式", [node.verification]);
      view.appendChild(renderEvidencePlates(node.evidence, true));
      renderEvidenceRailForNode(node);
      addSection("失败现象", [node.failure]);
      addSection("复测情况", [node.retest]);
      addSection("结论与边界", [node.conclusion], "conclusion-callout");
    }
    var quiz = renderQuizSection(node);
    if (quiz) view.appendChild(quiz);
    if (payload.nodes.length > 1) view.appendChild(renderCausalSection(node));
  }

  function attachDetails(parent, title) {
    var details = els.evidenceRail;
    clearEl(details);
    details.open = false;
    details.hidden = false;
    details.appendChild(el("summary", { text: title }));
    parent.appendChild(details);
    return details;
  }

  function renderEvidenceRailForNode(node) {
    var ev = payload.evidence[node.evidence];
    if (!ev) return;
    els.nodeView.appendChild(el("p", {
      className: "boundary-note",
      text: INTENT_LABELS[ev.intent] || INTENT_LABELS.history_only
    }));
    var details = attachDetails(els.nodeView, "来源记录");
    if (ev.result === null && !isPlainObject(payload.display[node.evidence])) {
      details.appendChild(el("p", { text: "本条为归档复盘，不含结构化读数。" }));
    }

    var dl = el("dl", { className: "rail-dl" });
    function addRow(label, value, mono) {
      if (value === null || value === undefined || value === "") return;
      dl.appendChild(el("dt", { text: label }));
      dl.appendChild(el("dd", { className: mono ? "meta-val-mono" : null, text: value }));
    }

    addRow("记录类型", KIND_LABELS[ev.kind] || ev.kind);
    addRow("版本指纹", ev.version, true);
    addRow("记录日期", ev.date, true);
    addRow("执行来源", EXEC_LABELS[ev.execution_source] || GRADING_LABELS[ev.execution_source] || ev.execution_source);
    addRow("判定来源", GRADING_LABELS[ev.grading_source] || EXEC_LABELS[ev.grading_source] || ev.grading_source);
    if (Array.isArray(ev.tags)) addRow("来源标签", ev.tags.join(" · "), true);
    details.appendChild(dl);
    if (isPlainObject(ev.refs) && Object.keys(ev.refs).length) {
      var paths = Object.keys(ev.refs);
      var refs = el("details", { className: "refs-details" }, [
        el("summary", { text: "来源文件与校验指纹（" + paths.length + "）" })
      ]);
      paths.forEach(function (path) {
        refs.appendChild(el("p", { className: "meta-val-mono" }, [
          path,
          ev.refs[path] ? el("span", { className: "ref-hash", text: "SHA-256: " + ev.refs[path] }) : null
        ]));
      });
      details.appendChild(refs);
    }
  }

  function renderArticleHeaderAndRail(article) {
    clearEl(els.articleHeaderBar);
    els.articleHeaderBar.hidden = false;
    els.articleHeaderBar.appendChild(chapterHeader(article.slug, article.title, article.group, "归档专题"));
    var headings = article.el.querySelectorAll("h2[id], h3[id]");
    if (!headings.length) return;
    var index = attachDetails(els.articleHeaderBar, "本篇索引");
    headings.forEach(function (heading) {
      index.appendChild(el("a", {
        className: "rail-link",
        href: "#" + encodeAnchorId(heading.id),
        text: heading.textContent.trim()
      }));
    });
  }

  function renderPager(activeId) {
    clearEl(els.chapterPager);
    var idx = -1;
    for (var i = 0; i < readingOrder.length; i++) {
      if (readingOrder[i].id === activeId) {
        idx = i;
        break;
      }
    }
    if (idx === -1 || readingOrder.length <= 1) {
      els.chapterPager.hidden = true;
      return;
    }
    els.chapterPager.hidden = false;

    if (idx > 0) {
      var prev = readingOrder[idx - 1];
      els.chapterPager.appendChild(el("a", {
        className: "pager-link pager-link-prev",
        href: "#" + encodeAnchorId(prev.id)
      }, [
        el("span", { className: "pager-dir", text: "上一章" }),
        el("span", { className: "pager-title", text: prev.title })
      ]));
    }
    if (idx < readingOrder.length - 1) {
      var next = readingOrder[idx + 1];
      els.chapterPager.appendChild(el("a", {
        className: "pager-link pager-link-next",
        href: "#" + encodeAnchorId(next.id)
      }, [
        el("span", { className: "pager-dir", text: "下一章" }),
        el("span", { className: "pager-title", text: next.title })
      ]));
    }
  }

  /* ---------- Routing & Anchor Resolution ---------- */

  function resolveTarget(rawId) {
    var id = String(rawId || "").trim();
    if (!id) return null;
    if (nodesById.has(id)) {
      return { type: "node", id: id, anchorId: null };
    }
    if (articlesBySlug.has(id)) {
      return { type: "article", id: id, anchorId: null };
    }
    if (anchorToArticleSlug.has(id)) {
      var slug = anchorToArticleSlug.get(id);
      return { type: "article", id: slug, anchorId: id === slug ? null : id };
    }
    return null;
  }

  function findAnchorElement(articleEl, anchorId) {
    if (!articleEl || !anchorId) return null;
    var byId = document.getElementById(anchorId);
    if (byId && articleEl.contains(byId)) return byId;
    var named = articleEl.querySelectorAll("a[name]");
    for (var i = 0; i < named.length; i++) {
      if (named[i].getAttribute("name") === anchorId) return named[i];
    }
    return null;
  }

  function openAncestorDetails(targetEl, stopEl) {
    targetEl.dispatchEvent(new CustomEvent("study-reveal", { bubbles: true }));
    var cur = targetEl;
    while (cur && cur !== stopEl) {
      if (cur.tagName && cur.tagName.toLowerCase() === "details") {
        cur.open = true;
      }
      cur = cur.parentNode;
    }
  }

  function focusTemporarily(targetEl) {
    if (!targetEl || typeof targetEl.focus !== "function") return;
    var hadTabIndex = targetEl.hasAttribute("tabindex");
    if (!hadTabIndex) {
      targetEl.setAttribute("tabindex", "-1");
      var cleanup = function () {
        targetEl.removeAttribute("tabindex");
        targetEl.removeEventListener("blur", cleanup);
      };
      targetEl.addEventListener("blur", cleanup);
    }
    try {
      targetEl.focus({ preventScroll: true });
    } catch (_) {
      targetEl.focus();
    }
  }

  function locateMatch(root, matchEl, shouldFocus) {
    if (!root || !matchEl || !root.contains(matchEl)) return false;
    openAncestorDetails(matchEl, root);
    var behavior = prefersReducedMotion() ? "auto" : "smooth";
    matchEl.scrollIntoView({ behavior: behavior, block: "center" });
    matchEl.classList.add("anchor-flash");
    window.setTimeout(function () {
      matchEl.classList.remove("anchor-flash");
    }, 1100);
    if (shouldFocus) {
      focusTemporarily(matchEl);
    }
    return true;
  }

  function saveMatchHistoryState(articleSlug, blockIndex) {
    if (typeof blockIndex !== "number" || blockIndex < 0) return;
    try {
      if (window.history && typeof window.history.replaceState === "function") {
        window.history.replaceState({ studyArticle: articleSlug, studyBlockIndex: blockIndex }, "");
      }
    } catch (_) {
      /* file:// history state may be restricted */
    }
  }

  function scrollToTargetPosition(target, matchInfo) {
    var behavior = prefersReducedMotion() ? "auto" : "smooth";
    if (target.type === "node" && matchInfo && matchInfo.nodeQuery) {
      var blocks = els.nodeView.querySelectorAll(
        "h1, .chapter-topic, .chapter-lead, .note-section p, .options-list li, .conclusion-callout p, " +
        ".plate-title, .plate-scope, .metric-item, .bar-row, .plate-note, .evidence-rail p, .rail-dl dd"
      );
      var hit = Array.from(blocks).find(function (block) {
        return normalizeText(block.textContent).toLowerCase().includes(matchInfo.nodeQuery);
      });
      if (locateMatch(els.nodeView, hit, true)) return;
    }
    if (target.type === "article") {
      var art = articlesBySlug.get(target.id);
      if (art && matchInfo && matchInfo.articleSlug === art.slug) {
        var matchedEl = matchInfo.matchEl;
        if ((!matchedEl || !art.el.contains(matchedEl)) && typeof matchInfo.blockIndex === "number" && matchInfo.blockIndex >= 0) {
          var cands = getArticleCandidateBlocks(art.el);
          matchedEl = cands[matchInfo.blockIndex] || null;
        }
        if (matchedEl && locateMatch(art.el, matchedEl, Boolean(matchInfo.focusMatch))) {
          return;
        }
      }
      if (art && target.anchorId) {
        var anchorEl = findAnchorElement(art.el, target.anchorId);
        if (anchorEl) {
          openAncestorDetails(anchorEl, art.el);
          anchorEl.scrollIntoView({ behavior: behavior, block: "start" });
          anchorEl.classList.add("anchor-flash");
          window.setTimeout(function () {
            anchorEl.classList.remove("anchor-flash");
          }, 900);
          return;
        }
      }
    }
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  function activateTarget(target, shouldScroll, matchInfo) {
    if (!target) return;
    var sameChapter = Boolean(
      state.active &&
      state.active.type === target.type &&
      state.active.id === target.id
    );

    state.active = target;
    persistState();

    if (!sameChapter) {
      els.evidenceRail.hidden = true;
      if (target.type === "node") {
        var node = nodesById.get(target.id);
        if (!node) return;
        els.articleHeaderBar.hidden = true;
        els.articlesHost.hidden = true;
        for (var i = 0; i < articles.length; i++) {
          articles[i].el.hidden = true;
        }
        els.nodeView.hidden = false;
        renderNodeView(node);
        els.topbarContext.textContent = resolveNodeTitle(node);
      } else {
        var art = articlesBySlug.get(target.id);
        if (!art) return;
        els.nodeView.hidden = true;
        els.articlesHost.hidden = false;
        for (var j = 0; j < articles.length; j++) {
          articles[j].el.hidden = articles[j].slug !== art.slug;
        }
        renderArticleHeaderAndRail(art);
        els.topbarContext.textContent = art.title;
      }

      /* Ensure owning TOC group is expanded so active item is visible */
      for (var k = 0; k < readingOrder.length; k++) {
        if (readingOrder[k].id === target.id) {
          state.collapsedGroups.delete(readingOrder[k].groupKey);
          break;
        }
      }
      renderPager(target.id);
      renderSearchResults();
      var current = !els.tocNav.hidden && els.tocNav.querySelector('[aria-current="page"]');
      if (current) current.scrollIntoView({ block: "nearest" });
    }

    if (shouldScroll) {
      scrollToTargetPosition(target, matchInfo || null);
    }
  }

  function applyHash() {
    var hashId = safeDecodeHash(window.location.hash);
    var target = resolveTarget(hashId);
    var matchInfo = null;
    if (state.pendingMatch && state.pendingMatch.targetHash === hashId) {
      matchInfo = state.pendingMatch;
      state.pendingMatch = null;
    } else if (
      target &&
      target.type === "article" &&
      window.history &&
      isPlainObject(window.history.state) &&
      window.history.state.studyArticle === target.id &&
      typeof window.history.state.studyBlockIndex === "number"
    ) {
      matchInfo = {
        articleSlug: target.id,
        matchEl: null,
        blockIndex: window.history.state.studyBlockIndex,
        focusMatch: false
      };
    }

    if (target) {
      activateTarget(target, true, matchInfo);
      if (matchInfo && matchInfo.focusMatch && typeof matchInfo.blockIndex === "number" && matchInfo.blockIndex >= 0) {
        saveMatchHistoryState(matchInfo.articleSlug, matchInfo.blockIndex);
      }
      return true;
    }
    state.pendingMatch = null;
    /* If hash points to an element inside the currently active view, scroll to it */
    if (hashId) {
      var localEl = document.getElementById(hashId);
      if (localEl) {
        openAncestorDetails(localEl, els.mainContent);
        localEl.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
        return true;
      }
    }
    return false;
  }

  function navigateToSearchHit(rawId, query) {
    var target = resolveTarget(rawId);
    if (!target) return;
    var info = { targetHash: rawId, nodeQuery: query };
    var encoded = encodeAnchorId(rawId);
    var currentHash = safeDecodeHash(window.location.hash);
    if (currentHash === rawId) {
      state.pendingMatch = null;
      activateTarget(target, true, info);
    } else {
      state.pendingMatch = info;
      window.location.hash = "#" + encoded;
    }
  }

  function navigateToArticleMatch(rawTargetId, articleSlug, matchEl, blockIndex) {
    var targetId = rawTargetId || articleSlug;
    var target = resolveTarget(targetId);
    if (!target || target.type !== "article") {
      target = resolveTarget(articleSlug);
      targetId = articleSlug;
    }
    if (!target) return;

    var info = {
      targetHash: targetId,
      articleSlug: articleSlug,
      matchEl: matchEl,
      blockIndex: blockIndex,
      focusMatch: true
    };
    var currentHash = safeDecodeHash(window.location.hash);
    if (currentHash === targetId) {
      state.pendingMatch = null;
      activateTarget(target, true, info);
      saveMatchHistoryState(articleSlug, blockIndex);
    } else {
      state.pendingMatch = info;
      window.location.hash = "#" + encodeAnchorId(targetId);
    }
  }

  /* ---------- Sidebar Drawer, Collapse & Focus Management ---------- */

  function setElementInert(node, isInert) {
    if (!node) return;
    node.inert = Boolean(isInert);
    if (isInert) {
      node.setAttribute("aria-hidden", "true");
    } else {
      node.removeAttribute("aria-hidden");
    }
  }

  function setMobileBackgroundInert(isInert) {
    setElementInert(els.skipLink, isInert);
    setElementInert(els.topbar, isInert);
    setElementInert(els.mainContent, isInert);
  }

  function setGlossaryBackgroundInert(isInert) {
    setElementInert(els.skipLink, isInert);
    setElementInert(els.topbar, isInert);
    setElementInert(els.workspace, isInert);
  }

  function setSidebarHiddenState(isHidden, asModalDialog) {
    els.sidebar.hidden = Boolean(isHidden);
    els.sidebar.inert = Boolean(isHidden);
    if (isHidden) {
      els.sidebar.setAttribute("aria-hidden", "true");
      els.sidebar.style.visibility = "hidden";
      els.sidebar.removeAttribute("role");
      els.sidebar.removeAttribute("aria-modal");
    } else {
      els.sidebar.removeAttribute("aria-hidden");
      els.sidebar.style.visibility = "visible";
      if (asModalDialog) {
        els.sidebar.setAttribute("role", "dialog");
        els.sidebar.setAttribute("aria-modal", "true");
      } else {
        els.sidebar.removeAttribute("role");
        els.sidebar.removeAttribute("aria-modal");
      }
    }
  }

  function isMobileDrawerOpen() {
    return isNarrowViewport() && els.workspace.classList.contains("drawer-open");
  }

  function getFocusableElements(container) {
    if (!container) return [];
    var raw = container.querySelectorAll(
      'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'
    );
    var visible = [];
    for (var i = 0; i < raw.length; i++) {
      var node = raw[i];
      if (node.hidden || node.closest("[hidden]")) continue;
      if (node.getClientRects().length === 0) continue;
      visible.push(node);
    }
    return visible;
  }

  function trapContainerTab(e, container) {
    if (e.key !== "Tab") return;
    var focusables = getFocusableElements(container);
    if (!focusables.length) {
      e.preventDefault();
      return;
    }
    var first = focusables[0];
    var last = focusables[focusables.length - 1];
    if (!container.contains(document.activeElement)) {
      e.preventDefault();
      (e.shiftKey ? last : first).focus();
      return;
    }
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  function canRestoreFocusTo(node) {
    if (!node || node === document.body || node === document.documentElement) return false;
    if (!document.contains(node) || typeof node.focus !== "function") return false;
    if (node.hidden || node.disabled || node.closest("[hidden]")) return false;
    if (els.sidebar.contains(node) && els.sidebar.hidden) return false;
    return node.getClientRects().length > 0;
  }

  function syncSidebarPresentation() {
    var glossaryOpen = !els.glossaryModal.hidden;
    if (isNarrowViewport()) {
      var open = els.workspace.classList.contains("drawer-open");
      els.drawerBackdrop.hidden = !open;
      els.btnSidebarToggle.setAttribute("aria-expanded", open ? "true" : "false");
      setSidebarHiddenState(!open, open);
      if (!glossaryOpen) {
        setMobileBackgroundInert(open);
      }
      if (!open && els.sidebar.contains(document.activeElement)) {
        els.btnSidebarToggle.focus();
      }
    } else {
      els.workspace.classList.remove("drawer-open");
      els.drawerBackdrop.hidden = true;
      state.drawerTrigger = null;
      if (!glossaryOpen) {
        setMobileBackgroundInert(false);
      }
      els.workspace.classList.toggle("sidebar-collapsed", state.sidebarCollapsed);
      els.btnSidebarToggle.setAttribute("aria-expanded", state.sidebarCollapsed ? "false" : "true");
      setSidebarHiddenState(state.sidebarCollapsed, false);
      if (state.sidebarCollapsed && els.sidebar.contains(document.activeElement)) {
        els.btnSidebarToggle.focus();
      }
    }
  }

  function openMobileDrawer(focusTarget, triggerEl) {
    if (!isNarrowViewport()) return;
    if (!els.workspace.classList.contains("drawer-open")) {
      state.drawerTrigger = triggerEl || document.activeElement || els.btnSidebarToggle;
    }
    els.workspace.classList.add("drawer-open");
    els.drawerBackdrop.hidden = false;
    els.btnSidebarToggle.setAttribute("aria-expanded", "true");
    setSidebarHiddenState(false, true);
    setMobileBackgroundInert(true);

    var target = focusTarget || els.btnDrawerClose || els.searchInput;
    if (target && typeof target.focus === "function") {
      target.focus();
    }
  }

  function closeDrawerIfMobile(restoreFocus) {
    if (!els.workspace.classList.contains("drawer-open")) return;
    var trigger = state.drawerTrigger;
    state.drawerTrigger = null;
    els.workspace.classList.remove("drawer-open");
    els.drawerBackdrop.hidden = true;
    els.btnSidebarToggle.setAttribute("aria-expanded", "false");
    setSidebarHiddenState(true, false);
    if (els.glossaryModal.hidden) {
      setMobileBackgroundInert(false);
    }
    if (restoreFocus) {
      var target = canRestoreFocusTo(trigger) ? trigger : els.btnSidebarToggle;
      if (target && typeof target.focus === "function") {
        target.focus();
      }
    }
  }

  /* ---------- Glossary Modal ---------- */

  function renderGlossaryItems(filterText) {
    clearEl(els.glossaryList);
    var q = String(filterText || "").trim().toLowerCase();
    var matched = payload.glossary.filter(function (item) {
      if (!q) return true;
      return item.term.toLowerCase().indexOf(q) !== -1 || item.definition.toLowerCase().indexOf(q) !== -1;
    });

    if (matched.length === 0) {
      els.glossaryList.appendChild(el("p", { className: "search-empty", text: "没有匹配的术语条目。" }));
      return;
    }

    for (var i = 0; i < matched.length; i++) {
      var termEl = el("h3", { className: "glossary-term" });
      appendHighlightedText(termEl, matched[i].term, q);
      var defEl = el("p", { className: "glossary-def" });
      appendHighlightedText(defEl, matched[i].definition, q);
      els.glossaryList.appendChild(el("div", { className: "glossary-item" }, [termEl, defEl]));
    }
  }

  function openGlossaryModal(triggerEl) {
    if (!payload.glossary.length) return;
    if (isMobileDrawerOpen()) {
      closeDrawerIfMobile(false);
    }
    state.lastModalTrigger = triggerEl || document.activeElement;
    els.glossarySearch.value = "";
    renderGlossaryItems("");
    setGlossaryBackgroundInert(true);
    els.glossaryModal.hidden = false;
    els.glossarySearch.focus();
  }

  function closeGlossaryModal() {
    if (els.glossaryModal.hidden) return;
    els.glossaryModal.hidden = true;
    setGlossaryBackgroundInert(false);
    syncSidebarPresentation();
    var target = canRestoreFocusTo(state.lastModalTrigger) ? state.lastModalTrigger : els.btnGlossary;
    state.lastModalTrigger = null;
    if (target && typeof target.focus === "function") {
      target.focus();
    }
  }

  /* ---------- Full-Book Print Builder & Print Lifecycle ---------- */

  function injectPrintArticleHeaders() {
    for (var i = 0; i < articles.length; i++) {
      var art = articles[i];
      if (!art || !art.el) continue;
      if (art.el.querySelector(":scope > .print-article-header")) continue;

      var firstHeading = art.el.querySelector("h1, h2");
      var sameTitleHeading = firstHeading && normalizeText(firstHeading.textContent) === normalizeText(art.title);
      if (sameTitleHeading) firstHeading.classList.add("legacy-dup-title");

      var headerChildren = [
        el("p", { className: "print-article-meta", text: "归档专题 · " + art.group })
      ];
      if (!sameTitleHeading) {
        headerChildren.push(el("h2", { className: "print-article-title", text: art.title }));
      }
      var headerBox = el("div", { className: "print-article-header", "aria-hidden": "true" }, headerChildren);
      art.el.insertBefore(headerBox, art.el.firstChild);
    }
  }

  function renderPrintQuizBlock(node) {
    var items = getQuizItems(node);
    if (!items.length) return null;

    var wrap = el("section", { className: "print-quiz" }, [
      el("h3", { className: "print-quiz-heading", text: "自测与参考答案" })
    ]);

    for (var i = 0; i < items.length; i++) {
      var q = items[i];
      var qPrefix = (items.length > 1 && !hasLeadingNumber(q.question)) ? (i + 1) + ". " : "";
      var itemEl = el("div", { className: "print-quiz-item" }, [
        el("p", { className: "print-quiz-q", text: qPrefix + q.question })
      ]);

      var ansWrap = el("div", { className: "print-quiz-a" });
      if (q.answer) {
        ansWrap.appendChild(el("p", { className: "print-quiz-a-line" }, [
          el("strong", { text: "参考答案：" }),
          q.answer
        ]));
      } else if (q.points && q.points.length > 0) {
        for (var p = 0; p < q.points.length; p++) {
          ansWrap.appendChild(el("p", { className: "print-quiz-a-line" }, [
            q.points[p].label ? el("strong", { text: q.points[p].label + "：" }) : null,
            q.points[p].text
          ]));
        }
      }
      itemEl.appendChild(ansWrap);
      wrap.appendChild(itemEl);
    }
    return wrap;
  }

  function buildPrintBook() {
    clearEl(els.printBook);
    if (els.printAppendix) {
      clearEl(els.printAppendix);
      els.printAppendix.hidden = true;
    }

    if (!payload.nodes.length && !articles.length && !payload.glossary.length) return;

    var subParts = [];
    if (payload.nodes.length) subParts.push("共 " + payload.nodes.length + " 节演进记录");
    if (articles.length) subParts.push(articles.length + " 篇归档专题");
    if (payload.glossary.length) subParts.push(payload.glossary.length + " 条附录术语");

    els.printBook.appendChild(el("div", { className: "print-book-header" }, [
      el("h1", { className: "print-book-title", text: "Folio 演进笔记" }),
      subParts.length ? el("p", { className: "print-book-sub", text: subParts.join("，") }) : null
    ]));

    for (var i = 0; i < payload.nodes.length; i++) {
      var node = payload.nodes[i];
      var status = node.status || (node.evidence ? "observed" : "not_run");
      var ev = node.evidence ? payload.evidence[node.evidence] : null;
      var rawTitle = resolveNodeTitle(node);
      var chapterHeading = hasLeadingNumber(rawTitle) ? rawTitle : (i + 1) + ". " + rawTitle;

      var sec = el("article", { className: "print-chapter" }, [
        el("h2", { className: "chapter-title", text: chapterHeading }),
        el("p", {
          className: "print-book-sub",
          text: [topicLabel(node.topic), STATUS_LABELS[status] || status, node.date || ""].filter(Boolean).join(" · ")
        })
      ]);

      if (node.problem) {
        sec.appendChild(el("h3", { className: "sub-label", text: "遇到的问题" }));
        sec.appendChild(el("p", { className: "prose-para", text: node.problem }));
      }
      if (Array.isArray(node.options) && node.options.length) {
        sec.appendChild(el("h3", { className: "sub-label", text: "候选方案" }));
        var alreadyNumbered = node.options.some(hasLeadingNumber);
        var optList = el(alreadyNumbered ? "ul" : "ol", { className: alreadyNumbered ? "print-options-plain" : null });
        for (var o = 0; o < node.options.length; o++) {
          optList.appendChild(el("li", { text: node.options[o] }));
        }
        sec.appendChild(optList);
      }
      if (node.decision) {
        sec.appendChild(el("h3", { className: "sub-label", text: "最终选定" }));
        sec.appendChild(el("p", { className: "prose-para", text: node.decision }));
      }
      if (node.reason) {
        sec.appendChild(el("h3", { className: "sub-label", text: "选择理由" }));
        sec.appendChild(el("p", { className: "prose-para", text: node.reason }));
      }

      if (status === "not_run" || !node.evidence) {
        sec.appendChild(el("div", { className: "untested-notice" }, [
          el("p", { className: "untested-notice-title", text: "尚未实测" }),
          el("p", { text: "尚未执行实测，暂不记录结果与结论。" })
        ]));
      } else {
        if (node.verification) {
          sec.appendChild(el("h3", { className: "sub-label", text: "验证方式" }));
          sec.appendChild(el("p", { className: "prose-para", text: node.verification }));
        }
        sec.appendChild(renderEvidencePlates(node.evidence, false));
        if (node.failure) {
          sec.appendChild(el("div", { className: "failure-callout" }, [
            el("h3", { className: "sub-label", text: "失败现象" }),
            el("p", { className: "prose-para", text: node.failure })
          ]));
        }
        if (node.retest) {
          sec.appendChild(el("h3", { className: "sub-label", text: "复测情况" }));
          sec.appendChild(el("p", { className: "prose-para", text: node.retest }));
        }
        if (node.conclusion) {
          sec.appendChild(el("div", { className: "conclusion-callout" }, [
            el("h3", { className: "sub-label", text: "结论与边界" }),
            el("p", { className: "prose-para", text: node.conclusion })
          ]));
        }
      }

      if (ev) {
        var execLabel = ev.execution_source ? (EXEC_LABELS[ev.execution_source] || GRADING_LABELS[ev.execution_source] || ev.execution_source) : "";
        var gradeLabel = ev.grading_source ? (GRADING_LABELS[ev.grading_source] || EXEC_LABELS[ev.grading_source] || ev.grading_source) : "";
        var metaText = [
          INTENT_LABELS[ev.intent] || "仅作历史复盘",
          "类型：" + (KIND_LABELS[ev.kind] || ev.kind),
          ev.version ? "版本：" + ev.version : "",
          execLabel ? "执行：" + execLabel : "",
          gradeLabel ? "判定：" + gradeLabel : ""
        ].filter(Boolean).join(" · ");
        sec.appendChild(el("div", { className: "print-meta-box", text: metaText }));
      }

      var printQuiz = renderPrintQuizBlock(node);
      if (printQuiz) {
        sec.appendChild(printQuiz);
      }

      els.printBook.appendChild(sec);
    }

    injectPrintArticleHeaders();

    if (els.printAppendix && payload.glossary.length > 0) {
      els.printAppendix.hidden = false;
      var gSec = el("section", { className: "print-chapter" }, [
        el("h2", { className: "chapter-title", text: "附录：术语速查" })
      ]);
      for (var g = 0; g < payload.glossary.length; g++) {
        gSec.appendChild(el("p", { className: "prose-para" }, [
          el("strong", { text: payload.glossary[g].term + "：" }),
          payload.glossary[g].definition
        ]));
      }
      els.printAppendix.appendChild(gSec);
    }
  }

  function enterPrintMode() {
    if (state.inPrintMode) return;
    state.inPrintMode = true;
    state.printOpenedDetails = [];
    if (!els.articlesHost) return;
    var detailsList = els.articlesHost.querySelectorAll("details");
    for (var i = 0; i < detailsList.length; i++) {
      if (!detailsList[i].open) {
        detailsList[i].open = true;
        state.printOpenedDetails.push(detailsList[i]);
      }
    }
  }

  function exitPrintMode() {
    if (!state.inPrintMode) return;
    state.inPrintMode = false;
    for (var i = 0; i < state.printOpenedDetails.length; i++) {
      state.printOpenedDetails[i].open = false;
    }
    state.printOpenedDetails = [];
  }

  /* ---------- Event Wiring ---------- */

  function bindEvents() {
    els.btnSidebarToggle.addEventListener("click", function () {
      if (isNarrowViewport()) {
        if (els.workspace.classList.contains("drawer-open")) {
          closeDrawerIfMobile(true);
        } else {
          openMobileDrawer(els.btnDrawerClose, els.btnSidebarToggle);
        }
      } else {
        state.sidebarCollapsed = !state.sidebarCollapsed;
        persistState();
        syncSidebarPresentation();
      }
    });

    els.btnDrawerClose.addEventListener("click", function () {
      closeDrawerIfMobile(true);
    });

    els.drawerBackdrop.addEventListener("click", function () {
      closeDrawerIfMobile(true);
    });

    els.btnSearchFocus.addEventListener("click", function () {
      if (isNarrowViewport()) {
        openMobileDrawer(els.searchInput, els.btnSearchFocus);
      } else {
        if (state.sidebarCollapsed) {
          state.sidebarCollapsed = false;
          persistState();
          syncSidebarPresentation();
        }
        els.searchInput.focus();
      }
      els.searchInput.select();
    });

    if (payload.glossary.length > 0) {
      els.btnGlossary.hidden = false;
      els.btnGlossary.addEventListener("click", function () {
        openGlossaryModal(els.btnGlossary);
      });
    } else {
      els.btnGlossary.hidden = true;
    }

    els.btnGlossaryClose.addEventListener("click", closeGlossaryModal);
    els.glossaryModal.addEventListener("click", function (e) {
      if (e.target === els.glossaryModal) closeGlossaryModal();
    });
    els.glossarySearch.addEventListener("input", function () {
      renderGlossaryItems(els.glossarySearch.value);
    });

    els.btnPrint.addEventListener("click", function () {
      window.print();
    });

    window.addEventListener("beforeprint", enterPrintMode);
    window.addEventListener("afterprint", exitPrintMode);
    if (window.matchMedia) {
      var printMql = window.matchMedia("print");
      var onPrintMediaChange = function (e) {
        if (e.matches) {
          enterPrintMode();
        } else {
          exitPrintMode();
        }
      };
      if (typeof printMql.addEventListener === "function") {
        printMql.addEventListener("change", onPrintMediaChange);
      } else if (typeof printMql.addListener === "function") {
        printMql.addListener(onPrintMediaChange);
      }
    }

    /* Search input with IME composition guard */
    els.searchInput.addEventListener("compositionstart", function () {
      state.isComposing = true;
    });
    els.searchInput.addEventListener("compositionend", function () {
      state.isComposing = false;
      state.searchQuery = els.searchInput.value;
      renderSearchResults();
    });
    els.searchInput.addEventListener("input", function () {
      if (state.isComposing) return;
      state.searchQuery = els.searchInput.value;
      renderSearchResults();
    });
    els.searchClear.addEventListener("click", function () {
      clearSearch(true);
    });

    els.filterStrip.addEventListener("change", function () {
      state.topicFilter = els.filterStrip.value;
      renderSearchResults();
    });

    /* Unread filter */
    els.btnUnreadFilter.addEventListener("click", function () {
      state.unreadOnly = !state.unreadOnly;
      els.btnUnreadFilter.setAttribute("aria-pressed", state.unreadOnly ? "true" : "false");
      renderSearchResults();
    });

    /* Inline two-step reset read progress (no window.confirm) */
    els.btnResetRead.addEventListener("click", function () {
      var mode = els.btnResetRead.getAttribute("data-confirm");
      if (mode !== "armed") {
        els.btnResetRead.setAttribute("data-confirm", "armed");
        els.btnResetRead.textContent = "确认清空已读";
        window.clearTimeout(state.resetConfirmTimer);
        state.resetConfirmTimer = window.setTimeout(function () {
          els.btnResetRead.setAttribute("data-confirm", "idle");
          els.btnResetRead.textContent = "重置已读";
        }, 4000);
        return;
      }
      window.clearTimeout(state.resetConfirmTimer);
      els.btnResetRead.setAttribute("data-confirm", "idle");
      els.btnResetRead.textContent = "重置已读";
      state.readSet.clear();
      persistState();
      updateProgressUI();
      renderSearchResults();
      if (state.active) {
        var activeBtn = (els.nodeView.hidden ? els.articleHeaderBar : els.nodeView).querySelector(".action-btn[aria-pressed]");
        if (activeBtn) {
          activeBtn.setAttribute("aria-pressed", "false");
          activeBtn.querySelector("span").textContent = "标记已读";
        }
      }
      announce("已清空全部已读标记");
    });

    /* Internal hash link delegation (works for TOC, related links, SVG links, legacy anchors & double-clicks) */
    document.addEventListener("click", function (e) {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
        return;
      }
      var targetEl = e.target;
      while (targetEl && targetEl !== document) {
        if (targetEl.tagName && targetEl.tagName.toLowerCase() === "a") {
          var href = targetEl.getAttribute("href");
          if (href && href.charAt(0) === "#" && href.length > 1) {
            var rawId = safeDecodeHash(href);
            if (rawId === "main-content") {
              return;
            }
            var resolved = resolveTarget(rawId);
            if (resolved) {
              e.preventDefault();
              state.pendingMatch = null;
              var wasDrawer = isMobileDrawerOpen();
              closeDrawerIfMobile(false);
              var currentHash = safeDecodeHash(window.location.hash);
              if (currentHash === rawId) {
                activateTarget(resolved, true, null);
              } else {
                window.location.hash = "#" + encodeAnchorId(rawId);
              }
              if (wasDrawer && els.mainContent) {
                try {
                  els.mainContent.focus({ preventScroll: true });
                } catch (_) {
                  els.mainContent.focus();
                }
              }
              return;
            }
          }
          break;
        }
        targetEl = targetEl.parentNode;
      }
    });

    window.addEventListener("hashchange", function () {
      if (!applyHash() && !window.location.hash && state.initialId) {
        var fallbackTarget = resolveTarget(state.initialId);
        if (fallbackTarget) {
          activateTarget(fallbackTarget, true, null);
        }
      }
    });

    window.addEventListener("resize", function () {
      syncSidebarPresentation();
      refreshDagScrollIndicators(document);
    });

    /* Keyboard shortcuts (excluding inputs, IME, and browser modifier combinations) */
    document.addEventListener("keydown", function (e) {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;

      if (!els.glossaryModal.hidden) {
        if (e.key === "Escape") {
          e.preventDefault();
          closeGlossaryModal();
          return;
        }
        trapContainerTab(e, els.glossaryModal);
        return;
      }

      if (isMobileDrawerOpen()) {
        if (e.key === "Escape") {
          e.preventDefault();
          closeDrawerIfMobile(true);
          return;
        }
        if (e.key === "Tab") {
          trapContainerTab(e, els.sidebar);
          return;
        }
      }

      if (e.key === "Escape") {
        if (document.activeElement === els.searchInput) {
          e.preventDefault();
          if (els.searchInput.value) {
            clearSearch(true);
          } else {
            els.searchInput.blur();
          }
        }
        return;
      }

      var activeTag = document.activeElement ? document.activeElement.tagName.toLowerCase() : "";
      var isEditable = activeTag === "input" || activeTag === "textarea" || activeTag === "select" ||
        (document.activeElement && document.activeElement.isContentEditable);
      if (isEditable) return;

      if (e.key === "/") {
        e.preventDefault();
        if (isNarrowViewport()) {
          if (isMobileDrawerOpen()) {
            els.searchInput.focus();
          } else {
            openMobileDrawer(els.searchInput, document.activeElement);
          }
        } else {
          if (state.sidebarCollapsed) {
            state.sidebarCollapsed = false;
            persistState();
            syncSidebarPresentation();
          }
          els.searchInput.focus();
        }
        els.searchInput.select();
      }
    });
  }

  /* ---------- Bootstrap ---------- */

  function init() {
    buildNodeIndexes();
    buildArticleIndexes();
    buildReadingOrder();
    syncSidebarPresentation();
    updateProgressUI();
    renderFilterStrip();
    bindEvents();

    if (!payload.ok && articles.length === 0) {
      els.nodeView.appendChild(el("div", { className: "empty-state-box", text: payload.error || "暂无可阅读内容。" }));
      els.evidenceRail.hidden = true;
      els.chapterPager.hidden = true;
      return;
    }

    if (readingOrder.length === 0) {
      els.nodeView.appendChild(el("div", { className: "empty-state-box", text: "当前手册尚未包含章节内容。" }));
      els.evidenceRail.hidden = true;
      els.chapterPager.hidden = true;
      return;
    }

    buildPrintBook();
    if (window.matchMedia && window.matchMedia("print").matches) {
      enterPrintMode();
    }

    /* Route priority: URL hash -> persisted lastId -> first item */
    var matchedHash = applyHash();
    if (!matchedHash) {
      var initialTarget = persisted.lastId ? resolveTarget(persisted.lastId) : null;
      if (!initialTarget) {
        initialTarget = resolveTarget(readingOrder[0].id);
      }
      if (initialTarget) {
        state.initialId = initialTarget.id;
        activateTarget(initialTarget, false, null);
      }
    } else if (state.active) {
      state.initialId = state.active.id;
    }
  }

  init();
})();
