// Enhance the reviewed projection in place. IDs and routing belong to reader.js.
(function () {
  "use strict";
  const byId = id => document.getElementById(id);
  const legacy = JSON.parse(byId("study-payload").textContent).legacy;
  if (!legacy || legacy.version !== 1) return;

  function make(tag, text = "", className = "") {
    const el = document.createElement(tag);
    el.className = className;
    el.textContent = text;
    return el;
  }

  function button(label, action) {
    const el = make("button", label);
    el.type = "button";
    el.addEventListener("click", action);
    return el;
  }

  function choices(before, field, values, initial, update) {
    const group = make("div", "", "legacy-tools");
    group.setAttribute("role", "group");
    const labels = {mem: "记忆", budget: "预算", comp: "压缩", find: "查找", speed: "延迟", split: "数据集"};
    group.setAttribute("aria-label", labels[field]);
    const buttons = values.map(value => {
      const el = button(value, () => select(value));
      el.dataset[field] = value;
      group.append(el);
      return el;
    });
    function select(value) {
      buttons.forEach(el => el.setAttribute("aria-pressed", String(el.dataset[field] === value)));
      update(value);
    }
    before.before(group);
    select(initial);
    return select;
  }

  function filterList(counter, records, fields, searchLabel, searchText) {
    const tools = make("div", "", "legacy-tools");
    const search = make("input");
    search.type = "search";
    search.placeholder = searchLabel;
    search.setAttribute("aria-label", searchLabel);
    const selects = Object.entries(fields).map(([field, label]) => {
      const select = make("select");
      select.dataset.field = field;
      select.setAttribute("aria-label", label);
      select.add(new Option("全部" + label, ""));
      for (const value of new Set(records.map(row => row[field]))) {
        select.add(new Option(value, value));
      }
      select.addEventListener("change", apply);
      tools.append(select);
      return select;
    });
    const entries = records.map(row => ({
      row, el: byId(row.id), text: searchText(row).toLowerCase()
    }));
    function apply() {
      const query = search.value.trim().toLowerCase();
      let count = 0;
      for (const {row, el, text} of entries) {
        el.hidden = !text.includes(query) ||
          selects.some(s => s.value && row[s.dataset.field] !== s.value);
        if (!el.hidden) count++;
      }
      counter.textContent = count + " / " + entries.length;
    }
    function clear() {
      search.value = "";
      selects.forEach(s => { s.value = ""; });
      apply();
    }
    search.addEventListener("input", apply);
    tools.append(search, button("清除", clear));
    counter.setAttribute("role", "status");
    counter.before(tools);
    counter.closest("article").addEventListener("study-reveal", event => {
      if (entries.some(({el}) => el.hidden && el.contains(event.target))) clear();
    });
    apply();
    return tools;
  }

  function industry(data) {
    filterList(byId(data.counter), data.items, {domain: "行业", kind: "题型", result: "结果"},
      "编号或分类", row => data.textFields.flatMap(key => row[key]).join(" "));
    // Mentions are searchable but do not establish a link.
    for (const row of data.items) {
      const item = byId(row.id);
      for (const id of row.refs) {
        const link = make("a", id);
        link.href = "#" + id;
        item.append(" · ", link);
        const back = make("a", row.id);
        back.href = "#" + row.id;
        byId(id).append(" · ", back);
      }
      if (row.mentions.length) item.append(" · 提及 " + row.mentions.join("、"));
    }
  }

  function rag(data) {
    const article = byId(data.article);
    const modules = data.modules.map(byId);
    const tools = filterList(byId(data.counter), modules, {}, "搜索模块",
      el => el.id + " " + el.textContent);
    for (const open of [true, false]) {
      tools.append(button(open ? "展开匹配项" : "折叠匹配项", () => {
        for (const el of modules) if (!el.hidden) el.open = open;
      }));
    }
    const panels = Array.from(article.querySelectorAll("[data-panel]"));
    for (const parent of new Set(panels.map(el => el.parentElement))) {
      const pair = panels.filter(el => el.parentElement === parent);
      const select = choices(pair[0], "split", pair.map(el => el.dataset.panel), data.default,
        value => pair.forEach(el => { el.hidden = el.dataset.panel !== value; }));
      parent.addEventListener("study-reveal", event => {
        const panel = pair.find(el => el.hidden && el.contains(event.target));
        if (panel) select(panel.dataset.panel);
      });
    }

    const tables = article.querySelectorAll("table");
    const d = data.derived;
    function note(index, text) {
      tables[index].after(make("div", text, "legacy-note"));
    }
    note(0, "最高分 " + d.score + " · 权重 " + d.weight);
    note(1, "末行减前一行（按显示值，从第 1 个指标起） " + d.lastMinusPrevious.join(" / ") +
      " · 第 " + d.publishedDelta.column + " 个指标原报告差值 " + d.publishedDelta.value);
    note(tables.length - 1, "Cohen κ（按行复算） " + d.kappa.join(" / "));
    article.querySelectorAll("meter").forEach((meter, i) => {
      const source = data.meters[i];
      if (source.kind === "interval-snapshot") {
        const label = "区间快照 [" + source.bounds.join(", ") + "]";
        meter.setAttribute("aria-label", label);
        meter.setAttribute("aria-valuetext", label);
        // Keep the snapshot's original scale when offsetting its lower bound.
        meter.max = 100 - source.left;
        meter.style.width = meter.max + "%";
        meter.style.marginInlineStart = source.left + "%";
        meter.after(make("small", label, "legacy-note"));
      } else {
        const ratio = source.numerator + " / " + source.denominator;
        meter.title = ratio;
        meter.setAttribute("aria-label", ratio);
      }
    });
  }

  const number = value => typeof value === "number" && !Number.isInteger(value)
    ? value.toFixed(4) : String(value);

  function table(id, rows) {
    byId(id).replaceChildren(...rows.map(values => {
      const tr = make("tr");
      values.forEach((value, i) => {
        const cell = make(i ? "td" : "th", number(value));
        if (i) cell.className = "num-cell";
        else cell.scope = "row";
        tr.append(cell);
      });
      return tr;
    }));
  }

  function bars(host, data) {
    host.replaceChildren(...Object.entries(data.values).map(([key, value]) => {
      const row = make("div", "", "legacy-bar");
      const meter = make("meter");
      meter.max = data.max;
      meter.value = value;
      meter.setAttribute("aria-label", key);
      const unit = data.unit === "ms" ? " ms" : " / " + data.max;
      row.append(make("span", key), meter, make("span", number(value) + unit));
      return row;
    }));
  }

  function studio(field, group) {
    const controls = legacy.controls.filter(c => c.field === "data-" + field);
    const take = byId(group.targets.find(id => id.endsWith("-take")));
    const chart = field === "comp" ? null : byId(group.targets.find(id => id.endsWith("-bars")));
    take.setAttribute("role", "status");
    if (field === "mem") table("memory-table", group.rows);
    choices(chart || take.previousElementSibling, field, controls.map(c => c.value), group.default, key => {
      const state = group.states[key];
      if (field === "comp") {
        byId("tokens").textContent = state.approx_tokens;
        byId("seen").textContent = state.visible + " / " + state.required;
        byId("full").textContent = state.complete + " / " + state.answerable;
      } else {
        bars(chart, state.bars || state);
      }
      if (field === "budget") {
        table("rank-table", state.rows);
        byId("rank-cap").textContent = "预算 " + key + " tokens";
        take.textContent = "预算 " + key + " · 平均 tokens（prefix / current） " +
          state.meanTokens.map(number).join(" / ");
      } else {
        take.textContent = "当前选择 · " + key;
      }
    });
  }

  if (legacy.industry) industry(legacy.industry);
  if (legacy.rag) rag(legacy.rag);
  for (const [field, group] of Object.entries(legacy.studio || {})) studio(field, group);

  // reader.js has already routed a direct link before these controls changed layout.
  const hit = document.querySelector("[data-study-article]:not([hidden]) .anchor-flash");
  if (hit) {
    hit.dispatchEvent(new CustomEvent("study-reveal", {bubbles: true}));
    hit.scrollIntoView({block: "start"});
  }
})();
