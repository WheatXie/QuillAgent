"""本机编辑清单只含受控分类，按锚点替换纯文字或排除已复核的普通段落。"""

import hashlib
import re
from collections import Counter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.study_archive import Node

if __package__:
    from scripts import study_policy as policy
else:
    import study_policy as policy

TOPICS = [
    "RAG",
    "Trace",
    "Agent",
    "Runtime",
    "DAG",
    "OCR",
    "PDF",
    "MinerU",
    "SSE",
    "SQL",
    "SQLite",
    "FTS5",
    "BM25",
    "HNSW",
    "Embedding",
    "Rerank",
    "Recall",
    "Precision",
    "MRR",
    "nDCG",
    "TopK",
    "Token",
    "API",
    "JSON",
    "Schema",
    "公式",
    "表格",
    "图片",
    "版面",
    "解析",
    "分块",
    "切块",
    "父块",
    "子块",
    "段落",
    "页码",
    "坐标",
    "锚点",
    "引用",
    "证据",
    "核验",
    "向量",
    "关键词",
    "全文检索",
    "混合检索",
    "检索",
    "重排",
    "召回",
    "排序",
    "索引",
    "语义",
    "相似度",
    "去重",
    "路由",
    "规划",
    "调度",
    "工具调用",
    "工具",
    "并发",
    "事务",
    "写入",
    "锁",
    "幂等",
    "重试",
    "恢复",
    "回滚",
    "超时",
    "取消",
    "记忆",
    "项目记忆",
    "会话",
    "摘要",
    "上下文",
    "压缩",
    "提示词",
    "追问",
    "意图",
    "改写",
    "生成",
    "拒答",
    "幻觉",
    "文献",
    "论文",
    "文档",
    "文件",
    "上传",
    "导入",
    "笔记",
    "批注",
    "选区",
    "定位",
    "版本",
    "哈希",
    "指纹",
    "快照",
    "冻结",
    "权限",
    "隔离",
    "持久化",
    "缓存",
    "存储",
    "数据库",
    "接口",
    "契约",
    "事件",
    "流式",
    "输出",
    "日志",
    "回放",
    "评测",
    "指标",
    "评审",
    "裁判",
    "对照",
    "基线",
    "分数",
    "成本",
    "延迟",
    "预算",
    "失败",
    "回归",
    "复算",
    "行业",
]
QUESTION = re.compile(
    r"[?？]|(?:^|[\s：:])(?:如何|为什么|怎么|怎样|是否|能否|哪些|什么|谁|何时|"
    r"where|why|how|what|which|question|prompt)(?=[\s：:？?]|$)",
    re.I,
)
# 中文标题常省略问号，疑问词也不靠空格分词。正文和折叠题仍用原规则。
HEADING_QUESTION = re.compile(
    r"(?<!无论)(?<!不管)(?:如何|为何|怎么|怎样|是否|能否|可否|是不是|有没有|"
    r"哪[里个些种]|哪一[种个项]|什么|谁|(?<!任)何时|[吗呢]\s*$)"
)
HEADINGS = {"h1", "h2", "h3", "h4"}
BODY = {"p", "li", "dd", "dt", "blockquote", "pre", "small", "td", "th", "figcaption", "svg"}
INLINE = {"", "b", "strong", "i", "span", "small", "em", "u", "br"}
CONTAINERS = {"root", "html", "body", "main", "article", "section", "header", "aside", "div"}
Row = dict[str, Any]


def heading_question(text: str) -> bool:
    """篇名和节名使用陈述句。未编辑的原稿仍只标记供复核。"""
    return bool(QUESTION.search(text) or HEADING_QUESTION.search(text))


def topics(value: str) -> list[str]:
    """仅按固定词表给编辑提供主题线索。"""
    lower = value.lower()
    labels = [term for term in TOPICS if term.lower() in lower]
    if "引用" in labels and "核验" in labels:
        labels.append("引用核验")
    return labels


