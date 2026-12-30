"""只用合成旧页检验本机学习投影。"""

import hashlib
import json
from pathlib import Path

import pytest
from scripts import study_archive as archive


def test_guide_is_split_in_source_order_with_reader_anchors() -> None:
    """目录顺序、原始标题、细分锚点、复习题和跨页引用共存。"""
    guide = """<main><article id="m21"><h1>甲 &amp; 乙</h1>
    <h2 id="m21-a">子节</h2><details><summary>问</summary><p>答</p></details>
    <a href="#m17">前往</a></article>
    <article id="m17" hidden><h1>前文</h1><a href="../benchmarks/agent-v2/index.html#more">见</a></article></main>"""
    agent = '<header><h1>对照</h1></header><main><section id="more"><h2>条目</h2></section></main>'
    html, ledger = archive.project({"guide": guide, "agent": agent})
    assert html.index('data-study-article="m21"') < html.index('data-study-article="m17"')
    assert 'id="m21" data-title="甲 &amp; 乙" data-group="主手册" hidden>' in html
    assert "<details><summary>问</summary><p>答</p></details>" in html
    assert 'href="#m17"' in html and 'href="#more"' in html
    assert ledger["anchors"]["guide#m21-a"] == {"article": "m21", "target": "m21-a"}
    assert ledger["articles"]["m21"]["source"] == "guide#m21"


def test_projection_is_inert_and_traces_graphics_and_exclusions() -> None:
    """保留图、分项结构和后端段落，屏蔽活跃内容、截图及敏感段落。"""
    guide = """<article id="m01"><h1>主题</h1>
    <p onclick="evil()">后台核验 &lt;script&gt;</p><p>React 组件布局</p>
    <figure><svg viewBox="0 0 20 20" onload="evil()"><rect x="2" fill="url(https://evil)"/>
    <path d="M1,2 L3,4" stroke="#123"/><text x="1" y="2">阶段</text>
    <foreignObject><p>evil</p></foreignObject></svg></figure>
    <p>路径 /Users/evil/home</p><figure><button><img src="evil"></button></figure>
    <iframe>evil</iframe><script>evil</script><a href="https://evil">来源</a>
    <table><tr><td colspan="2">汇总</td></tr></table></article>"""
    html, ledger = archive.project({"guide": guide})
    assert "evil" not in html and "React" not in html and "iframe" not in html
    assert "后台核验 &lt;script&gt;" in html and "来源" in html
    assert '<svg viewBox="0 0 20 20">' in html and 'stroke="#123"' in html
    assert '<text x="1" y="2">阶段</text>' in html and 'colspan="2"' in html
    assert {r["reason"] for r in ledger["excluded"]} >= {"screenshot", "frontend", "private"}
    assert "evil" not in str(ledger)


def test_private_rows_never_enter_html_or_ledger_and_filters_keep_separate_counts() -> None:
    """逐项仅投影约定枚举；历史档案不计作筛选样本。"""
    industry = """<main><h1>合成</h1>
    <details id="A01" class="fail" data-domain="energy" data-kind="pair"><summary>secret1</summary>
    <p>secret2</p><blockquote>secret3</blockquote></details>
    <details id="B02"><p>secret4</p></details></main>"""
    qa = """<h1>QA</h1><pre>secret5</pre><details><summary>secret6</summary><p>secret7</p>
    <table><tr><th>指标</th><th>值</th></tr><tr><td>召回率</td><td>3/7</td></tr></table></details>"""
    html, ledger = archive.project({"industry": industry, "qa": qa})
    assert "secret" not in html + str(ledger)
    assert "<td>召回率</td><td>3/7</td>" in html
    assert (
        'id="A01" data-domain="energy" data-kind="pair" data-result="fail" data-ordinal="1"' in html
    )
    assert 'id="B02" data-archive-ordinal="1"' in html
    assert ledger["industry"] == {"items": 1, "archives": 1}


def test_controls_are_mapped_without_running_old_scripts() -> None:
    """两种分组、模块搜索与空表标出后续控件的绑定位置。"""
    rag = """<main><section id="chart"><h1>试算</h1><button data-split="D">切换</button>
    <div data-panel="D" hidden><table><tr><td>3/8</td></tr></table></div>
    <details class="module" id="mod_a"><summary>检索</summary></details></section></main>"""
    studio = """<section id="first"><h1>实验</h1><button data-mem="n">选择</button>
    <table><tbody id="empty"></tbody></table></section>"""
    html, ledger = archive.project({"rag": rag, "studio": studio})
    assert 'data-panel="D"' in html and "3/8" in html and "data-module" in html
    assert "button" not in html and " hidden>" in html
    assert {s["field"] for s in ledger["controls"]} == {"data-split", "data-mem"}
    assert ledger["missing"] == [
        {"article": "legacy-studio-first", "target": "empty", "reason": "dynamic-table"}
    ]


