"""只读重建旧学习资料的待审本地投影。"""

import argparse
import hashlib
import json
import os
import posixpath
import re
import stat
import sys
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

if __package__:
    from scripts import study_edits
    from scripts import study_policy as policy
else:
    import study_edits
    import study_policy as policy

WORKSPACE = Path("/private/tmp/folio-20261229")
PAGES = {
    "guide": "guide/index.html",
    "decision": "quillagent-decisions/index.html",
    "studio": "reading-studio/index.html",
    "qa": "archives/QA-ed1973b.html",
    "agent": "benchmarks/agent-v2/index.html",
    "industry": "benchmarks/industry-v1/index.html",
    "rag": "benchmarks/rag-v3/index.html",
}
GROUPS = {"guide": "主手册", "decision": "决策专题", "studio": "论文工作台"}
TAGS = {
    "h1",
    "h2",
    "h3",
    "h4",
    "p",
    "article",
    "section",
    "header",
    "div",
    "span",
    "strong",
    "b",
    "small",
    "li",
    "ol",
    "ul",
    "dl",
    "dt",
    "dd",
    "details",
    "summary",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
    "caption",
    "a",
    "figure",
    "figcaption",
    "aside",
    "i",
    "em",
    "u",
    "br",
    "pre",
    "code",
    "blockquote",
}
VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
Record = dict[str, Any]


@dataclass
class Node:
    """保留元素的来源顺序，用于定位原始段落。"""

    tag: str
    attrs: dict[str, str]
    seq: int
    children: list["Node"] = field(default_factory=list)
    text: str = ""
    omitted: bool = False

    def walk(self):
        """包括自身在内按文档顺序访问。"""
        yield self
        for child in self.children:
            yield from child.walk()

    def plain(self) -> str:
        """提取纯文字。"""
        return "".join(n.text for n in self.walk()).strip()


class Parser(HTMLParser):
    """不执行旧代码，不请求资源。"""

    def __init__(self, page: str):
        super().__init__()
        self.page = page
        self.redacted: list[int] = []
        self.stack = [Node("root", {}, 0)]
        self.seq = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """记录开始标签位置。"""
        self.seq += 1
        node = Node(tag, {k: v or "" for k, v in attrs}, self.seq)
        if self.page == "studio" and (tag == "blockquote" or ("lang" in node.attrs and tag == "p")):
            self.redacted.append(self.seq)
        if self.page == "industry" and tag == "details" and "id" in node.attrs:
            self.redacted.append(self.seq)
        if self.page == "qa" and (
            tag == "pre" or (tag in {"p", "summary"} and self.stack[-1].tag == "details")
        ):
            self.redacted.append(self.seq)
        if (
            not self.redacted
            or self.redacted[-1] == self.seq
            or (self.page == "studio" and tag == "button")
        ):
            self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_data(self, data: str) -> None:
        """忽略脚本和样式数据。"""
        if not self.redacted and self.stack[-1].tag not in {"script", "style", "title"}:
            self.stack[-1].children.append(Node("", {}, self.seq, text=data))

    def handle_endtag(self, tag: str) -> None:
        """兼容旧页结束 main 时未闭合的容器。"""
        if self.redacted and self.stack[-1].seq == self.redacted[-1]:
            self.redacted.pop()
        if tag == "main" and self.stack[-1].tag == "div":
            self.stack.pop()
        if tag not in VOID and self.stack.pop().tag != tag:
            raise ValueError("nesting")


def _parse(page: str, src: str) -> Node:
    parser = Parser(page)
    parser.feed(src)
    parser.close()
    (root,) = parser.stack
    return root


def _chapters(page: str, root: Node) -> list[Node]:
    split = {"guide": "article", "studio": "section", "decision": "section"}.get(page)
    if not split:
        return [root]
    chapters = [n for n in root.walk() if n.tag == split]
    for dialog in (n for n in root.walk() if n.tag == "dialog"):
        items = [n for n in dialog.walk() if n.tag in {"h2", "dl"}]
        if any(n.tag == "dl" for n in items):
            chapters.append(Node("terms", {"id": f"terms-{page}"}, dialog.seq, items))
    return chapters


