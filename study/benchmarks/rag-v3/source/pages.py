"""从公开论文生成独立的正文参考位置。必须在项目根目录执行。"""

import json, random, hashlib, re, pymupdf as fitz
from pathlib import Path
from collections import defaultdict
import sys

source = Path(__file__).resolve().parent
tmp = Path(sys.argv[1])
tmp.mkdir(parents=True, exist_ok=True)
pin = json.loads(Path("eval/datasets/rag-transfer.v1.json").read_bytes())
base = Path("study/benchmarks/industry-v1/library")


def write(key, obj):
    (tmp / key).write_text(json.dumps(obj, ensure_ascii=False, indent=1))


pages = {}
by = defaultdict(list)
refs = {}
for path in sorted(base.glob("*/P[0-9][0-9][0-9] *.pdf")):
    doc = path.name[:4]
    by[path.parent.name].append(doc)
    refs[doc] = dict(sha=hashlib.sha256(path.read_bytes()).hexdigest(), domain=path.parent.name)
    with fitz.open(path) as pdf:
        for i, page in enumerate(pdf, 1):
            s = page.get_text(sort=True)
            s = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", s)
            s = " ".join(s.split())
            if len(s) > 80:
                pages[f"{doc}:{i}"] = s
        refs[doc]["pages"] = len(pdf)
assert len(refs) == 85
rng = random.Random(3401)
data = {}
for domain, docs in sorted(by.items()):
    docs = docs.copy()
    rng.shuffle(docs)
    n = 0
    for doc in docs:
        pool = []
        for i in range(2, min(60, int(refs[doc]["pages"] * 0.80)) + 1):
            s = pages.get(f"{doc}:{i}", "")
            for m in re.finditer(r"(?<=\. )(?=[A-Z])", s):
                if m.start() < 100:
                    continue
                e = s[m.start() : m.start() + 970]
                e = e[: e.rfind(". ") + 1]
                if (
                    len(e) < 560
                    or len(re.findall("[A-Za-z]", e)) < len(e) * 0.72
                    or e.count("[") > 7
                    or "references" in e.lower()
                ):
                    continue
                if re.search(r"\d", e):
                    pool.append((i, m.start(), e))
        if not pool:
            continue
        i, off, e = rng.choice(pool)
        key = f"{'D' if n < 2 else 'H'}{len(data) + 1:02d}"
        data[key] = dict(page=f"{doc}:{i}", start=off, excerpt=e)
        n += 1
        if n == 6:
            break
    assert n == 6
write("pages.json", pages)
write("refs.json", refs)
write("anchors.json", data)

verified = {}
for key, row in json.loads((source / "questions.json").read_bytes()).items():
    start = row["offset"]
    quote = data[key]["excerpt"][start : start + row["length"]]
    if hashlib.sha256(quote.encode()).hexdigest() != row["sha256"]:
        raise ValueError(f"Quote drift: {key}")
    verified[key] = dict(q=row["q"], a=row["a"], quote=quote, type=row["type"])
(tmp / "verified.json").write_text(json.dumps(verified, ensure_ascii=False, indent=2) + "\n")
for name in ("pages", "refs", "anchors", "verified"):
    key = "questions" if name == "verified" else name
    if hashlib.sha256((tmp / f"{name}.json").read_bytes()).hexdigest() != pin[key + "_sha256"]:
        raise ValueError(f"Source drift: {name}")
print(fitz.VersionBind, len(pages), len(data), sum(map(len, pages.values())))
