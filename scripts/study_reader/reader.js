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
    observed: "已有实测记录",
    archived: "归档复盘记录",
    not_run: "尚未实测"
  };

  var KIND_LABELS = {
    frozen_case: "冻结单题回放",
    preregistered_holdout: "预登记独立确认集",
    aggregate_audit: "跨套件汇总审计",
    archive_note: "归档复盘说明"
  };

  var EXEC_LABELS = {
    frozen_replay: "冻结归档回放",
    local_execution: "本机规则执行",
    mixed_suites: "多套件混合来源"
  };

  var GRADING_LABELS = {
    interval_containment: "半开区间包含判定",
    coordinate_rule: "坐标规则判定",
    control_review: "负控逐项审查"
  };

  var INTENT_LABELS = {
    history_only: "仅作历史复盘（不作上线资格）"
  };

  var FALLBACK_TITLES = {
    "crop-loss": "窗口裁剪为什么会把答案切丢",
    "wrong-citation": "引用编号合法，为何错引仍写入笔记",
    "compiler-fault": "公式渲染故障为何不能直接记零",
    "tool-checks": "无模型条件下如何核验规则与拦截",
    "control-audit": "步骤全部跑完，为何不能合并报总通过率",
    "language-test": "融合检索在独立确认集上领先词法对照吗",
    "memory-learning": "跨会话沉淀可复用步骤能否减少下次纠正"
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
    lastModalTrigger: null,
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
    if (FALLBACK_TITLES[node.id]) {
      return FALLBACK_TITLES[node.id];
    }
    return firstSentence(node.problem, 26) || node.id;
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
        status: "article"
      });
    }
  }

  function buildNodeSearchText(node) {
    var parts = [
      node.id,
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
        parts.push(disp.label, disp.scope);
        if (Array.isArray(disp.readings)) {
          for (var r = 0; r < disp.readings.length; r++) {
            var rd = disp.readings[r];
            if (isPlainObject(rd)) parts.push(rd.label, rd.value, rd.note);
          }
        }
      }
    }
    return parts.filter(function (x) { return x !== null && x !== undefined && String(x).trim() !== ""; }).join(" ");
  }

  /* ---------- DOM References ---------- */

  var els = {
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
    var groups = [];
    var seen = new Set();
    for (var i = 0; i < readingOrder.length; i++) {
      var item = readingOrder[i];
      if (!seen.has(item.groupKey)) {
        seen.add(item.groupKey);
        groups.push({ key: item.groupKey, label: item.groupLabel });
      }
    }
    if (groups.length <= 1) {
      els.filterStrip.hidden = true;
      return;
    }
    els.filterStrip.hidden = false;

    var allBtn = el("button", {
      type: "button",
      className: "filter-chip",
      "aria-pressed": state.topicFilter === "all" ? "true" : "false",
      text: "全部"
    });
    allBtn.addEventListener("click", function () {
      state.topicFilter = "all";
      renderFilterStrip();
      renderSidebarList();
    });
    els.filterStrip.appendChild(allBtn);

    for (var g = 0; g < groups.length; g++) {
      (function (grp) {
        var btn = el("button", {
          type: "button",
          className: "filter-chip",
          "aria-pressed": state.topicFilter === grp.key ? "true" : "false",
          text: grp.label
        });
        btn.addEventListener("click", function () {
          state.topicFilter = state.topicFilter === grp.key ? "all" : grp.key;
          renderFilterStrip();
          renderSidebarList();
        });
        els.filterStrip.appendChild(btn);
      })(groups[g]);
    }
  }

  function makeReadIcon(isRead) {
    if (isRead) {
      return svgEl("svg", { viewBox: "0 0 16 16", width: 13, height: 13, "aria-hidden": "true" }, [
        svgEl("circle", { cx: 8, cy: 8, r: 6.5, fill: "none", stroke: "currentColor", "stroke-width": 1.4 }),
        svgEl("path", { d: "M5.2 8.2l2 2 3.8-4", fill: "none", stroke: "currentColor", "stroke-width": 1.5, "stroke-linecap": "round", "stroke-linejoin": "round" })
      ]);
    }
    return svgEl("svg", { viewBox: "0 0 16 16", width: 13, height: 13, "aria-hidden": "true" }, [
      svgEl("circle", { cx: 8, cy: 8, r: 3.2, fill: "none", stroke: "currentColor", "stroke-width": 1.3 })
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
        renderSidebarList();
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
            makeChevronIcon(),
            el("span", { text: group.label })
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
            }, [makeReadIcon(isRead)]),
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
    var clean = String(text || "").replace(/\s+/g, " ").trim();
    var idx = clean.toLowerCase().indexOf(query.toLowerCase());
    if (idx === -1) return clean.slice(0, 72) + (clean.length > 72 ? "…" : "");
    var start = Math.max(0, idx - 22);
    var end = Math.min(clean.length, idx + query.length + 46);
    return (start > 0 ? "…" : "") + clean.slice(start, end) + (end < clean.length ? "…" : "");
  }

  function renderSearchResults() {
    var q = state.searchQuery.trim();
    els.searchClear.hidden = !q;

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

      var haystack = "";
      if (item.type === "node") {
        haystack = buildNodeSearchText(nodesById.get(item.id));
      } else {
        var art = articlesBySlug.get(item.id);
        haystack = art ? art.searchText : "";
      }
      if (haystack.toLowerCase().indexOf(lowerQ) !== -1) {
        matches.push({
          item: item,
          snippet: extractSnippet(haystack, q)
        });
      }
    }

    els.tocNav.hidden = true;
    els.searchResults.hidden = false;
    els.searchStatus.hidden = false;
    els.searchStatus.textContent = matches.length > 0
      ? "匹配 " + matches.length + " 项"
      : "未找到与“" + q + "”相关的内容";

    clearEl(els.searchResults);

    if (matches.length === 0) {
      var empty = el("div", { className: "search-empty" }, [
        el("p", { text: "没有找到匹配的章节或旧文内容。" })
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
          el("span", { className: "search-result-meta", text: entry.item.groupLabel })
        ]);
        var snip = el("p", { className: "search-result-snippet" });
        appendHighlightedText(snip, entry.snippet, q);
        btn.appendChild(head);
        btn.appendChild(snip);
        btn.addEventListener("click", function () {
          navigateToId(entry.item.id);
          closeDrawerIfMobile();
        });
        els.searchResults.appendChild(btn);
      })(matches[m]);
    }
  }

  function renderSidebarList() {
    if (state.searchQuery.trim()) {
      renderSearchResults();
    } else {
      els.searchStatus.hidden = true;
      els.searchResults.hidden = true;
      els.tocNav.hidden = false;
      renderTOC();
    }
  }

  function clearSearch(focusInput) {
    state.searchQuery = "";
    els.searchInput.value = "";
    els.searchClear.hidden = true;
    renderSidebarList();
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
      role: "img",
      "aria-label": "演进节点因果关系图，共 " + nodes.length + " 个节点"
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
        svgEl("path", { d: "M0 1L7 4L0 7z", fill: "#8c877a" })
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
        svgEl("path", { d: "M0 1L7 4L0 7z", fill: "#135d56" })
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
          stroke: isRelated ? "#135d56" : "#a8a295",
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
        "aria-label": label + (isUntested ? "（尚未实测）" : "")
      });
      link.appendChild(svgEl("title", { text: label }));

      link.appendChild(svgEl("rect", {
        x: info.x,
        y: info.y,
        width: boxW,
        height: boxH,
        rx: 3,
        fill: isCurrent ? "#e6f0ee" : (isUntested ? "#f7ece5" : "#fcfbf8"),
        stroke: isCurrent ? "#135d56" : (isUntested ? "#c9967a" : "#bdb7a8"),
        "stroke-width": isCurrent ? 1.8 : 1.1,
        "stroke-dasharray": isUntested && !isCurrent ? "4 2.5" : null
      }));

      link.appendChild(svgEl("text", {
        x: info.x + 10,
        y: info.y + 18,
        fill: isCurrent ? "#0d4540" : "#1a201e",
        "font-size": 12,
        "font-weight": isCurrent ? 700 : 500,
        text: shortLabel
      }));

      link.appendChild(svgEl("text", {
        x: info.x + 10,
        y: info.y + 34,
        fill: isUntested ? "#9c4a1e" : "#646e6a",
        "font-size": 10.5,
        text: topicLabel(info.node.topic) + (isUntested ? " · 未测" : "")
      }));

      svg.appendChild(link);
    });

    return svg;
  }

  function renderCausalSection(node) {
    var box = el("section", { className: "causal-box", "aria-label": "演进因果位置" });
    var head = el("div", { className: "causal-head" }, [
      el("span", { className: "causal-kicker", text: "演进因果位置" })
    ]);

    var dagPanel = el("div", { className: "dag-panel", hidden: !state.dagExpanded });
    if (payload.nodes.length > 1) {
      var mapBtn = el("button", {
        type: "button",
        className: "causal-map-btn",
        "aria-expanded": state.dagExpanded ? "true" : "false",
        text: state.dagExpanded ? "收起演进全图" : "展开演进全图"
      });
      mapBtn.addEventListener("click", function () {
        state.dagExpanded = !state.dagExpanded;
        mapBtn.setAttribute("aria-expanded", state.dagExpanded ? "true" : "false");
        mapBtn.textContent = state.dagExpanded ? "收起演进全图" : "展开演进全图";
        dagPanel.hidden = !state.dagExpanded;
        if (state.dagExpanded && !dagPanel.firstChild) {
          populateDagPanel(dagPanel, node.id);
        }
      });
      head.appendChild(mapBtn);
    }
    box.appendChild(head);

    var parents = Array.isArray(node.parents) ? node.parents.filter(function (pid) { return nodesById.has(pid); }) : [];
    var children = (childrenById.get(node.id) || []).filter(function (cid) { return nodesById.has(cid); });

    var parentCol = el("div", { className: "lineage-col" }, [
      el("span", { className: "lineage-col-label", text: "前因节点" })
    ]);
    if (parents.length === 0) {
      parentCol.appendChild(el("div", { className: "lineage-empty", text: "独立问题起点" }));
    } else {
      for (var p = 0; p < parents.length; p++) {
        var pn = nodesById.get(parents[p]);
        parentCol.appendChild(el("a", {
          className: "lineage-node",
          href: "#" + encodeAnchorId(pn.id),
          text: resolveNodeTitle(pn)
        }));
      }
    }

    var currentCol = el("div", { className: "lineage-col" }, [
      el("span", { className: "lineage-col-label", text: "当前节点" }),
      el("div", {
        className: "lineage-node lineage-node-current" + (node.status === "not_run" ? " lineage-node-untested" : ""),
        text: resolveNodeTitle(node)
      })
    ]);

    var childCol = el("div", { className: "lineage-col" }, [
      el("span", { className: "lineage-col-label", text: "后续分支" })
    ]);
    if (children.length === 0) {
      childCol.appendChild(el("div", { className: "lineage-empty", text: "当前分支末端" }));
    } else {
      for (var c = 0; c < children.length; c++) {
        var cn = nodesById.get(children[c]);
        var label = resolveNodeTitle(cn) + (cn.status === "not_run" ? "（未测）" : "");
        childCol.appendChild(el("a", {
          className: "lineage-node" + (cn.status === "not_run" ? " lineage-node-untested" : ""),
          href: "#" + encodeAnchorId(cn.id),
          text: label
        }));
      }
    }

    box.appendChild(el("div", { className: "lineage-flow" }, [
      parentCol,
      el("span", { className: "lineage-arrow", "aria-hidden": "true", text: "→" }),
      currentCol,
      el("span", { className: "lineage-arrow", "aria-hidden": "true", text: "→" }),
      childCol
    ]));

    if (state.dagExpanded && payload.nodes.length > 1) {
      populateDagPanel(dagPanel, node.id);
    }
    box.appendChild(dagPanel);
    return box;
  }

  function populateDagPanel(container, currentId) {
    clearEl(container);
    container.appendChild(el("p", {
      className: "dag-caption",
      text: "实线为已有记录节点，虚线为未测分支；点击任意节点可直接跳转。"
    }));
    var frame = el("div", { className: "scroll-frame" });
    var svg = buildFullDagSvg(currentId);
    if (svg) frame.appendChild(svg);
    container.appendChild(frame);
  }

  /* ---------- Evidence Charts & Tables (100% Dynamic) ---------- */

  function renderIntervalPlate(result, interactive) {
    if (!isPlainObject(result) || !Array.isArray(result.target) || result.target.length < 3 || !isPlainObject(result.windows)) {
      return null;
    }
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
      if (!Array.isArray(pair) || pair.length < 2) continue;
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

    var span = Math.max(1, maxCoord - minCoord);
    var svgW = 640;
    var labelW = 148;
    var rightPad = 148;
    var plotX = labelW;
    var plotW = svgW - labelW - rightPad;
    var topAxisY = 34;
    var rowH = 34;
    var svgH = topAxisY + winEntries.length * rowH + 24;

    function xOf(val) {
      return plotX + ((val - minCoord) / span) * plotW;
    }

    var tX1 = xOf(tStart);
    var tX2 = xOf(tEnd);

    var svg = svgEl("svg", {
      class: "interval-svg",
      width: svgW,
      height: svgH,
      viewBox: "0 0 " + svgW + " " + svgH,
      role: "img",
      "aria-label": "半开区间保留对照图：目标 " + pageRef + " [" + tStart + "," + tEnd + ")，共比较 " + winEntries.length + " 个窗口"
    });

    /* Target vertical highlight band */
    svg.appendChild(svgEl("rect", {
      x: tX1,
      y: topAxisY - 6,
      width: Math.max(2, tX2 - tX1),
      height: winEntries.length * rowH + 10,
      fill: "#e6f0ee",
      stroke: "#135d56",
      "stroke-width": 1,
      "stroke-dasharray": "3 2"
    }));

    /* Axis line */
    svg.appendChild(svgEl("line", {
      x1: plotX,
      y1: topAxisY - 6,
      x2: plotX + plotW,
      y2: topAxisY - 6,
      stroke: "#c4beb0",
      "stroke-width": 1
    }));

    /* Axis labels: min, target range, max */
    svg.appendChild(svgEl("text", {
      x: plotX,
      y: 16,
      fill: "#646e6a",
      "font-size": 11,
      "font-family": "ui-monospace, Menlo, Consolas, monospace",
      text: String(minCoord)
    }));
    svg.appendChild(svgEl("text", {
      x: (tX1 + tX2) / 2,
      y: 16,
      "text-anchor": "middle",
      fill: "#0d4540",
      "font-size": 11,
      "font-weight": 600,
      "font-family": "ui-monospace, Menlo, Consolas, monospace",
      text: "目标 " + pageRef + " [" + tStart + "," + tEnd + ")"
    }));
    svg.appendChild(svgEl("text", {
      x: plotX + plotW,
      y: 16,
      "text-anchor": "end",
      fill: "#646e6a",
      "font-size": 11,
      "font-family": "ui-monospace, Menlo, Consolas, monospace",
      text: String(maxCoord)
    }));

    /* Window rows */
    for (var r = 0; r < winEntries.length; r++) {
      var w = winEntries[r];
      var yMid = topAxisY + r * rowH + rowH / 2;
      var barY = yMid - 8;
      var bx1 = xOf(w.start);
      var bx2 = xOf(w.end);
      var isFull = w.key === "full";
      var barFill = isFull ? "#d7dfd9" : (w.contained ? "#135d56" : "#b86335");
      var barStroke = isFull ? "#52615c" : (w.contained ? "#0d4540" : "#8c3d15");

      /* Track guide */
      svg.appendChild(svgEl("line", {
        x1: plotX,
        y1: yMid,
        x2: plotX + plotW,
        y2: yMid,
        stroke: "#eae6dc",
        "stroke-width": 1
      }));

      /* Window label */
      svg.appendChild(svgEl("text", {
        x: labelW - 10,
        y: yMid + 4,
        "text-anchor": "end",
        fill: "#1a201e",
        "font-size": 12,
        "font-weight": isFull || w.contained ? 600 : 400,
        text: w.label
      }));

      /* Window bar */
      svg.appendChild(svgEl("rect", {
        x: bx1,
        y: barY,
        width: Math.max(2, bx2 - bx1),
        height: 16,
        rx: 2,
        fill: barFill,
        stroke: barStroke,
        "stroke-width": 1
      }));

      /* Right coordinate & containment status */
      var statusText = w.contained ? "完整保留" : "未留齐";
      svg.appendChild(svgEl("text", {
        x: plotX + plotW + 10,
        y: yMid + 4,
        fill: w.contained ? "#135d56" : "#9c4a1e",
        "font-size": 11.5,
        "font-family": "ui-monospace, Menlo, Consolas, monospace",
        text: "[" + w.start + "," + w.end + ") " + statusText
      }));
    }

    var plate = el("div", { className: "evidence-plate" }, [
      el("div", { className: "plate-head" }, [
        el("h4", { className: "plate-title", text: "窗口半开区间保留对照" }),
        el("span", { className: "plate-scope", text: "目标位置 " + pageRef + " [" + tStart + "," + tEnd + ")" })
      ]),
      el("div", { className: "scroll-frame" }, [svg])
    ]);

    if (interactive) {
      var controls = el("div", { className: "interval-controls", role: "group", "aria-label": "查看单个窗口坐标核对" });
      var readout = el("div", { className: "interval-readout" });

      function describeWindow(w) {
        var detail = w.label + "：区间 [" + w.start + "," + w.end + ")，对照目标 [" + tStart + "," + tEnd + ")。";
        if (w.contained) {
          detail += "起点不晚于目标起点且终点不早于目标终点，目标区间完整保留。";
        } else {
          var reasons = [];
          if (w.start > tStart) reasons.push("左端起点 " + w.start + " 晚于目标起点 " + tStart);
          if (w.end < tEnd) reasons.push("右端终点 " + w.end + " 早于目标终点 " + tEnd);
          detail += "未完整包住目标（" + reasons.join("，") + "）。";
        }
        return detail;
      }

      var activeIdx = 0;
      var chipBtns = [];
      for (var c = 0; c < winEntries.length; c++) {
        (function (idx, item) {
          var chip = el("button", {
            type: "button",
            className: "interval-chip",
            "aria-pressed": idx === activeIdx ? "true" : "false",
            text: item.shortLabel
          });
          chip.addEventListener("click", function () {
            for (var b = 0; b < chipBtns.length; b++) {
              chipBtns[b].setAttribute("aria-pressed", b === idx ? "true" : "false");
            }
            readout.textContent = describeWindow(item);
          });
          chipBtns.push(chip);
          controls.appendChild(chip);
        })(c, winEntries[c]);
      }
      readout.textContent = describeWindow(winEntries[0]);
      plate.appendChild(controls);
      plate.appendChild(readout);
    }

    plate.appendChild(el("p", {
      className: "plate-note",
      text: "按半开区间 [起点,终点) 坐标直接绘制，仅呈现单题各窗口的覆盖差异，不外推至整体题集。"
    }));
    return plate;
  }

  function buildRawBarsSvg(entries, captionLabel) {
    if (!entries.length) return null;
    var maxVal = 0;
    for (var i = 0; i < entries.length; i++) {
      if (entries[i].value > maxVal) maxVal = entries[i].value;
    }
    if (maxVal <= 0) maxVal = 1;

    var svgW = 580;
    var labelW = 136;
    var rightW = 92;
    var barMaxW = svgW - labelW - rightW;
    var rowH = 28;
    var padY = 10;
    var svgH = padY * 2 + entries.length * rowH;

    var svg = svgEl("svg", {
      class: "bars-svg",
      width: svgW,
      height: svgH,
      viewBox: "0 0 " + svgW + " " + svgH,
      role: "img",
      "aria-label": captionLabel
    });

    for (var r = 0; r < entries.length; r++) {
      var item = entries[r];
      var y = padY + r * rowH;
      var w = Math.max(item.value > 0 ? 3 : 0, (item.value / maxVal) * barMaxW);
      var fill = item.tone === "ochre" ? "#b86335" : "#135d56";

      svg.appendChild(svgEl("text", {
        x: labelW - 10,
        y: y + 17,
        "text-anchor": "end",
        fill: "#1a201e",
        "font-size": 12,
        text: item.label
      }));
      svg.appendChild(svgEl("rect", {
        x: labelW,
        y: y + 5,
        width: barMaxW,
        height: 14,
        rx: 2,
        fill: "#efece4"
      }));
      if (w > 0) {
        svg.appendChild(svgEl("rect", {
          x: labelW,
          y: y + 5,
          width: w,
          height: 14,
          rx: 2,
          fill: fill
        }));
      }
      svg.appendChild(svgEl("text", {
        x: labelW + barMaxW + 10,
        y: y + 17,
        fill: "#1a201e",
        "font-size": 12,
        "font-family": "ui-monospace, Menlo, Consolas, monospace",
        text: formatNumber(item.value) + (item.unit ? " " + item.unit : "")
      }));
    }
    return svg;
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

  function renderAuditPlate(result) {
    if (!isPlainObject(result) || !isPlainObject(result.by_finding)) return null;
    var plate = el("div", { className: "evidence-plate" });

    var headChildren = [
      el("h4", { className: "plate-title", text: "跨套件审计与负控分类明细" })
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
        el("h5", { className: "audit-subtable-title", text: "步骤执行统计（与任务质量分开）" }),
        el("div", { className: "scroll-frame" }, [buildKVTable(result.steps, STEP_LABELS)])
      ]));
    }
    if (isPlainObject(result.coverage)) {
      grid.appendChild(el("div", null, [
        el("h5", { className: "audit-subtable-title", text: "覆盖与分母明细（各口径独立）" }),
        el("div", { className: "scroll-frame" }, [buildKVTable(result.coverage, COVERAGE_LABELS)])
      ]));
    }
    if (grid.childNodes.length) {
      plate.appendChild(grid);
    }

    plate.appendChild(el("h5", { className: "audit-subtable-title", text: "负控逐项发现分布（原始题次）" }));
    var findingKeys = Object.keys(result.by_finding);
    var barEntries = [];
    for (var i = 0; i < findingKeys.length; i++) {
      var fk = findingKeys[i];
      var fv = Number(result.by_finding[fk]);
      if (Number.isFinite(fv)) {
        var tone = (fk === "failed" || fk === "unverified" || fk === "missing_result" || fk === "detected") ? "ochre" : "teal";
        barEntries.push({
          label: FINDING_LABELS[fk] || fk,
          value: fv,
          unit: "",
          tone: tone
        });
      }
    }
    if (barEntries.length) {
      var svg = buildRawBarsSvg(barEntries, "负控逐项发现原始题次分布图");
      if (svg) {
        plate.appendChild(el("div", { className: "scroll-frame" }, [svg]));
      }
    }
    plate.appendChild(el("div", { className: "scroll-frame" }, [buildKVTable(result.by_finding, FINDING_LABELS)]));
    plate.appendChild(el("p", {
      className: "plate-note",
      text: "各项计数保持原始分母独立展示，不跨套件合并计算总通过率。"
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
        el("h4", { className: "plate-title", text: "预登记独立确认集对照（全语料）" }),
        el("span", { className: "plate-scope", text: "仅呈现原始分项计数" })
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
      text: "各方案独立统计，禁止跨变体相加；本表不推断额外得分或上线资格。"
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
        el("h4", { className: "plate-title", text: disp.label || "核定读数摘要" }),
        disp.scope ? el("span", { className: "plate-scope", text: disp.scope }) : null
      ])
    ]);

    if (hasReadings) {
      var strip = el("div", { className: "metric-strip" });
      for (var i = 0; i < disp.readings.length; i++) {
        var rd = disp.readings[i];
        if (!isPlainObject(rd)) continue;
        strip.appendChild(el("div", { className: "metric-item" }, [
          el("span", { className: "metric-label", text: rd.label || "" }),
          el("span", { className: "metric-value", text: formatNumber(rd.value) }),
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
        if (!Number.isFinite(num)) continue;
        entries.push({
          label: String(pt.label || ""),
          value: num,
          unit: pt.unit ? String(pt.unit) : "",
          tone: "teal"
        });
      }
      if (entries.length) {
        var svg = buildRawBarsSvg(entries, disp.label || "原始读数对比图");
        if (svg) {
          plate.appendChild(el("div", { className: "scroll-frame" }, [svg]));
        }
      }
    }

    return plate;
  }

  function renderEvidencePlates(evidenceKey, interactive) {
    var container = document.createDocumentFragment();
    if (!evidenceKey) return container;
    var ev = payload.evidence[evidenceKey];
    var disp = payload.display[evidenceKey];

    if (isPlainObject(disp)) {
      var dispPlate = renderDisplayPlate(disp);
      if (dispPlate) container.appendChild(dispPlate);
    }

    if (isPlainObject(ev) && isPlainObject(ev.result)) {
      var res = ev.result;
      if (Array.isArray(res.target) && isPlainObject(res.windows)) {
        var intervalPlate = renderIntervalPlate(res, interactive);
        if (intervalPlate) container.appendChild(intervalPlate);
      }
      if (isPlainObject(res.by_finding)) {
        var auditPlate = renderAuditPlate(res);
        if (auditPlate) container.appendChild(auditPlate);
      }
      if (isPlainObject(res.full_corpus)) {
        var holdoutPlate = renderHoldoutPlate(res);
        if (holdoutPlate) container.appendChild(holdoutPlate);
      }
    }
    return container;
  }

  /* ---------- Self-Test Quiz ---------- */

  function getQuizItems(node) {
    var raw = payload.quiz[node.id];
    var items = [];
    if (Array.isArray(raw)) {
      for (var i = 0; i < raw.length; i++) {
        if (isPlainObject(raw[i]) && raw[i].question && raw[i].answer) {
          items.push({ question: String(raw[i].question), answer: String(raw[i].answer), points: null });
        }
      }
    } else if (isPlainObject(raw) && raw.question && raw.answer) {
      items.push({ question: String(raw.question), answer: String(raw.answer), points: null });
    }

    if (items.length > 0) return items;

    /* Fallback recall exercise derived strictly from existing node decision/reason/conclusion */
    var isNotRun = node.status === "not_run" || !node.evidence;
    var qText = isNotRun
      ? "合上正文想一想：针对“" + resolveNodeTitle(node) + "”，计划采用怎样的对照与隔离方式？为什么目前不记收益？"
      : "合上正文回忆：面对“" + resolveNodeTitle(node) + "”，最终选了哪项方案、依据是什么，以及实测后的结论边界在哪里？";

    var points = [];
    if (node.decision) points.push({ label: "方案决策", text: node.decision });
    if (node.reason) points.push({ label: "选型依据", text: node.reason });
    if (node.conclusion) {
      points.push({ label: "结论局限", text: node.conclusion });
    } else if (isNotRun) {
      points.push({ label: "当前边界", text: "该分支尚未实测，暂不记录验证结果或收益结论。" });
    }

    return [{ question: qText, answer: null, points: points }];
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
            placeholder: "先写下你的判断或关键词，再展开参考答案核对…"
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
              el("span", { className: "quiz-answer-label", text: q.points[p].label }),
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

  function renderChapterActions(id, status) {
    var isRead = state.readSet.has(id);
    var feedback = el("span", { className: "action-feedback", "aria-live": "polite" });

    var readBtn = el("button", {
      type: "button",
      className: "action-btn",
      "aria-pressed": isRead ? "true" : "false",
      text: isRead ? "已读" : "标记已读"
    });
    readBtn.addEventListener("click", function () {
      if (state.readSet.has(id)) {
        state.readSet.delete(id);
        readBtn.setAttribute("aria-pressed", "false");
        readBtn.textContent = "标记已读";
        announce("已取消已读标记");
      } else {
        state.readSet.add(id);
        readBtn.setAttribute("aria-pressed", "true");
        readBtn.textContent = "已读";
        announce("已标记本节为已读");
      }
      persistState();
      updateProgressUI();
      renderSidebarList();
    });

    var copyBtn = el("button", {
      type: "button",
      className: "action-btn action-btn-subtle",
      text: "复制锚点"
    });
    copyBtn.addEventListener("click", function () {
      copyAnchor(id, feedback);
    });

    var row = el("div", { className: "chapter-actions" }, [readBtn, copyBtn]);

    if (status !== "article") {
      var jumpEv = el("button", {
        type: "button",
        className: "action-btn action-btn-subtle btn-jump-evidence",
        text: "查看来源栏"
      });
      jumpEv.addEventListener("click", function () {
        els.evidenceRail.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
      });
      row.appendChild(jumpEv);
    }

    row.appendChild(feedback);
    return row;
  }

  function renderNodeView(node) {
    clearEl(els.nodeView);

    var status = node.status || (node.evidence ? "observed" : "not_run");
    var statusBadgeClass = status === "not_run"
      ? "badge badge-not-run"
      : (status === "archived" ? "badge badge-archived" : "badge badge-observed");

    var header = el("header", { className: "chapter-header" }, [
      el("div", { className: "chapter-meta-row" }, [
        el("span", { className: "badge badge-topic", text: topicLabel(node.topic) }),
        el("span", { className: statusBadgeClass, text: STATUS_LABELS[status] || status }),
        node.date ? el("span", { className: "meta-date", text: node.date }) : null
      ]),
      el("h1", { className: "chapter-title", text: resolveNodeTitle(node) }),
      renderChapterActions(node.id, status)
    ]);
    els.nodeView.appendChild(header);

    /* Connected causal lineage */
    els.nodeView.appendChild(renderCausalSection(node));

    /* 1. Problem & Pain Point */
    if (node.problem) {
      els.nodeView.appendChild(el("section", { className: "note-section" }, [
        el("h2", { className: "section-heading", text: "具体问题与当时痛点" }),
        el("p", { className: "prose-para", text: node.problem })
      ]));
    }

    /* 2. Candidate Options */
    if (Array.isArray(node.options) && node.options.length > 0) {
      var list = el("ol", { className: "options-list" });
      for (var i = 0; i < node.options.length; i++) {
        list.appendChild(el("li", { className: "options-item" }, [
          el("span", { className: "options-num", text: String(i + 1).padStart(2, "0") }),
          el("span", { text: node.options[i] })
        ]));
      }
      els.nodeView.appendChild(el("section", { className: "note-section" }, [
        el("h2", { className: "section-heading", text: "候选方案" }),
        list
      ]));
    }

    /* 3. Decision & Rationale */
    if (node.decision || node.reason) {
      var decSec = el("section", { className: "note-section" }, [
        el("h2", { className: "section-heading", text: "如何决策与选型依据" })
      ]);
      if (node.decision) {
        decSec.appendChild(el("div", { className: "sub-block" }, [
          el("h3", { className: "sub-label", text: "选定方案" }),
          el("p", { className: "prose-para", text: node.decision })
        ]));
      }
      if (node.reason) {
        decSec.appendChild(el("div", { className: "sub-block" }, [
          el("h3", { className: "sub-label", text: "选型依据" }),
          el("p", { className: "prose-para", text: node.reason })
        ]));
      }
      els.nodeView.appendChild(decSec);
    }

    /* 4. Verification, Failure, Retest & Conclusion OR Untested Boundary */
    if (status === "not_run" || !node.evidence) {
      els.nodeView.appendChild(el("section", { className: "note-section" }, [
        el("h2", { className: "section-heading", text: "验证进展与边界" }),
        el("div", { className: "untested-notice" }, [
          el("p", { className: "untested-notice-title", text: "尚未实测" }),
          el("p", { text: "该分支当前仅完成对照思路与隔离设计，尚未执行独立验证；实测前不记录失败复测过程，也不写入收益结论。" })
        ])
      ]));
    } else {
      var verSec = el("section", { className: "note-section" }, [
        el("h2", { className: "section-heading", text: "验证、失败与复测" })
      ]);

      if (node.verification) {
        verSec.appendChild(el("div", { className: "sub-block" }, [
          el("h3", { className: "sub-label", text: "怎么验证" }),
          el("p", { className: "prose-para", text: node.verification })
        ]));
      }

      /* Dynamic charts & tables for this node's evidence */
      verSec.appendChild(renderEvidencePlates(node.evidence, true));

      if (node.failure) {
        verSec.appendChild(el("div", { className: "failure-callout" }, [
          el("h3", { className: "sub-label", text: "哪里失败" }),
          el("p", { className: "prose-para", text: node.failure })
        ]));
      }

      if (node.retest) {
        verSec.appendChild(el("div", { className: "sub-block" }, [
          el("h3", { className: "sub-label", text: "怎么复测" }),
          el("p", { className: "prose-para", text: node.retest })
        ]));
      }

      if (node.conclusion) {
        verSec.appendChild(el("div", { className: "conclusion-callout" }, [
          el("h3", { className: "sub-label", text: "结论与局限" }),
          el("p", { className: "prose-para", text: node.conclusion })
        ]));
      }

      els.nodeView.appendChild(verSec);
    }

    /* 5. Self-Test Recall */
    var quizEl = renderQuizSection(node);
    if (quizEl) {
      els.nodeView.appendChild(quizEl);
    }
  }

  function renderEvidenceRailForNode(node) {
    clearEl(els.evidenceRail);
    els.evidenceRail.hidden = false;

    var evKey = node.evidence;
    var ev = evKey ? payload.evidence[evKey] : null;
    var disp = evKey ? payload.display[evKey] : null;

    var srcSec = el("section", { className: "rail-section" }, [
      el("h2", { className: "rail-title", text: "分母、来源与口径" })
    ]);

    if (!ev) {
      srcSec.appendChild(el("div", { className: "boundary-pill", text: "当前未测，暂无实测证据绑定" }));
      srcSec.appendChild(el("p", {
        className: "rail-empty",
        text: "待取得独立测试结果后再挂接来源与版本记录，不借用其他模块数据。"
      }));
    } else {
      srcSec.appendChild(el("div", {
        className: "boundary-pill",
        text: INTENT_LABELS[ev.intent] || "仅作历史记录，不作上线资格"
      }));

      var dl = el("dl", { className: "rail-dl" });
      function addRow(label, value, isMono) {
        if (value === null || value === undefined || value === "") return;
        dl.appendChild(el("div", { className: "rail-row" }, [
          el("dt", { className: "rail-dt", text: label }),
          el("dd", { className: "rail-dd" + (isMono ? " meta-val-mono" : ""), text: String(value) })
        ]));
      }

      addRow("证据类型", KIND_LABELS[ev.kind] || ev.kind, false);
      addRow("版本标识", ev.version, true);
      addRow("记录日期", ev.date, true);
      if (ev.execution_source) {
        addRow("执行来源", EXEC_LABELS[ev.execution_source] || ev.execution_source, false);
      }
      if (ev.grading_source) {
        addRow("判定口径", GRADING_LABELS[ev.grading_source] || ev.grading_source, false);
      }
      if (Array.isArray(ev.tags) && ev.tags.length > 0) {
        addRow("来源标签", ev.tags.join(" · "), true);
      }
      srcSec.appendChild(dl);

      if (ev.result === null && !isPlainObject(disp)) {
        srcSec.appendChild(el("p", {
          className: "rail-empty",
          text: "该条为归档复盘记录，未附结构化数值读数；不补写分项或自创评分。"
        }));
      }

      /* Ref Drawer */
      if (isPlainObject(ev.refs)) {
        var refKeys = Object.keys(ev.refs);
        if (refKeys.length > 0) {
          var details = el("details", { className: "refs-details" }, [
            el("summary", { text: "来源归档与校验指纹（" + refKeys.length + "）" })
          ]);
          var ul = el("ul", { className: "refs-list" });
          for (var r = 0; r < refKeys.length; r++) {
            var rk = refKeys[r];
            var hash = String(ev.refs[rk] || "");
            ul.appendChild(el("li", { className: "refs-item" }, [
              el("span", { className: "ref-path", text: rk }),
              hash ? el("span", { className: "ref-hash", text: "SHA-256: " + hash.slice(0, 16) + "…", title: hash }) : null
            ]));
          }
          details.appendChild(ul);
          srcSec.appendChild(details);
        }
      }
    }
    els.evidenceRail.appendChild(srcSec);

    /* Quick Readings Snapshot in Rail (exact raw values only) */
    var quickReadings = [];
    if (isPlainObject(disp) && Array.isArray(disp.readings)) {
      for (var d = 0; d < disp.readings.length; d++) {
        var dr = disp.readings[d];
        if (isPlainObject(dr)) {
          quickReadings.push({ k: dr.label || "", v: formatNumber(dr.value) });
        }
      }
    } else if (ev && isPlainObject(ev.result)) {
      var res = ev.result;
      if (Array.isArray(res.target) && res.target.length >= 3) {
        quickReadings.push({ k: "目标位置", v: String(res.target[0]) });
        quickReadings.push({ k: "目标区间", v: "[" + res.target[1] + "," + res.target[2] + ")" });
        if (isPlainObject(res.windows)) {
          quickReadings.push({ k: "对照窗口数", v: String(Object.keys(res.windows).length) });
        }
      }
      if (res.registered_unique_cases !== undefined) {
        quickReadings.push({ k: "预登记独立题", v: formatNumber(res.registered_unique_cases) });
      }
      if (res.completed_trials !== undefined) {
        quickReadings.push({ k: "已完成题次", v: formatNumber(res.completed_trials) });
      }
      if (isPlainObject(res.coverage)) {
        if (res.coverage.total_trials !== undefined) {
          quickReadings.push({ k: "总覆盖题次", v: formatNumber(res.coverage.total_trials) });
        }
        if (res.coverage.negative_controls !== undefined) {
          quickReadings.push({ k: "负控题次", v: formatNumber(res.coverage.negative_controls) });
        }
        if (res.coverage.unknown_judgment !== undefined) {
          quickReadings.push({ k: "判定未知", v: formatNumber(res.coverage.unknown_judgment) });
        }
        if (res.coverage.missing_result !== undefined) {
          quickReadings.push({ k: "结果缺失", v: formatNumber(res.coverage.missing_result) });
        }
      }
    }

    if (quickReadings.length > 0) {
      var rdSec = el("section", { className: "rail-section" }, [
        el("h2", { className: "rail-title", text: "关键读数" })
      ]);
      var rList = el("ul", { className: "rail-readings" });
      for (var q = 0; q < quickReadings.length; q++) {
        rList.appendChild(el("li", { className: "rail-reading-item" }, [
          el("span", { className: "rail-reading-key", text: quickReadings[q].k }),
          el("span", { className: "rail-reading-val", text: quickReadings[q].v })
        ]));
      }
      rdSec.appendChild(rList);
      els.evidenceRail.appendChild(rdSec);
    }

    /* Upstream / Downstream Causal Links */
    var parents = Array.isArray(node.parents) ? node.parents.filter(function (pid) { return nodesById.has(pid); }) : [];
    var children = (childrenById.get(node.id) || []).filter(function (cid) { return nodesById.has(cid); });

    if (parents.length > 0 || children.length > 0) {
      var linkSec = el("section", { className: "rail-section" }, [
        el("h2", { className: "rail-title", text: "上下游因果" })
      ]);
      var ulLinks = el("ul", { className: "rail-links" });
      for (var p = 0; p < parents.length; p++) {
        var pn = nodesById.get(parents[p]);
        ulLinks.appendChild(el("li", null, [
          el("a", { className: "rail-link", href: "#" + encodeAnchorId(pn.id) }, [
            el("span", { className: "rail-link-sub", text: "上游前因" }),
            resolveNodeTitle(pn)
          ])
        ]));
      }
      for (var c = 0; c < children.length; c++) {
        var cn = nodesById.get(children[c]);
        ulLinks.appendChild(el("li", null, [
          el("a", { className: "rail-link", href: "#" + encodeAnchorId(cn.id) }, [
            el("span", { className: "rail-link-sub", text: cn.status === "not_run" ? "下游分支 · 未测" : "下游分支" }),
            resolveNodeTitle(cn)
          ])
        ]));
      }
      linkSec.appendChild(ulLinks);
      els.evidenceRail.appendChild(linkSec);
    }
  }

  function renderArticleHeaderAndRail(article) {
    clearEl(els.articleHeaderBar);
    els.articleHeaderBar.hidden = false;
    els.articleHeaderBar.appendChild(el("div", { className: "chapter-meta-row" }, [
      el("span", { className: "badge badge-topic", text: article.group }),
      el("span", { className: "badge badge-archived", text: "归档专题正文" })
    ]));
    els.articleHeaderBar.appendChild(el("h1", { className: "chapter-title", text: article.title }));
    els.articleHeaderBar.appendChild(renderChapterActions(article.slug, "article"));

    clearEl(els.evidenceRail);
    var headings = article.el.querySelectorAll("h2[id], h3[id]");
    var sec = el("section", { className: "rail-section" }, [
      el("h2", { className: "rail-title", text: "本篇索引" })
    ]);
    if (headings.length === 0) {
      sec.appendChild(el("p", { className: "rail-empty", text: "本篇已按原始归档结构完整保留，所有页内锚点与交互控件均可直接使用。" }));
    } else {
      var list = el("ul", { className: "rail-links" });
      for (var i = 0; i < headings.length; i++) {
        var h = headings[i];
        var hid = h.getAttribute("id");
        if (!hid) continue;
        list.appendChild(el("li", null, [
          el("a", { className: "rail-link", href: "#" + encodeAnchorId(hid), text: (h.textContent || "").trim() })
        ]));
      }
      sec.appendChild(list);
    }
    els.evidenceRail.appendChild(sec);
    els.evidenceRail.hidden = false;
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

  function scrollToTargetPosition(target) {
    var behavior = prefersReducedMotion() ? "auto" : "smooth";
    if (target.type === "article" && target.anchorId) {
      var art = articlesBySlug.get(target.id);
      var anchorEl = art ? findAnchorElement(art.el, target.anchorId) : null;
      if (anchorEl) {
        var cur = anchorEl.parentNode;
        while (cur && cur !== art.el) {
          if (cur.tagName && cur.tagName.toLowerCase() === "details") {
            cur.open = true;
          }
          cur = cur.parentNode;
        }
        anchorEl.scrollIntoView({ behavior: behavior, block: "start" });
        anchorEl.classList.add("anchor-flash");
        window.setTimeout(function () {
          anchorEl.classList.remove("anchor-flash");
        }, 900);
        return;
      }
    }
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  function activateTarget(target, shouldScroll) {
    if (!target) return;
    var sameChapter = Boolean(
      state.active &&
      state.active.type === target.type &&
      state.active.id === target.id
    );

    state.active = target;
    persistState();

    if (!sameChapter) {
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
        renderEvidenceRailForNode(node);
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
      renderSidebarList();
    }

    if (shouldScroll) {
      scrollToTargetPosition(target);
    }
  }

  function applyHash() {
    var hashId = safeDecodeHash(window.location.hash);
    var target = resolveTarget(hashId);
    if (target) {
      activateTarget(target, true);
      return true;
    }
    /* If hash points to an element inside the currently active view, scroll to it */
    if (hashId) {
      var localEl = document.getElementById(hashId);
      if (localEl) {
        localEl.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
        return true;
      }
    }
    return false;
  }

  function navigateToId(rawId) {
    var target = resolveTarget(rawId);
    if (!target) return;
    var encoded = encodeAnchorId(rawId);
    var currentHash = safeDecodeHash(window.location.hash);
    if (currentHash === rawId) {
      activateTarget(target, true);
    } else {
      window.location.hash = "#" + encoded;
    }
  }

  /* ---------- Sidebar Drawer & Collapse ---------- */

  function syncSidebarPresentation() {
    if (isNarrowViewport()) {
      var open = els.workspace.classList.contains("drawer-open");
      els.drawerBackdrop.hidden = !open;
      els.btnSidebarToggle.setAttribute("aria-expanded", open ? "true" : "false");
    } else {
      els.workspace.classList.remove("drawer-open");
      els.drawerBackdrop.hidden = true;
      els.workspace.classList.toggle("sidebar-collapsed", state.sidebarCollapsed);
      els.btnSidebarToggle.setAttribute("aria-expanded", state.sidebarCollapsed ? "false" : "true");
    }
  }

  function openMobileDrawer() {
    els.workspace.classList.add("drawer-open");
    els.drawerBackdrop.hidden = false;
    els.btnSidebarToggle.setAttribute("aria-expanded", "true");
  }

  function closeDrawerIfMobile(restoreFocus) {
    if (!isNarrowViewport()) return;
    if (!els.workspace.classList.contains("drawer-open")) return;
    els.workspace.classList.remove("drawer-open");
    els.drawerBackdrop.hidden = true;
    els.btnSidebarToggle.setAttribute("aria-expanded", "false");
    if (restoreFocus) {
      els.btnSidebarToggle.focus();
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
    state.lastModalTrigger = triggerEl || document.activeElement;
    els.glossarySearch.value = "";
    renderGlossaryItems("");
    els.glossaryModal.hidden = false;
    els.glossarySearch.focus();
  }

  function closeGlossaryModal() {
    if (els.glossaryModal.hidden) return;
    els.glossaryModal.hidden = true;
    if (state.lastModalTrigger && typeof state.lastModalTrigger.focus === "function") {
      state.lastModalTrigger.focus();
    }
    state.lastModalTrigger = null;
  }

  function trapModalTab(e) {
    if (els.glossaryModal.hidden || e.key !== "Tab") return;
    var focusables = els.glossaryModal.querySelectorAll('button, input, [tabindex]:not([tabindex="-1"])');
    if (!focusables.length) return;
    var first = focusables[0];
    var last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  /* ---------- Full-Book Print Builder ---------- */

  function buildPrintBook() {
    clearEl(els.printBook);
    if (!payload.nodes.length && !payload.glossary.length) return;

    els.printBook.appendChild(el("div", { className: "print-book-header" }, [
      el("h1", { className: "print-book-title", text: "Folio 演进笔记" }),
      el("p", { className: "print-book-sub", text: "共 " + payload.nodes.length + " 节演进记录" + (articles.length ? "，附 " + articles.length + " 篇归档专题" : "") })
    ]));

    for (var i = 0; i < payload.nodes.length; i++) {
      var node = payload.nodes[i];
      var status = node.status || (node.evidence ? "observed" : "not_run");
      var ev = node.evidence ? payload.evidence[node.evidence] : null;
      var sec = el("article", { className: "print-chapter" }, [
        el("h2", { className: "chapter-title", text: (i + 1) + ". " + resolveNodeTitle(node) }),
        el("p", {
          className: "print-book-sub",
          text: [topicLabel(node.topic), STATUS_LABELS[status] || status, node.date || ""].filter(Boolean).join(" · ")
        })
      ]);

      if (node.problem) {
        sec.appendChild(el("h3", { className: "sub-label", text: "具体问题与当时痛点" }));
        sec.appendChild(el("p", { className: "prose-para", text: node.problem }));
      }
      if (Array.isArray(node.options) && node.options.length) {
        sec.appendChild(el("h3", { className: "sub-label", text: "候选方案" }));
        var ol = el("ol");
        for (var o = 0; o < node.options.length; o++) {
          ol.appendChild(el("li", { text: node.options[o] }));
        }
        sec.appendChild(ol);
      }
      if (node.decision) {
        sec.appendChild(el("h3", { className: "sub-label", text: "选定方案" }));
        sec.appendChild(el("p", { className: "prose-para", text: node.decision }));
      }
      if (node.reason) {
        sec.appendChild(el("h3", { className: "sub-label", text: "选型依据" }));
        sec.appendChild(el("p", { className: "prose-para", text: node.reason }));
      }

      if (status === "not_run" || !node.evidence) {
        sec.appendChild(el("div", { className: "untested-notice" }, [
          el("p", { className: "untested-notice-title", text: "尚未实测" }),
          el("p", { text: "该分支当前未执行独立验证，不记录失败复测或收益结论。" })
        ]));
      } else {
        if (node.verification) {
          sec.appendChild(el("h3", { className: "sub-label", text: "怎么验证" }));
          sec.appendChild(el("p", { className: "prose-para", text: node.verification }));
        }
        sec.appendChild(renderEvidencePlates(node.evidence, false));
        if (node.failure) {
          sec.appendChild(el("div", { className: "failure-callout" }, [
            el("h3", { className: "sub-label", text: "哪里失败" }),
            el("p", { className: "prose-para", text: node.failure })
          ]));
        }
        if (node.retest) {
          sec.appendChild(el("h3", { className: "sub-label", text: "怎么复测" }));
          sec.appendChild(el("p", { className: "prose-para", text: node.retest }));
        }
        if (node.conclusion) {
          sec.appendChild(el("div", { className: "conclusion-callout" }, [
            el("h3", { className: "sub-label", text: "结论与局限" }),
            el("p", { className: "prose-para", text: node.conclusion })
          ]));
        }
      }

      if (ev) {
        var metaText = [
          INTENT_LABELS[ev.intent] || "仅作历史复盘",
          "类型：" + (KIND_LABELS[ev.kind] || ev.kind),
          ev.version ? "版本：" + ev.version : "",
          ev.execution_source ? "执行：" + (EXEC_LABELS[ev.execution_source] || ev.execution_source) : "",
          ev.grading_source ? "判定：" + (GRADING_LABELS[ev.grading_source] || ev.grading_source) : ""
        ].filter(Boolean).join(" ｜ ");
        sec.appendChild(el("div", { className: "print-meta-box", text: metaText }));
      }

      els.printBook.appendChild(sec);
    }

    if (payload.glossary.length > 0) {
      var gSec = el("section", { className: "print-chapter" }, [
        el("h2", { className: "chapter-title", text: "附录：术语速查" })
      ]);
      for (var g = 0; g < payload.glossary.length; g++) {
        gSec.appendChild(el("p", { className: "prose-para" }, [
          el("strong", { text: payload.glossary[g].term + "：" }),
          payload.glossary[g].definition
        ]));
      }
      els.printBook.appendChild(gSec);
    }
  }

  /* ---------- Event Wiring ---------- */

  function bindEvents() {
    els.btnSidebarToggle.addEventListener("click", function () {
      if (isNarrowViewport()) {
        if (els.workspace.classList.contains("drawer-open")) {
          closeDrawerIfMobile(false);
        } else {
          openMobileDrawer();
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
        openMobileDrawer();
      } else if (state.sidebarCollapsed) {
        state.sidebarCollapsed = false;
        persistState();
        syncSidebarPresentation();
      }
      els.searchInput.focus();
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

    /* Search input with IME composition guard */
    els.searchInput.addEventListener("compositionstart", function () {
      state.isComposing = true;
    });
    els.searchInput.addEventListener("compositionend", function () {
      state.isComposing = false;
      state.searchQuery = els.searchInput.value;
      renderSidebarList();
    });
    els.searchInput.addEventListener("input", function () {
      if (state.isComposing) return;
      state.searchQuery = els.searchInput.value;
      renderSidebarList();
    });
    els.searchClear.addEventListener("click", function () {
      clearSearch(true);
    });

    /* Unread filter */
    els.btnUnreadFilter.addEventListener("click", function () {
      state.unreadOnly = !state.unreadOnly;
      els.btnUnreadFilter.setAttribute("aria-pressed", state.unreadOnly ? "true" : "false");
      renderSidebarList();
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
      renderSidebarList();
      if (state.active) {
        var activeBtn = document.querySelector(".chapter-actions .action-btn[aria-pressed]");
        if (activeBtn) {
          activeBtn.setAttribute("aria-pressed", "false");
          activeBtn.textContent = "标记已读";
        }
      }
      announce("已清空全部已读标记");
    });

    /* Internal hash link delegation (works for TOC, causal links, SVG links, legacy anchors & double-clicks) */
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
              closeDrawerIfMobile(false);
              var currentHash = safeDecodeHash(window.location.hash);
              if (currentHash === rawId) {
                activateTarget(resolved, true);
              } else {
                window.location.hash = "#" + encodeAnchorId(rawId);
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
          activateTarget(fallbackTarget, true);
        }
      }
    });

    window.addEventListener("resize", function () {
      syncSidebarPresentation();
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
        trapModalTab(e);
        return;
      }

      if (e.key === "Escape") {
        if (isNarrowViewport() && els.workspace.classList.contains("drawer-open")) {
          e.preventDefault();
          closeDrawerIfMobile(true);
          return;
        }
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
          openMobileDrawer();
        } else if (state.sidebarCollapsed) {
          state.sidebarCollapsed = false;
          persistState();
          syncSidebarPresentation();
        }
        els.searchInput.focus();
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

    /* Route priority: URL hash -> persisted lastId -> first item */
    var matchedHash = applyHash();
    if (!matchedHash) {
      var initialTarget = persisted.lastId ? resolveTarget(persisted.lastId) : null;
      if (!initialTarget) {
        initialTarget = resolveTarget(readingOrder[0].id);
      }
      if (initialTarget) {
        state.initialId = initialTarget.id;
        activateTarget(initialTarget, false);
      }
    } else if (state.active) {
      state.initialId = state.active.id;
    }
  }

  init();
})();