def _rag(node: Node) -> str:
    if node.tag == "details" and node.attrs.get("class") == "module":
        return " data-module"
    if node.attrs.get("data-panel") in {"H", "D"}:
        return f' data-panel="{node.attrs["data-panel"]}"'
    return ""


def _review(node: Node) -> bool:
    return node.tag in study_edits.BODY | study_edits.HEADINGS | {"summary"} and bool(
        policy.REVIEW.search(node.plain())
    )


def _counts(html: str) -> Record:
    return {
        tag: len(re.findall(f"<{tag}(?=[ >])", html))
        for tag in ("h1", "h2", "p", "table", "details", "svg", "meter", "pre")
    }


class Projection:
    """先为所有页面分配唯一锚点，再改写跨页跳转。"""

    def __init__(self):
        self.shell: Record = {}
        self.paragraphs: dict[str, list[Record]] = {}
        self.anchors: Record = {}
        self.articles: Record = {}
        self.controls: list[Record] = []
        self.missing: list[Record] = []
        self.industry = {"items": 0, "archives": 0}
        self.excluded: list[Record] = []
        self.used: set[str] = set()
        self.ids: dict[tuple[str, int], str] = {}

    def load(self, page: str, src: str) -> list[tuple[str, Node, str]]:
        """登记正文外壳、导航图标以及被单列的术语表。"""
        root = _parse(page, src)
        chapters = _chapters(page, root)
        included = {id(c) for n in chapters for c in n.walk()}
        outside = [c for c in root.walk() if id(c) not in included]
        self.shell[page] = {
            "anchors": [
                c.attrs["id"]
                for c in outside
                if re.fullmatch("[A-Za-z0-9_-]+", c.attrs.get("id", ""))
            ],
            "svg": sum(c.tag == "svg" for c in outside),
            "controls": [
                {"seq": c.seq, **policy.control(c.tag, c.attrs)}
                for c in outside
                if c.tag in {"input", "button", "select"}
            ],
        }
        return [(page, n, self.register(page, n)) for n in chapters]

    def register(self, page: str, node: Node) -> str:
        """建立双向映射。"""
        old = node.attrs.get("id", "")
        slug = old if page == "guide" else f"legacy-{page}" + ("-" + old if old else "")
        if not re.fullmatch("[a-z][a-z0-9-]*", slug) or slug in self.used:
            raise ValueError("slug")
        self.used.add(slug)
        self.articles[slug] = {"source": page + "#" + old}
        self.anchors.setdefault(page + "#", {"article": slug, "target": slug})
        for child in node.walk():
            key = child.attrs.get("id")
            if not key or not re.fullmatch("[A-Za-z0-9_-]+", key):
                continue
            target = slug if child is node and key in self.used else key
            if child is not node and key in self.used:
                target = slug + "-" + key
            if page + "#" + key in self.anchors or (child is not node and target in self.used):
                raise ValueError("duplicate")
            self.used.add(target)
            self.ids[page, child.seq] = target
            self.anchors[page + "#" + key] = {"article": slug, "target": target}
        return slug

    def href(self, page: str, value: str) -> str:
        """仅允许投影内部引用。"""
        link = urlsplit(value)
        if not value or link.scheme or link.netloc or link.query:
            return ""
        path = (
            posixpath.normpath(posixpath.join(posixpath.dirname(PAGES[page]), link.path))
            if link.path
            else PAGES[page]
        )
        key = next((k for k, p in PAGES.items() if p == path), None)
        target = self.anchors.get(f"{key}#{link.fragment}")
        return f' href="#{target["target"]}"' if target else ""

    def exclude(self, page: str, node: Node, reason: str) -> str:
        """仅登记序号和原因，不在账本泄露被排除内容。"""
        self.excluded.append({"page": page, "seq": node.seq, "reason": reason})
        return ""

    def item(self, node: Node) -> str:
        """行业页只保留旧定位和受限分类，不推断错误原因。"""
        values = node.attrs
        target = self.ids["industry", node.seq]
        self.exclude("industry", node, "sample")
        if "data-domain" not in values:
            self.industry["archives"] += 1
            attrs = f'data-archive-ordinal="{self.industry["archives"]}"'
            label = target
        else:
            domain, kind, result = values["data-domain"], values["data-kind"], values["class"]
            if (
                domain not in policy.DOMAINS
                or kind not in policy.KINDS
                or result not in {"pass", "fail"}
            ):
                raise ValueError("category")
            self.industry["items"] += 1
            attrs = f'data-domain="{domain}" data-kind="{kind}" data-result="{result}" data-ordinal="{self.industry["items"]}"'
            label = f"{target} · {domain} · {kind} · {result}"
        return f'<details id="{target}" {attrs}><summary>{label}</summary><small>#{target}</small></details>'

    def samples(self, page: str, node: Node) -> str | None:
        """仅输出已知阅读标签。"""
        tag = node.tag
        if page == "studio" and (tag == "blockquote" or ("lang" in node.attrs and tag == "p")):
            return self.exclude(page, node, "excerpt")
        if page == "industry" and tag == "details" and "id" in node.attrs:
            return self.item(node)
        if page == "qa" and tag in {"details", "pre"}:
            self.exclude(page, node, "sample")
            if tag == "pre":
                return ""
            return (
                f"<details><summary>QA · {node.seq}</summary>"
                + "".join(self.render(page, c) for c in node.children if c.tag == "table")
                + "</details>"
            )
        policy.split_teaching(
            node,
            lambda part: self.excluded.append(
                {"page": page, "seq": node.seq, "part": part, "reason": "frontend"}
            ),
        )
        empty = (
            tag in {"p", "li", "dd", "a", "ul", "ol"}
            and not node.plain()
            and not any(
                "id" in c.attrs or c.tag in {"svg", "img", "i", "table"} for c in node.walk()
            )
        )
        return "" if empty else None

    def filtered(self, page: str, node: Node) -> str | None:
        """按最小阅读单元决定去向。"""
        tag = node.tag
        if tag == "figure" and any(n.tag == "img" for n in node.walk()):
            return self.exclude(page, node, "screenshot")
        if tag in {"", "p", "li", "pre", "td", "th", "blockquote", "svg", "summary"} and (
            cause := policy.reason(node.plain())
        ):
            return self.exclude(page, node, cause)
        if not tag:
            value, n = policy.RESOURCE.subn(f"〔{page}·{node.seq}〕", node.text)
            if n:
                self.exclude(page, node, "path")
            return escape(value)
        if tag not in TAGS | policy.SVG | {"root", "html", "body", "main"}:
            return self.exclude(page, node, "shell")
        return None

    def render(self, page: str, node: Node) -> str:
        """仅复制无副作用的静态结构。"""
        if (item := self.samples(page, node)) is not None:
            return item
        if (replacement := self.filtered(page, node)) is not None:
            return replacement
        tag = node.tag
        content = "".join(self.render(page, c) for c in node.children)
        if tag not in TAGS | policy.SVG:
            return content
        if tag in {"td", "th", "caption"} and "@" in content:
            content += " "
        tag = "section" if tag == "article" else tag
        target = self.ids.get((page, node.seq))
        attrs = f' id="{target}"' if target else ""
        attrs += policy.attributes(tag, node.attrs)
        if _review(node):
            attrs += f' data-review-seq="{node.seq}"'
        if page == "rag":
            attrs += _rag(node)
        if tag == "i" and not content and (bar := policy.meter(node.attrs.get("style", ""))):
            return bar
        if tag == "a":
            attrs += self.href(page, node.attrs.get("href", ""))
        return "<br>" if tag == "br" else f"<{tag}{attrs}>{content}</{tag}>"

    def audit(self, page: str, node: Node, slug: str, body: str) -> None:
        """章节、留存量、需复核段落和逐节映射均通过顺序号定位。"""
        sections = []
        for child in node.walk():
            if (
                child.tag == "details"
                and any(c.omitted for c in child.children)
                and not any(
                    c.tag == "p" and c.plain() and not policy.reason(c.plain())
                    for c in child.children
                )
            ):
                raise ValueError("edit")
            if child.tag in {"h1", "h2", "section"} and ("id" in child.attrs or page == "qa"):
                target = self.ids.get((page, child.seq), slug)
                sections.append({"seq": child.seq, "tag": child.tag, "target": target})
        self.articles[slug].update(
            {
                "seq": node.seq,
                "sections": sections,
                "retained": _counts(body),
                "review": [int(n) for n in re.findall(' data-review-seq="([0-9]+)"', body)],
                "state": "editorial-review",
            }
        )

    def inventory(self, page: str, node: Node, slug: str) -> None:
        """为替代控件记录来源、字段和可安全投影的枚举。"""
        for child in node.walk():
            if child.omitted:
                self.exclude(page, child, "frontend")
            if child.tag == "p" and len(child.plain()) >= 16 and not policy.reason(child.plain()):
                self.paragraphs.setdefault(child.plain(), []).append(
                    {"article": slug, "seq": child.seq}
                )
            target = self.ids.get((page, child.seq))
            if child.tag == "tbody" and not child.plain():
                self.missing.append({"article": slug, "target": target, "reason": "dynamic-table"})
            if child.tag in {"button", "input", "select"}:
                self.controls.append(
                    {"article": slug, "seq": child.seq, **policy.control(child.tag, child.attrs)}
                )

    def article(self, page: str, node: Node, slug: str) -> str:
        """生成离线阅读器消费的局部片段。"""
        start = len(self.excluded)
        self.inventory(page, node, slug)
        title = next(n.plain() for n in node.walk() if n.tag in {"h1", "h2"})
        if policy.reason(title) or policy.RESOURCE.search(title):
            title = slug
        group = GROUPS.get(page, "评测归档")
        alias = self.ids.get((page, node.seq), slug)
        body = f'<span id="{alias}"></span>' if alias != slug else ""
        body += "".join(self.render(page, c) for c in node.children)
        for excluded in self.excluded[start:]:
            excluded["article"] = slug
        self.audit(page, node, slug, body)
        return f'<article data-study-article="{slug}" id="{slug}" data-title="{escape(title)}" data-group="{group}" hidden>{body}</article>'


