"""用合成数据测试离线集成，不访问本机备份、学习材料或评测记录。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import study_book as book

TEMPLATE = (
    "<head><style>/*__STUDY_CSS__*/</style></head><!--__STUDY_ARTICLES__-->"
    '<script type="application/json">__STUDY_JSON__</script><script>/*__STUDY_JS__*/</script>'
)


class StudyBookTest(unittest.TestCase):
    """保留真实的文件权限检查与拼接过程，隔离各来源。"""

    def setUp(self) -> None:
        """创建仅含合成输入的暂存区。"""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.root = self.work / "backup"
        self.out = self.work / "preview"
        (self.work / "reader.html").write_text(TEMPLATE)
        (self.work / "reader.css").write_text("body{}")
        (self.work / "reader.js").write_text('void "__STUDY_JSON__"')
        self.enterContext(patch.object(book.archive, "WORKSPACE", self.work))
        self.enterContext(patch.object(book, "READER", self.work))
        self.enterContext(
            patch.object(book.history, "build_registered", return_value='{"nodes":[{"id":"n"}]}')
        )
        self.title = "</script>\u2028&<!--__STUDY_ARTICLES__-->"
        self.enterContext(
            patch.object(book.history, "review_copy", return_value={"titles": {"n": self.title}})
        )
        articles = b'<article data-study-article="m01">__STUDY_JSON__</article>'
        digest = book._digest(articles)
        ledger = {
            "pages": {"guide": {"sha256": "a"}},
            "html_sha256": digest,
            "applied": [],
            "articles": {"m01": {}},
            "anchors": {},
        }
        files = {"articles.html": articles, "ledger.json": json.dumps(ledger).encode()}
        self.enterContext(patch.object(book.archive, "_files", return_value=files))
        self.legacy = {"sha256": {"guide": "a"}, "projectionSha256": digest, "controls": []}
        self.enterContext(patch.object(book.recompute, "build", return_value=self.legacy))

    def test_round_trip(self) -> None:
        """复建稳定，文中标记原样保留，清单可追溯，篡改可检出。"""
        (self.work / "legacy.js").write_text("void 1")
        (self.work / "legacy.css").write_text("article{}")
        book.rebuild(self.root, self.out)
        book.rebuild(self.root, self.out, check=True)
        page = self.out / "index.html"
        manifest = json.loads((self.out / "manifest.json").read_bytes())
        self.assertEqual(manifest["html_sha256"], book._digest(page.read_bytes()))
        self.assertTrue(manifest["legacy_assets"])
        html = page.read_text()
        self.assertIn('void "__STUDY_JSON__"\n;\nvoid 1', html)
        self.assertIn("body{}\narticle{}", html)
        self.assertIn("__STUDY_JSON__</article>", html)
        data = json.loads(html.split('application/json">')[1].split("</script>")[0])
        self.assertEqual(data["titles"]["n"], self.title)
        self.assertEqual(data["legacy"], self.legacy)
        with self.assertRaises(FileExistsError):
            book.rebuild(self.root, self.out)
        page.write_text("changed")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            book.rebuild(self.root, self.out, check=True)

    def test_persistent_workspace(self) -> None:
        """同目录清单可复建，核验不修复额外文件，也不重写已交付内容。"""
        self.enterContext(patch.object(Path, "home", return_value=self.work))
        work = self.work / ".local/share/folio/study-build/20261229"
        work.mkdir(parents=True, mode=0o700)
        out = work / "preview"
        edits = work / "changes.json"
        edits.write_text("[]")
        edits.chmod(0o600)
        book.rebuild(self.root, out, edits=edits)
        before = {p: p.stat().st_mtime_ns for p in [edits, *out.iterdir()]}
        book.rebuild(self.root, out, edits=edits, check=True)
        extra = out / "extra"
        extra.write_text("keep")
        with self.assertRaisesRegex(ValueError, "directory"):
            book.rebuild(self.root, out, edits=edits, check=True)
        self.assertEqual(extra.read_text(), "keep")
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in before})
        with self.assertRaisesRegex(ValueError, "edit"):
            book.rebuild(self.root, self.out, edits=edits)
        self.assertFalse(self.out.exists())

    def test_reject_drift(self) -> None:
        """备份与投影任一侧的指纹漂移都不得落盘。"""
        for key in ("sha256", "projectionSha256"):
            with patch.dict(self.legacy, {key: "changed"}), self.assertRaises(ValueError):
                book.rebuild(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_reject_unsafe_template(self) -> None:
        """拒绝缺位、重复替换点与提前闭合。"""
        for name, text in (
            ("reader.html", TEMPLATE.replace("__STUDY_JSON__", "")),
            ("reader.html", TEMPLATE + "__STUDY_JSON__"),
            ("reader.js", "</sCript>"),
            ("reader.css", "</STYLE>"),
        ):
            path = self.work / name
            original = path.read_text()
            path.write_text(text)
            with self.assertRaises(ValueError):
                book.rebuild(self.root, self.out)
            path.write_text(original)

    def test_reject_links(self) -> None:
        """构建和只读核验均拒绝输出目录软链。"""
        self.out.symlink_to(self.root)
        for check in (True, False):
            with self.assertRaisesRegex(ValueError, "path"):
                book.rebuild(self.root, self.out, check=check)