def test_same_anchors_do_not_merge_unrelated_pages_or_repeat_same_payload() -> None:
    """同名锚点按来源消歧，重复段原位保留上下文并登记。"""
    common = "<p>相同的术语在不同章节中有不同的条件，不能只保留第一次出现。</p>"
    html, ledger = archive.project(
        {
            "rag": '<section id="top"><h1>乙</h1><a href="#top">本节</a>' + common + "</section>",
            "agent": '<section id="top"><h1>甲</h1>' + common + "</section>",
        }
    )
    assert html.count('id="top"') == 1 and 'href="#legacy-rag-top"' in html
    assert len(ledger["duplicates"]) == 1 and html.count(common) == 2


def test_non_chapter_terms_and_shell_have_explicit_destinations() -> None:
    """图标和控件隔离，专题书签及独立术语可达。"""
    studio = """<nav><button id="menu">目录</button><svg></svg></nav>
       <main><section id="start"><h1>起点</h1><p>保留</p></section></main>
       <dialog><h2>词条</h2><dl><dt>甲</dt><dd>乙</dd></dl></dialog>"""
    html, ledger = archive.project({"studio": studio})
    assert 'id="start"' in html and "<dt>甲</dt><dd>乙</dd>" in html
    assert ledger["shell"]["studio"]["anchors"] == ["menu"]
    assert ledger["shell"]["studio"]["svg"] == 1


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """将两种允许的私有目录都限制在临时目录中。"""
    home = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(home))
    old = home / "old"
    old.mkdir(mode=0o700)
    monkeypatch.setattr(archive, "WORKSPACE", old)
    folder = home / ".local/share/folio/study-build/20261229"
    folder.mkdir(mode=0o700, parents=True)
    return folder


def test_build_refuses_clobber_and_verifies_both_source_and_delivery(work: Path) -> None:
    """单向隔离写入，重建对照捕获旧件或新件漂移，拒绝链接替身。"""
    root = Path.home() / "backup"
    out = work / "private"
    records = {}
    for key, relative in archive.PAGES.items():
        path = root / "study" / relative
        path.parent.mkdir(parents=True)
        tag = "article" if key == "guide" else "section"
        raw = f'<{tag} id="m01"><h1>样例</h1><p>内容</p><p>亮色气泡</p></{tag}>'.encode()
        path.write_bytes(raw)
        records[relative] = [len(raw), hashlib.sha256(raw).hexdigest()]
    (root / "sha256.json").write_text(json.dumps(records))
    archive.rebuild(root, out)
    archive.rebuild(root, out, check=True)
    assert (out.stat().st_mode & 0o777) == 0o700
    assert {f.name for f in out.iterdir()} == {"articles.html", "ledger.json", "edits.json"}
    assert all((f.stat().st_mode & 0o777) == 0o600 for f in out.iterdir())
    _check_edits(root, out)
    with pytest.raises(FileExistsError):
        archive.rebuild(root, out)
    (out / "articles.html").write_text("tamper")
    with pytest.raises(ValueError, match="mismatch"):
        archive.rebuild(root, out, check=True)
    guide = root / "study" / archive.PAGES["guide"]
    guide.write_text("tamper")
    with pytest.raises(ValueError, match="digest"):
        archive.rebuild(root, out.with_name("changed"))
    link = root.with_name("link")
    link.symlink_to(root)
    with pytest.raises(ValueError, match="path"):
        archive.rebuild(link, out.with_name("linked"))