def project(pages: dict[str, str], *, edits: list[Record] | None = None) -> tuple[str, Record]:
    """在内存中生成片段和去向清单，供合成测试与离线重建共用。"""
    bundle = Projection()
    parts = [part for key in PAGES if key in pages for part in bundle.load(key, pages[key])]
    editor = study_edits.Editor(edits if edits is not None else [])
    digests = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in pages.items()}
    for index, (page, node, _) in enumerate(parts, 1):
        editor.prepare(index, node, digests[page])
    if editor.pending:
        raise ValueError("edit")
    html = "\n".join(bundle.article(*part) for part in parts)
    ids = set(re.findall(' id="([^"]+)"', html))
    for key, row in list(bundle.anchors.items()):
        if row["target"] not in ids:
            page, old = key.split("#")
            bundle.shell[page]["anchors"].append(old)
            del bundle.anchors[key]
    duplicates = [rows for rows in bundle.paragraphs.values() if len(rows) > 1]
    return html, {
        "edits": editor.queue,
        "shell": bundle.shell,
        "duplicates": duplicates,
        "anchors": bundle.anchors,
        "articles": bundle.articles,
        "excluded": bundle.excluded,
        "industry": bundle.industry,
        "controls": bundle.controls,
        "missing": bundle.missing,
    }


