"""检索的单元测试：规范化、去噪、打分排序与候选上限。"""

from helpers import block

from quill_agent.agent import retrieval
from quill_agent.agent.retrieval import Candidate, RetrievalResult, extract_terms, retrieve


def test_extract_terms_folds_fullwidth_and_case() -> None:
    """全角字母与大小写先归一，英文取整词。"""
    terms = extract_terms("ＡＴＴＥＮＴＩＯＮ，Heads")
    assert terms == ["attention", "heads"]


def test_extract_terms_strips_accents_and_ligatures() -> None:
    """Unicode 归一后再切词，带音标与连字也能落成 ASCII 词。"""
    assert extract_terms("Café ﬁne") == ["cafe", "fine"]


def test_extract_terms_splits_chinese_bigrams_without_stopwords() -> None:
    """中文按二元字串切，提问套话不进查询词。"""
    terms = extract_terms("多头注意力用了多少个头")
    assert "多头" in terms
    assert "注意" in terms
    assert "用了" not in terms
    assert "多少" not in terms


def test_rare_term_outranks_repeated_common_term() -> None:
    """问罕见词时，含该词的块要排在满篇重复常见词的块前面。"""
    blocks = [
        block(id=f"common-{index}", page=index, reading_order=index, text="attention layer")
        for index in range(1, 6)
    ]
    blocks.append(
        block(id="rare", page=9, reading_order=9, text="energy measured in kilowatt hours")
    )

    result = retrieve(blocks, "kilowatt energy")

    assert result.candidates[0].block["id"] == "rare"


def test_document_frequency_counts_blocks_not_occurrences() -> None:
    """一个词在同一块重复 N 次，df 仍只记一次；词频另算。"""
    counts, frequencies, _lengths = retrieval._index(
        [block(text="alpha alpha alpha"), block(text="beta")]
    )

    assert counts[0]["alpha"] == 3
    assert frequencies["alpha"] == 1
    assert frequencies["beta"] == 1


def test_noise_block_types_are_ignored() -> None:
    """页眉、页码、脚注、参考文献不参与候选。"""
    blocks = [
        block(id="header", type="header", text="attention"),
        block(id="number", type="page_number", text="attention"),
        block(id="body", type="text", text="attention"),
    ]

    result = retrieve(blocks, "attention")

    assert [candidate.block["id"] for candidate in result.candidates] == ["body"]


def test_top_k_and_tie_order_are_deterministic() -> None:
    """同分按页码、阅读顺序、块 id 排，前 k 个每次一样。"""
    blocks = [
        block(id="b2", page=2, reading_order=2, text="alpha beta"),
        block(id="b1", page=1, reading_order=1, text="alpha beta"),
        block(id="b3", page=3, reading_order=3, text="alpha beta"),
    ]

    result = retrieve(blocks, "alpha", top_k=2)

    assert [candidate.block["id"] for candidate in result.candidates] == ["b1", "b2"]


def test_no_valid_terms_when_language_does_not_match() -> None:
    """中文问题碰英文块时没有有效词，调用方据此决定是否改写一次。"""
    result = retrieve([block(text="multi head attention")], "多头注意力用了多少个")

    assert result.valid_terms == ()
    assert result.candidates == ()


def test_rewritten_phrases_are_tokenized() -> None:
    """改写回来的是短语，也要切成词再匹配。"""
    blocks = [block(id="answer", text="we employ eight parallel attention heads")]

    result = retrieve(blocks, "用了多少个头", extra_terms=("parallel attention heads",))

    assert "parallel" in result.valid_terms
    assert result.candidates[0].block["id"] == "answer"


def test_keywords_parser_accepts_array_and_object() -> None:
    """模型回复带代码块或包成对象时都能取到关键词。"""
    array = retrieval.json_payload(
        '```json\n["Multi-Head Attention", "heads"]\n```',
        "[",
        "]",
    )
    assert array == ["Multi-Head Attention", "heads"]

    wrapped = retrieval.json_payload('{"keywords": ["heads"]}', "{", "}")
    assert wrapped == {"keywords": ["heads"]}


def test_keywords_parser_falls_back_to_plain_text() -> None:
    """模型没给数组时，从整段回复里扫英文词。"""
    terms = retrieval._keywords_of("关键词是 multi-head attention，和 parallel heads。")

    assert terms[:4] == ("multi", "head", "attention", "parallel")


def test_retrieval_result_shape_is_stable() -> None:
    """结果只用传入的块，候选带命中词与分数。"""
    result = retrieve([block(id="only", text="attention")], "attention")
    assert isinstance(result, RetrievalResult)
    assert isinstance(result.candidates[0], Candidate)
    assert result.candidates[0].matched == ("attention",)
    assert result.candidates[0].score > 0