def test_private_workspace_rejects_untrusted_paths(work: Path) -> None:
    """输入读取前拒绝未准备的目录、跨目录修订、链接及宽松权限。"""
    root = Path.home() / "backup"
    out = work / "preview"
    work.rmdir()
    with pytest.raises(ValueError, match="path"):
        archive.rebuild(root, out)
    assert not work.exists()
    work.symlink_to(archive.WORKSPACE)
    with pytest.raises(ValueError, match="path"):
        archive.rebuild(root, out, check=True)
    work.unlink()
    work.mkdir(mode=0o700)
    edits = archive.WORKSPACE / "changes.json"
    edits.write_text("[]")
    edits.chmod(0o600)
    alias = work / "alias"
    alias.symlink_to(edits)
    linked = work / "linked"
    linked.hardlink_to(edits)
    for item in (edits, alias, linked):
        with pytest.raises(ValueError, match="edit"):
            archive.rebuild(root, out, edits=item)
    for bad in (Path.home() / "preview", out / "nested", work / "..", alias, work / "backup"):
        with pytest.raises(ValueError, match="path"):
            archive.rebuild(work / "backup", bad)
    work.chmod(0o755)
    with pytest.raises(ValueError, match="path"):
        archive.rebuild(root, out)
    assert not out.exists()


def test_chapter_coverage_bar_values_and_review_flags_survive() -> None:
    """安全复建静态条形图，混合教学段待审，不压扁后台文字。"""
    html, ledger = archive.project(
        {
            "rag": """<section id="one"><h1>图</h1>
    <p>界面仅展示后台记录，事务负责幂等。</p><i style="width:12.5%"></i>
    <i style="width:20%;background:url(https://unsafe)"></i>
    <section id="two"><h2>下一节</h2><p>更多</p></section></section>"""
        }
    )
    assert "事务负责幂等" in html and "unsafe" not in html
    assert '<meter min="0" max="100" value="12.5">' in html
    row = ledger["articles"]["legacy-rag"]
    assert row["retained"]["p"] == 2 and len(row["review"]) == 1
    assert len(row["sections"]) == 2 and row["sections"][1]["target"] == "two"


def test_paths_and_excerpt_demos_do_not_leave_the_source() -> None:
    """替换资源路径，保留相邻机制，隔离工作台选文。"""
    html, ledger = archive.project(
        {
            "studio": """<section id="a"><h1>主题</h1>
    <p>证据见 <code>runs/local/example.json</code>，同时校验版本。</p>
    <blockquote>privateText</blockquote><p lang="en">privateText</p></section>"""
        }
    )
    assert "example.json" not in html and "校验版本" in html
    assert "privateText" not in html and any(x["reason"] == "path" for x in ledger["excluded"])


def test_buttons_inside_omitted_demonstrations_keep_only_their_contract() -> None:
    """摘录不进入正文，控件数和匿名位置仍可查证。"""
    html, ledger = archive.project(
        {
            "studio": """<section id="x"><h1>标题</h1>
    <p lang="en"><button id="a">do-not-print</button></p></section>"""
        }
    )
    assert len(ledger["controls"]) == 1 and "do-not-print" not in html + str(ledger)
    assert "a" in ledger["shell"]["studio"]["anchors"]


def test_fixed_baseline_cannot_pass_with_a_token_chapter_only() -> None:
    """目录齐全之前不放行这次快照的正式构建。"""
    html, ledger = archive.project({"guide": '<article id="m01"><h1>空章</h1></article>'})
    with pytest.raises(ValueError, match="baseline"):
        archive.verify_baseline(html, ledger)


def test_table_boundaries_preserve_metrics_without_synthesizing_addresses() -> None:
    """跨单元格的指标与小数应分隔，行内标签拆开的隐私仍被隔离。"""
    html, _ = archive.project(
        {
            "qa": "<h1>表</h1><table><tr><td>score@6</td><td>0.85</td>"
            "<td>local@<b>invalid.test</b></td></tr></table>"
        }
    )
    plain = archive.Parser("")
    plain.feed(html)
    assert "score@6 0.85" in plain.stack[0].plain()
    assert "invalid.test" not in html


def test_frontend_filter_keeps_independent_contracts_and_diagram() -> None:
    """隔离教学句子，保留引用、同一段中的后台事实和完整图。"""
    html, ledger = archive.project(
        {
            "guide": '<article id="m01"><h1>研究</h1>'
            "<p>前端实现采用 React。后台按版本核验引用。点击按钮。写入前校验签名。</p>"
            '<li>点击右上角。<b id="keeper">持久化后再返回。</b></li>'
            "<p>鼠标事件进入后端证据索引。</p><svg><text>点击</text></svg></article>"
        }
    )
    assert "React" not in html and "点击按钮" not in html and "点击右上角" not in html
    assert "核验引用" in html and "校验签名" in html and 'id="keeper"' in html
    assert "持久化" in html and "证据索引" in html and "<text>点击</text></svg>" in html
    assert sum(row["reason"] == "frontend" for row in ledger["excluded"]) == 3