def _read(path: Path) -> bytes:
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("path")
    return path.read_bytes()


def _sources(root: Path) -> dict[str, str]:
    manifest = json.loads(_read(root / "sha256.json"))
    pages = {}
    for key, relative in PAGES.items():
        data = _read(root / "study" / relative)
        if manifest[relative] != [len(data), hashlib.sha256(data).hexdigest()]:
            raise ValueError("digest")
        pages[key] = data.decode("utf-8")
    return pages


def _validate(html: str, ledger: Record) -> None:
    ids = re.findall(' id="([^"]+)"', html)
    links = re.findall(' href="#([^"]+)"', html)
    if len(ids) != len(set(ids)) or set(links) - set(ids):
        raise ValueError("anchors")
    if any(row["target"] not in ids for row in ledger["anchors"].values()):
        raise ValueError("targets")
    if re.search(r"<(?:script|iframe|style|form|button|input)\b|<[^>]*\son[a-z]+=", html, re.I):
        raise ValueError("active")
    if set(PAGES) != {row["source"].split("#")[0] for row in ledger["articles"].values()}:
        raise ValueError("missing")


def verify_baseline(html: str, ledger: Record) -> None:
    """固定旧版快照的结构下限，不能用七个空壳代替原章和匿名条目。"""
    articles = ledger["articles"]
    chapters = {f"m{i:02}" for i in range(1, 25)}
    if not chapters <= articles.keys() or any(
        not articles[key]["retained"]["p"] for key in chapters
    ):
        raise ValueError("baseline")
    counts = _counts(html)
    shell = ledger["shell"].values()
    checks = (
        len(articles) == 59,
        counts["svg"] == 48,
        counts["table"] == 88,
        counts["meter"] == 52,
        ledger["industry"] == {"items": 128, "archives": 96},
        html.count(' data-result="fail"') == 4,
        html.count(" data-module") == 16,
        html.count(' data-panel="D"') == html.count(' data-panel="H"') == 2,
        sum(len(v["controls"]) for v in shell) + len(ledger["controls"]) == 173,
        sum(row["reason"] == "screenshot" for row in ledger["excluded"]) == 31,
        len(ledger["anchors"]) + sum(len(v["anchors"]) for v in shell) == 485,
    )
    if not all(checks):
        raise ValueError("baseline")