def check(change: Row) -> None:
    """每个锚点只允许一项操作，排除原因固定，文字仍按原规则校验。"""
    binding = {"article", "seq", "anchor"}
    if (
        not isinstance(change, dict)
        or not binding <= change.keys()
        or not isinstance(change["article"], str)
        or not re.fullmatch(r"A[0-9]{3}", change["article"])
        or type(change["seq"]) is not int
        or not isinstance(change["anchor"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", change["anchor"])
    ):
        raise ValueError("edit")
    if change.keys() == binding | {"omit"} and change["omit"] == "frontend":
        return
    text = change.get("text")
    if (
        change.keys() != binding | {"text"}
        or not isinstance(text, str)
        or not 0 < len(text.strip()) <= 4096
        or not text.isprintable()
        or re.search(r"[<>]|(?:^|[\s（(])(?:/|~|[a-zA-Z]:)|\bwww\.", text)
        or policy.reason(text)
        or policy.RESOURCE.search(text)
        or policy.ACTION.search(text)
    ):
        raise ValueError("edit")


def visible(root: "Node") -> list["Node"]:
    """排除整幅截图，子节点不提供编辑入口。"""
    ignored = {
        c.seq
        for figure in root.walk()
        if figure.tag == "figure" and any(n.tag == "img" for n in figure.walk())
        for c in figure.walk()
    }
    return [
        n for n in root.walk() if n.seq not in ignored and n.tag in BODY | HEADINGS | {"summary"}
    ]


def context(nodes: list["Node"]) -> dict[int, list[str]]:
    """以正文高频专业词辅助辨认短标题，不输出正文及样本。"""
    result = {}
    counts = Counter()
    for node in reversed(nodes):
        if node.tag in {"p", "li", "dd"} and not policy.reason(node.plain()):
            counts.update(topics(node.plain()))
        if node.tag in HEADINGS | {"summary"}:
            result[node.seq] = [label for label, _ in counts.most_common(8)]
            if node.tag == "h2":
                counts.clear()
    return result


def classify(node: "Node", title: "Node") -> tuple[str, list[str]]:
    """按文档结构区分篇名、节名和折叠提问。"""
    role = {"summary": "summary", "svg": "diagram"}.get(node.tag, "body")
    if node.tag in HEADINGS:
        role = "title" if node is title else "heading"
    reasons = [role] if role in {"title", "heading", "summary"} else []
    raw = node.plain()
    question = heading_question(raw) if node.tag in HEADINGS else QUESTION.search(raw)
    if question:
        reasons.append("question")
    if policy.FRONTEND.search(raw):
        reasons.append("filter")
    if policy.REVIEW.search(raw):
        reasons.append("mixed")
    if re.search(
        r"点回|点开|右侧|打开|先在「|点一下|进入「|文件栏|点回答|点「|选「|"
        r"截图|图中的|下方|行距|勾选|侧边|切到|从「|在「|下载|边注|原件|"
        r"指针|上方|看原文|导入|单篇|约定|左侧|复跑|批注|对话框|绘图|图形|图像|点选|复现实验|标记|下拉",
        raw,
    ):
        reasons.append("instruction")
    return role, reasons


def _paragraphs(node: "Node") -> set[int]:
    """只沿普通正文容器查找段落，避免进入样本、表格或交互区域。"""
    if node.tag == "p":
        return {node.seq}
    if node.tag == "details":
        return _fold_tail(node)
    if node.tag not in CONTAINERS or any(
        k.startswith("on") or k in {"role", "contenteditable", "tabindex", "data-panel"}
        for k in node.attrs
    ):
        return set()
    return {seq for child in node.children for seq in _paragraphs(child)}


def _fold_tail(node: "Node") -> set[int]:
    """普通折叠题仅开放末段，QA 样本在解析时已清空题干与正文。"""
    parts = [c for c in node.children if c.tag or c.text.strip()]
    if (
        node.attrs
        or len(parts) < 3
        or parts[0].tag != "summary"
        or any(c.tag != "p" for c in parts[1:])
        or any(not _plain(c) or not c.plain() for c in parts)
        or any(policy.reason(c.plain()) for c in parts[:-1])
    ):
        return set()
    return {parts[-1].seq}


def _plain(node: "Node") -> bool:
    """链接仅允许随整段排除，既有文字替换仍不得跨链接。"""
    for child in node.walk():
        if child is not node and child.tag not in INLINE | {"a"}:
            return False
        allowed = {"class", "title", "style"}
        if child.tag == "a":
            allowed.add("href")
            href = child.attrs.get("href", "")
            if ":" in href and not (
                child.attrs.keys() == {"href"}
                and re.fullmatch(r"https://[a-z0-9.-]+(?:[/?#][^\s\\]*)?", href, re.I)
            ):
                return False
        if child.attrs.keys() - allowed or (child.tag == "i" and "style" in child.attrs):
            return False
    return True


class Editor:
    """源页指纹、篇号和原始元素序号共同约束每次编辑。"""

    def __init__(self, changes: list[Row]):
        self.queue: list[Row] = []
        self.pending = {}
        if not isinstance(changes, list):
            raise ValueError("edit")
        for change in changes:
            check(change)
            key = change["article"], change["seq"], change["anchor"]
            if key in self.pending:
                raise ValueError("edit")
            self.pending[key] = change.copy()

    def prepare(self, index: int, root: "Node", digest: str) -> None:
        """在内容过滤前建立清单，跳过已经隔离的样本、控件及私有材料。"""
        article = f"A{index:03}"
        title = next(c for c in root.walk() if c.tag in {"h1", "h2"})
        nodes = visible(root)
        nearby = context(nodes)
        paragraphs = _paragraphs(root)
        for node in nodes:
            tag = node.tag
            raw = node.plain()
            if not raw or policy.reason(raw) == "private":
                continue
            role, reasons = classify(node, title)
            if not reasons:
                continue
            binding = f"{digest}/{article}/{node.seq}/{tag}"
            anchor = hashlib.sha256(binding.encode()).hexdigest()
            editable = tag not in {"svg", "pre"} and all(
                c.tag in INLINE and "id" not in c.attrs for c in node.walk() if c is not node
            )
            omittable = (
                "mixed" in reasons and tag == "p" and node.seq in paragraphs and _plain(node)
            )
            self.queue.append(
                {
                    "article": article,
                    "seq": node.seq,
                    "anchor": anchor,
                    "role": role,
                    "tag": tag,
                    "question": "question" in reasons,
                    "reasons": reasons,
                    "topics": topics(raw),
                    "context": nearby.get(node.seq, []),
                    "editable": editable,
                    "omittable": omittable,
                    "chars": len(raw),
                }
            )
            change = self.pending.pop((article, node.seq, anchor), None)
            if change is None:
                continue
            if "omit" in change and omittable:
                node.omitted = True
                node.children.clear()  # 无锚点的空段由投影跳过，不再计入重复段落。
            elif "text" in change and editable:
                if tag in HEADINGS and heading_question(change["text"]):
                    raise ValueError("edit")
                node.children = [type(node)("", {}, node.seq, text=change["text"])]
            else:
                raise ValueError("edit")