def test_openui_teaching_preserves_adjacent_evidence_and_anchor() -> None:
    """仅移除含独立词的外链讲解句，保留邻句、定位和名称中的子串。"""
    page = (
        '<article id="m01"><h1>核验</h1><p>后端记录 12 次单位混用。'
        '参考 <a href="https://example.invalid/demo">OpenUI</a> 的图形讲解。'
        '<b id="risk">OpenUIParser 检出 3 项风险。</b></p></article>'
    )
    html, ledger = archive.project({"guide": page})
    assert "图形讲解" not in html and "</a>" not in html
    assert "后端记录 12 次单位混用。" in html
    assert '<b id="risk">OpenUIParser 检出 3 项风险。</b>' in html
    assert [row["reason"] for row in ledger["excluded"]] == ["frontend"]


def test_editorial_queue_is_anonymous_and_updates_title_in_both_places() -> None:
    """仅公开枚举及不可逆锚点，题目、标题和样本分流。"""
    pages = {
        "guide": '<article id="m01"><h1>synthetic-title RAG？</h1>'
        "<h2><span>1</span> OCR</h2><details><summary>synthetic-test？</summary>"
        "<p>synthetic-body</p></details></article>"
    }
    html, ledger = archive.project(pages)
    queue = ledger["edits"]
    assert [r["role"] for r in queue] == ["title", "heading", "summary"]
    assert queue[0]["question"] and queue[-1]["question"]
    assert "synthetic" not in json.dumps(queue) and "RAG" in queue[0]["topics"]
    edits = [{key: queue[0][key] for key in ("article", "seq", "anchor")} | {"text": "A & B"}]
    new, after = archive.project(pages, edits=edits)
    assert 'data-title="A &amp; B"' in new and "<h1>A &amp; B</h1>" in new
    assert "synthetic-title" not in new and "synthetic-test" in new
    assert after["edits"] == queue and html != new


def test_chinese_questions_without_spacing_are_heading_only() -> None:
    """行内样式不切断疑问词，正文过渡语及折叠题保持原分类。"""
    page = (
        '<article id="m01"><h1>索引是什<b>么</b></h1>'
        "<h2>结果如何核验</h2><h3>文档存在哪里</h3><h4>缓存有没有过期</h4>"
        "<h2>无论如何都需核验</h2><h3>任何时候都保留原件</h3>"
        "<p>接下来看看如何操作。</p><details><summary>文档存在哪里</summary>"
        "<li>缓存有没有过期</li></details><h4>前端实现如何测试</h4></article>"
    )
    _, ledger = archive.project({"guide": page})
    rows = ledger["edits"]
    assert [r["tag"] for r in rows] == ["h1", "h2", "h3", "h4", "h2", "h3", "summary", "h4"]
    assert [r["question"] for r in rows] == [True] * 4 + [False] * 3 + [True]
    assert rows[-1]["reasons"] == ["heading", "question", "filter", "mixed"]


def test_heading_edits_reject_questions_but_body_and_quiz_allow_them() -> None:
    """原稿疑问标题只入队，替换时区分标题、正文与折叠题。"""
    pages = {
        "guide": '<article id="m01"><h1>为什么分块</h1><h2>甲</h2><h3>乙</h3><h4>丙</h4>'
        "<p>原文？</p><details><summary>自测？</summary></details></article>"
    }
    _, ledger = archive.project(pages)
    rows = ledger["edits"]
    assert rows[0]["question"] and len(rows) == 6
    for row in rows:
        edit = {k: row[k] for k in ("article", "anchor", "seq")} | {"text": "需要分块吗"}
        if row["tag"].startswith("h"):
            with pytest.raises(ValueError, match="edit"):
                archive.project(pages, edits=[edit])
        else:
            html, _ = archive.project(pages, edits=[edit])
            assert "需要分块吗" in html


def test_reject_stale_misbound_or_non_text_edits() -> None:
    """旧版本、重复绑定、标记注入、路径、错篇和不可编辑的结构统一拒绝。"""
    pages = {"guide": '<article id="m01"><h1>甲</h1><p>记录</p><h2><code>OCR</code></h2></article>'}
    _, ledger = archive.project(pages)
    title, code = ledger["edits"]

    def change(row: dict) -> dict:
        return {k: row[k] for k in ("article", "anchor", "seq")} | {"text": "乙"}

    edit = change(title)
    for patch in [
        {"article": "A002"},
        {"seq": True},
        {"anchor": "0" * 64},
        {"text": "<img>"},
        {"text": "a@b.invalid"},
        {"text": "runs/x.md"},
        {"text": "点击按钮"},
        {"text": "  "},
        {"text": None},
        {"extra": 1},
    ]:
        with pytest.raises(ValueError, match="edit"):
            archive.project(pages, edits=[edit | patch])
    with pytest.raises(ValueError, match="edit"):
        archive.project(pages, edits=[edit, edit])
    with pytest.raises(ValueError, match="edit"):
        archive.project(pages, edits=[change(code)])
    with pytest.raises(ValueError, match="edit"):
        archive.project({"guide": pages["guide"] + " "}, edits=[edit])