def _files(root: Path, baseline: bool, edits: Path | None) -> dict[str, bytes]:
    pages = _sources(root)
    changes = [] if edits is None else json.loads(_read(edits))
    if not isinstance(changes, list):
        raise ValueError("edit")
    html, ledger = project(pages, edits=changes)
    queue = ledger.pop("edits")
    ledger["applied"] = [{k: v for k, v in row.items() if k != "text"} for row in changes]
    _validate(html, ledger)
    if baseline:
        verify_baseline(html, ledger)
    ledger["status"] = "awaiting-editorial-review"
    ledger["pages"] = {
        key: {"source": PAGES[key], "sha256": hashlib.sha256(src.encode()).hexdigest()}
        for key, src in pages.items()
    }
    ledger["html_sha256"] = hashlib.sha256(html.encode()).hexdigest()
    return {
        "articles.html": html.encode(),
        "edits.json": json.dumps(queue, ensure_ascii=False, indent=2).encode(),
        "ledger.json": json.dumps(ledger, ensure_ascii=False, indent=2).encode(),
    }


def _check(folder: Path, files: dict[str, bytes]) -> None:
    if folder.stat().st_mode & 0o777 != 0o700 or {p.name for p in folder.iterdir()} != files.keys():
        raise ValueError("directory")
    for name, data in files.items():
        path = folder / name
        if _read(path) != data or path.stat().st_mode & 0o777 != 0o600:
            raise ValueError("mismatch")


def _validate_workspace(root: Path, folder: Path, edits: Path | None) -> None:
    """两种产物只落到固定私有目录的直接子目录，修订清单与产物平级。"""
    parent = folder.parent
    if (
        parent not in (WORKSPACE, Path.home() / ".local/share/folio/study-build/20261229")
        or parent.resolve() != parent
        or not parent.is_dir()
        or stat.S_IMODE(parent.stat().st_mode) != 0o700
        or folder.name == ".."
        or folder.is_symlink()
        or folder.is_relative_to(root)
        or folder.is_relative_to(Path(__file__).resolve().parents[1])
    ):
        raise ValueError("path")
    if edits is not None:
        if edits.parent != parent or edits.is_relative_to(root):
            raise ValueError("edit")
        info = edits.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("edit")


def rebuild(
    root: Path,
    folder: Path,
    *,
    check: bool = False,
    baseline: bool = False,
    edits: Path | None = None,
) -> None:
    """从清单中的七页复建。核验时只读，比对每个字节和本地权限。"""
    _validate_workspace(root, folder, edits)
    files = _files(root, baseline, edits)
    if not check:
        folder.mkdir(mode=0o700)
        for name, data in files.items():
            with (folder / name).open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(data)
    _check(folder, files)


def main() -> None:
    """仅向私有暂存目录写入，不向标准输出或错误输出传递原文。"""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", type=Path)
    mode.add_argument("--check", type=Path)
    parser.add_argument("--edits", type=Path)
    args = parser.parse_args()
    folder = args.build or args.check
    root = Path.home() / ".local/share/folio/backups/20261229-study-6e4ca82"
    rebuild(root, folder, check=args.check is not None, baseline=True, edits=args.edits)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, IndexError, TypeError, RecursionError, StopIteration):
        sys.exit("invalid_projection")
