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


def test_build_refuses_clobber_and_verifies_both_source_and_delivery(tmp_path: Path) -> None:
    """单向隔离写入，重建对照捕获旧件或新件漂移，拒绝链接替身。"""
    root = tmp_path.resolve() / "backup"
    out = tmp_path.resolve() / "private"
    records = {}
    for key, relative in archive.PAGES.items():
        path = root / "study" / relative
        path.parent.mkdir(parents=True)
        tag = "article" if key == "guide" else "section"
        raw = f'<{tag} id="m01"><h1>样例</h1><p>内容</p></{tag}>'.encode()
        path.write_bytes(raw)
        records[relative] = [len(raw), hashlib.sha256(raw).hexdigest()]
    (root / "sha256.json").write_text(json.dumps(records))
    archive.rebuild(root, out)
    archive.rebuild(root, out, check=True)
    assert (out.stat().st_mode & 0o777) == 0o700
    assert {f.name for f in out.iterdir()} == {"articles.html", "ledger.json"}
    assert all((f.stat().st_mode & 0o777) == 0o600 for f in out.iterdir())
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