def _check_edits(root: Path, out: Path) -> None:
    queue = json.loads((out / "edits.json").read_text())
    assert len(queue) == 14 and "样例" not in str(queue)
    edited = out.with_name("edited")
    changes = out.with_name("changes.json")
    edit = {k: queue[0][k] for k in ("article", "seq", "anchor")} | {"text": "RAG"}
    omit = {k: queue[1][k] for k in ("article", "seq", "anchor")} | {"omit": "frontend"}
    changes.write_text(json.dumps([edit, omit]))
    changes.chmod(0o600)
    archive.rebuild(root, edited, edits=changes)
    archive.rebuild(root, edited, check=True, edits=changes)
    assert 'data-title="RAG"' in (edited / "articles.html").read_text()
    assert (edited / "articles.html").read_text().count("亮色气泡") == 6
    assert omit in json.loads((edited / "ledger.json").read_text())["applied"]
    with pytest.raises(ValueError, match="mismatch"):
        archive.rebuild(root, edited, check=True)
    changes.chmod(0o644)
    with pytest.raises(ValueError, match="edit"):
        archive.rebuild(root, edited, check=True, edits=changes)


def test_mixed_cell_keeps_backend_code_and_does_not_create_empty_items() -> None:
    """混排索引按条目隔离，避免留下空链接与空列表项。"""
    html, _ = archive.project(
        {
            "agent": "<h1>索引</h1>"
            "<table><tr><td><code>frontend/ui.tsx</code> <code>storage</code></td></tr></table>"
            "<ul><li><a>点击按钮。</a></li><li>保留</li></ul>"
        }
    )
    assert "storage" in html and "frontend" not in html
    assert html.count("<li>") == 1 and "<a>" not in html


def test_omitted_screenshots_leave_no_editable_captions() -> None:
    """已隔离的示意图不提供无法落地的编辑入口。"""
    _, ledger = archive.project(
        {"agent": "<h1>主题</h1><figure><img><figcaption>点击？</figcaption></figure>"}
    )
    assert len(ledger["edits"]) == 1


def test_review_clues_do_not_automatically_remove_backend_facts() -> None:
    """新词只参与复核，不参与整段或逐句删除。"""
    terms = ("首屏", "气泡", "动画", "渲染", "亮色", "字号", "工作台", "动效", "画布", "图标")
    terms += (
        "标签页",
        "视觉提示",
        "OpenUI",
        "拖拽",
        "悬停",
        "接管状态",
        "滚动",
        "打开页面",
        "点开",
        "视觉外观",
    )
    terms += (
        "网页遮罩",
        "阅读区边界",
        "按需加载",
        "亮暗模式",
        "选择区",
        "外观",
        "缩略图",
        "配色",
        "切换主题",
    )
    rows = [f"{term}对应的后台证据仍需核验。" for term in terms]
    html, ledger = archive.project(
        {"agent": "<h1>甲</h1>" + "".join(f"<p>{row}</p>" for row in rows)}
    )
    assert all(row in html for row in rows)
    assert len(ledger["articles"]["legacy-agent"]["review"]) == len(rows)
    assert not ledger["excluded"]


def test_reviewed_omission_binds_only_one_plain_paragraph() -> None:
    """整段排除不扩张文字替换权限，保留同文链接、锚点和审计信息。"""
    paragraph = '<p class="note">亮色气泡<a href="#keep"><strong>配色</strong></a></p>'
    pages = {"agent": '<h1 id="keep">标题</h1>' + paragraph * 2}
    original, before = archive.project(pages)
    row = before["edits"][1]
    assert row["omittable"] and not row["editable"]
    binding = {key: row[key] for key in ("article", "seq", "anchor")}
    edit = {**binding, "omit": "frontend"}
    html, after = archive.project(pages, edits=[edit])
    assert original.count("亮色气泡") == 2 and html.count("亮色气泡") == 1
    assert '<a href="#keep"><strong>配色</strong></a>' in html
    assert after["edits"] == before["edits"] and after["anchors"] == before["anchors"]
    assert after["excluded"] == [
        {"article": "legacy-agent", "page": "agent", "seq": row["seq"], "reason": "frontend"}
    ]
    for bad in (
        [edit, edit],
        [edit | {"anchor": "0" * 64}],
        [edit | {"omit": "other"}],
        [edit | {"text": "甲"}],
        [binding | {"text": "甲"}],
    ):
        with pytest.raises(ValueError, match="edit"):
            archive.project(pages, edits=bad)


