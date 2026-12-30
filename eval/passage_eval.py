"""给定已知页码，测单次和连续精读能否覆盖原文。完全离线，不测模型选页能力。"""

import argparse
import json
from dataclasses import replace

from chunking_eval import input_fingerprints, match_evidence_in_text
from quill_agent.agent.passages import (
    PAGE_TARGET,
    READ_FILE_CHAR_LIMIT,
    ReadSpec,
    equation_passage,
    read_window,
)
from quill_agent.reading_doc import ReadingDoc, build_reading_doc
from replay_tools import DATASET, DEFAULT_RUNS_DIR, OUTPUT, _load_corpus_blocks, parse_dataset


def windows(doc: ReadingDoc, page: int) -> tuple[str, list[str]]:
    """还原旧页首截取，逐次按系统发放的光标读完同一页，校验实际字符覆盖。"""
    entries = [s for s in doc.spans if s.page == page]
    full = doc.markdown[entries[0].start : entries[-1].end]
    spec = ReadSpec(doc.file_id, page, page, "")
    seen: set[str] = set()
    chunks: list[str] = []
    while True:
        part = read_window(doc, spec)
        if not part or part.next_cursor in seen:
            raise ValueError(f"{doc.file_id} 第 {page} 页光标异常")
        text = "\n\n".join(doc.markdown[a:b] for a, b in part.segments)
        if not text or len(text) > READ_FILE_CHAR_LIMIT:
            raise ValueError("精读内容为空或超出限制")
        chunks.append(text)
        if not part.next_cursor:
            break
        seen.add(part.next_cursor)
        spec = replace(spec, cursor=part.next_cursor)
    if "".join(full.split()) != "".join("".join(chunks).split()):
        raise ValueError(f"{doc.file_id} 第 {page} 页存在漏读或重复")
    return full[:PAGE_TARGET], chunks


def main(*, qa_stdout: bool = False) -> None:
    """按同一套 51 个标注逐个检查，另查带公式号的原始定位。"""
    dataset = parse_dataset(json.loads(DATASET.read_text(encoding="utf-8")))
    corpus = _load_corpus_blocks(dataset, runs_dir=DEFAULT_RUNS_DIR, blocks_by_doc=None)
    docs = {fid: build_reading_doc(raw, file_hash=h) for fid, (raw, h, _) in corpus.items()}
    pages = {
        (fid, page): windows(doc, page)
        for fid, doc in docs.items()
        for page in sorted({s.page for s in doc.spans})
    }
    rows = []
    for ev in dataset.evidence.values():
        before, pieces = pages[ev.document_id, ev.pdf_page]
        doc = docs[ev.document_id]
        formula = None
        if label := ev.locator.get("equation"):
            part = equation_passage(doc, str(label), 2400)
            formula = bool(
                part
                and any(
                    loc["page"] == ev.pdf_page
                    and (
                        loc["block_id"] == ev.locator.get("block_id")
                        if ev.locator.get("block_id")
                        else match_evidence_in_text(ev, loc["quote"])
                    )
                    for a, b in part.segments
                    for loc in doc.index.locate(a, b)
                )
            )
        rows.append(
            {
                "id": ev.id,
                "old": match_evidence_in_text(ev, before),
                "first": match_evidence_in_text(ev, pieces[0]),
                "any_window": any(match_evidence_in_text(ev, t) for t in pieces),
                "together": match_evidence_in_text(ev, "\n\n".join(pieces)),
                "formula": formula,
            }
        )
    summary = {
        "documents": len(docs),
        "pages": len(pages),
        "before_chars": sum(len(v[0]) for v in pages.values()),
        "first_chars": sum(len(v[1][0]) for v in pages.values()),
        "max_chars": max(len(text) for _, pieces in pages.values() for text in pieces),
        "continued_pages": sum(len(v[1]) > 1 for v in pages.values()),
        "labels": len(rows),
        **{
            key: sum(bool(row[key]) for row in rows)
            for key in ("old", "first", "any_window", "together", "formula")
        },
    }
    report = {"summary": summary, "rows": rows, **input_fingerprints(DATASET, DEFAULT_RUNS_DIR)}
    if qa_stdout:
        print(json.dumps(report))
        return
    OUTPUT.mkdir(exist_ok=True, parents=True)
    (OUTPUT / "passages.json").write_text(json.dumps(report, indent=2))
    print(summary)
    for row in rows:
        if not row["first"] or row["formula"] is not None:
            print(row)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qa-stdout", action="store_true")
    main(qa_stdout=parser.parse_args().qa_stdout)