@pytest.mark.parametrize(
    "fragment",
    [
        "<p>为何保留？</p>",
        "<h2>首屏</h2>",
        '<p id="pin">首屏</p>',
        '<p>首屏<a id="pin">链接</a></p>',
        "<p>首屏<img></p>",
        "<p>首屏<button>控件</button></p>",
        "<p>首屏<code>样本</code></p>",
        "<p>首屏<svg></svg></p>",
        '<p>首屏<span onclick="x">交互</span></p>',
        '<p>首屏<i style="width:30%"></i></p>',
        "<details><p>首屏</p></details>",
        "<details><summary>问题</summary><p>首屏</p></details>",
        "<details open><summary>题</summary><p>事实</p><p>首屏</p></details>",
        "<details><summary> </summary><p>事实</p><p>首屏</p></details>",
        '<details><summary>题</summary><p id="k">事实</p><p>首屏</p></details>',
        "<details><summary>题</summary><p>事实<button>交互</button></p><p>首屏</p></details>",
        "<details><summary>题</summary><p>正文</p><details><summary>题</summary><p>正文</p><p>首屏</p></details></details>",
        '<p>配色<a href="javascript:bad">引用</a></p>',
        '<p>配色<a href="http://example.invalid/">引用</a></p>',
        '<p>配色<a href="https://example.invalid/" target="_blank">引用</a></p>',
        "<table><tr><td><p>首屏</p></td></tr></table>",
    ],
)
def test_omit_rejects_unreviewed_or_structured_elements(fragment: str) -> None:
    """非混合段落、有锚点、结构化、交互或嵌套样本均不能手工排除。"""
    pages = {"agent": "<h1>标题</h1>" + fragment}
    _, ledger = archive.project(pages)
    row = ledger["edits"][-1]
    assert not row["omittable"]
    binding = {key: row[key] for key in ("article", "seq", "anchor")}
    with pytest.raises(ValueError, match="edit"):
        archive.project(pages, edits=[{**binding, "omit": "frontend"}])


def test_omit_only_reviewed_fold_tail_with_external_reference() -> None:
    """折叠题仅允许省略末段，外部链接保持惰性，样本、正文和替换权限不变。"""
    source = (
        "<h1>标题</h1><details>\n<summary>如何读取？</summary>"
        "<p>按需加载是服务契约。</p>"
        '<p>配色参考<a href="https://example.invalid/path#sample">对照产品</a></p>\n</details>'
    )
    pages = {"agent": source}
    html, ledger = archive.project(pages)
    first, last = ledger["edits"][-2:]
    assert not first["omittable"] and last["omittable"] and not last["editable"]
    assert "对照产品" in html and "example.invalid" not in html + str(ledger)
    binding = {k: last[k] for k in ("article", "seq", "anchor")}
    edited, after = archive.project(pages, edits=[binding | {"omit": "frontend"}])
    assert "按需加载是服务契约" in edited and "如何读取？" in edited
    assert "对照产品" not in edited and after["excluded"][0]["seq"] == last["seq"]
    with pytest.raises(ValueError, match="edit"):
        archive.project(pages, edits=[binding | {"text": "替换"}])
    _, qa = archive.project({"qa": source})
    assert not any(r["omittable"] for r in qa["edits"])


def test_omit_fold_tail_must_leave_visible_body_after_filters() -> None:
    """其他段若已被自动过滤删空，不能继续排除最后一段。"""
    pages = {
        "agent": "<h1>题</h1><details><summary>问</summary><p>点击面板。</p><p>配色。</p></details>"
    }
    _, ledger = archive.project(pages)
    binding = {k: ledger["edits"][-1][k] for k in ("article", "seq", "anchor")}
    with pytest.raises(ValueError, match="edit"):
        archive.project(pages, edits=[binding | {"omit": "frontend"}])
