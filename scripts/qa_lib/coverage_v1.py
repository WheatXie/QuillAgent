"""离线预期 v1。独立登记，禁止按待验包刷新。新增版本另行登记。

题次取 #44–48 锁定投影计划和 #68 脚本协议。登记时对照独立小包
747547a、89387b5、da610cd、f0fee07、f689f3c、db5fe88 的身份与分母。
同一题次计划跨策略复用。指纹为 qa_lib.attribution.digest(sorted(...))，
每项依次为题号、尝试号、论文组、原负控标签、跳过原因和排序后的测量键。
不含判分、失败分类、运行编号或测量值。
"""

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain, product

from qa_lib.attribution import Row

FROZEN = "frozen_replay"
LOCAL = "local_execution"
SCRIPT = "synthetic"

_BENCHMARK = "0dfe0cab6355559f12ba4007113793b50429bb2ad57115ceeca8e771ddedc0d1"
_BLIND = "60984450b9135a440e7bf774ce16461f5786eb9a038a56144a7d9a1c5c0c095f"
_DATA = {
    "agent-reliability-v1": _BENCHMARK,
    "state-trials.v1": "9ba7bd3b3d2fee15614959a298988bb7b0ddd052dc12dffff222f861c3a942b3",
    "annotation.v1": "cefd026aa102286f3fe83f5e76486672e8b3c014d46a6fe145393e8b55b96a67",
    "annotation-papers.v1": "15436f522c5f750c035a6de008ddca8deb7954e8f814cfadb425380accf87b33",
    "chunking.v1": "d0b121a2c4f4acd8734c4e329252c98bd11569eb09ea3316345921a77bdf6cb7",
    "compression.holdout.v2": _BENCHMARK,
    "revision.v1": "f8696196ade2b3813205fb7ccce1daba9fd38dabcd4f6a76a632cf3be2e0d265",
    "edit.v1": _BENCHMARK,
    "industry-v1": "b22f8ec6391660fbe809efce48705a514981a8d21236b3335ba6a07d2d277d61",
    "memory.dev_104.v1": "fc9957abd1cbb390b1bf88170379b9f0d47859680760e1433f483ccf8ed997d7",
    "memory.blind_40.v1": _BLIND,
    "memory.blind_40.v1.returned": _BLIND,
    "memory.blind_40.v1.fallback": _BLIND,
    "memory.check.v1": "5cca8e0b1eaaa0d83f3c8a889a1b00270075132eacf3eac4ab1269f24d00e7d6",
    "numeric-challenge.v1": "2aba9c282826ed7e1ed696eabdaafbc18d71cffdcc1ef43418f0b0fdf29f699f",
    "numeric-check.v1": "521ca390b70d9cec2079e8054e7251f5a19605d341b249018319cd1a39473d43",
    "numeric-replay.v1": "e37178146e5571789027c37d1b6c4c59716377b9e07ca9c94012fc2847fef14d",
    "passages.v2": _BENCHMARK,
    "qasper-dev-v0.3": "2ae7ee62a65b1c4225791c70de80c2aad4e8998cf1fd4f09a53103db4f21af93",
    "rag-scifact-v1.confirmation": "a9dca0ebd4f8e55d49b3cf32a8389acd76dfcb37251edaee30a1bfc0ce96bb65",
    "rag-scifact-v1.selection": "bae8846855242e8701be0d37a8729e97c931e786fc916690c7fadd7142abb101",
    "rag-transfer-v1": "d569ad3a14313d8bea7809a1bf30df96795e85d22901638bcfa5ccbcaad9c86f",
    "rank.v2": _BENCHMARK,
    "reproduction.v1": "334360cd74e19d166731a6cf10489e532111031a89bece28d7a9e40b0c2d87e0",
    "research-goal.v1": "89916f4bf6b08b9d744ffdbaad7ddc63f3dfd8e54bcfd7ddf5076d5dcaf4bddd",
    "search.v1": _BENCHMARK,
    "team-contrast.v1": "852ff1a35916ed69aec06d44509267481f2befe27981be64153ed397efdabbf6",
}


@dataclass(frozen=True)
class _Plan:
    sha: str
    unique: int
    trials: int | None = None
    controls: int = 0
    excluded: int = 0
    missing: int = 0
    unknown: int = 0
    measured: int = 0

    def fields(self) -> Row:
        total = self.trials or self.unique
        return {
            "plan_sha256": self.sha,
            "unique_cases": self.unique,
            "total_trials": total,
            "eligible": total - self.excluded - self.missing - self.unknown - self.measured,
            "negative_controls": self.controls,
            "human_review": 0,
            "excluded": self.excluded,
            "missing_result": self.missing,
            "unknown_judgment": self.unknown,
            "measurement_only": self.measured,
        }


_PLANS = {
    "reliability": _Plan(
        "bb3d9fea8af167252f177c720ac9a4d04296427d2c9c7944c4121f70326822a6", 8, trials=24, controls=6
    ),
    "state": _Plan(
        "243ff816bb51b2f9bb075b17a33dd410a748176a004ecb00cb8ec9b108a341ed", 15, controls=4
    ),
    "rotation": _Plan(
        "78419cc8e4755d53d27460634a219ba415cff56799c165ec86da1af6293c7c77",
        32,
        trials=128,
        controls=68,
    ),
    "lines": _Plan("a465fffc83894a49c627d405a367a44c444433cb2e8d81655bf8d1950fb2c9cc", 1152),
    "chunking": _Plan(
        "66bf76bfcf36d7b358c6e7d76cc2a62edb0705b60d2d7eb7c7bab2a83628d79b", 10, unknown=1
    ),
    "compression": _Plan(
        "4cc0efb0fe0433d261cea84bb69ad4254cf79b123e4dfdba847d924c56f9a4ec", 14, measured=3
    ),
    "revision": _Plan("e84db75322000681df112694be91656a3b4c3b5fe34f2c0838e5ae0b4d035b21", 20),
    "init": _Plan(
        "f8eddc39c462c095024d667d5a7cc3ee53da83a204ecd9e3cc21dcbd7de94593", 9, measured=9
    ),
    "patch": _Plan(
        "152ea5fe67459eadc70b171021b817e11e0863f718111ef2f2611fc131541464", 144, measured=144
    ),
    "rebuild": _Plan(
        "afa37753848200179e926cfd557ec7cdd7de69b727cfe40ba802367596935948", 36, measured=36
    ),
    "edits": _Plan("1ea3e70d59829b809a59b49825915e72cf3733e9955444a6a9558f77af7e90ee", 144),
    "removed": _Plan(
        "eea2d8b15a2e678c8d8765d51375016b508d701676ccc68144316ac750aff0f8", 72, controls=72
    ),
    "fuzzy": _Plan(
        "6c1eace1a524544321cbf871ccd5ad0e581fe7ee91088d5ca57fa2eec70f0923", 72, unknown=72
    ),
    "natural": _Plan("8261dcde93c5781e68651e7aba61b1f36ee090f2d35c4d24f4ac9c3e35d3f92c", 226),
    "natural_index": _Plan(
        "fca2506c25e3dc97693c754eb49d9163b57f83e26bcdc28cd65f4f0e0324893d", 226, measured=226
    ),
    "strict": _Plan(
        "6637768f9c3a39fb832fef42838b4e11142ba6b2c9fca7bed9783385b86e3d72", 128, controls=16
    ),
    "original": _Plan("780f2bb06106a7bf8c093261a9f68f6fae72dc45415381eabbcd73effc55ff2d", 112),
    "paired": _Plan("b800e3ea77aea7ccef1f54194f38ed7fb244d1bd6e421bc21525c8871b4eda0a", 32),
    "dev104": _Plan(
        "e1b48c944841d5dba998963285a0d36de0dc99663bda59d38e52180c21eb8599", 104, controls=34
    ),
    "blind40": _Plan(
        "84116865a48bbec594336c7262ed437d774bfb07cebcc4af82fb41dc7ac86f9e", 40, controls=15
    ),
    "returned": _Plan(
        "94f345606f7094577f33f17a7bf1ff773df067f09bb2f786037e526cfba77850",
        40,
        controls=15,
        excluded=5,
    ),
    "model": _Plan(
        "ebe53482d13cc62809df63afc88227907875b032c916941e905b8adc32e36d7a",
        40,
        controls=15,
        missing=5,
    ),
    "fallback": _Plan(
        "5671d1cece660fe5d62b8055a95d5be881e9db086d73a0f032eb1b5ed73cd9c7",
        40,
        controls=15,
        excluded=35,
    ),
    "check": _Plan(
        "b39902b7275777cd14f938547be83ebd018e73a7c155589f3a4be0e2b071d51e", 20, controls=4
    ),
    "numeric_challenge": _Plan(
        "766c9c5a0019a823106e76d142ea38f60a6ac1c19c3da6a143afd4c960167e29", 36
    ),
    "numeric_check": _Plan("22b79c45e061031851716083cbd352e70fde56e7b09470e0900dbc23764617f7", 66),
    "probes": _Plan(
        "b56768acb9f87473f8ac7c29c59b0656f6526d6762a771cf5933a1fc472d2bdf", 11, controls=3
    ),
    "passages": _Plan("4c21dc1438f2720f23d98a0698e7cfbfc45f9feab8d4b10d0255be3064f98b76", 51),
    "formula": _Plan("f9f251569ebec29603cb1c7ea309ba42fb9c773af40341ebe1fdffe2b7e4f37f", 3),
    "qasper": _Plan(
        "bfa23271b85d584662cabf1383a3dc102a089f8d62eed32014001039e8bab90a", 1005, excluded=117
    ),
    "confirmation": _Plan("602656cbf82c8b560539ea3c2bb6a3d501104f3eb1285323cb7184f2af787ec3", 300),
    "selection": _Plan("205050422d803f787c70d2cfc1bbeca84fe7569a6e5d7e0be067b0ec1f88a43d", 809),
    "D16": _Plan("3a460cbdccf853ba90d7477db87bfac06d189e5a3c5307d624bc7b6210ca8d30", 16),
    "H32": _Plan("9a9be07889f9e472325724fca85c3901855ad851c88d70b4dca0ac04471c430b", 32),
    "dev": _Plan("42287f9293fe40f47cae3872669e14693626bd36cabe6d6c22876ca142475eeb", 10, unknown=1),
    "holdout": _Plan(
        "0e4165edf095c5021df2c638dd5f961dcee71db7caa3c9bdc24af2166b8b715e", 14, unknown=3
    ),
    "docker": _Plan(
        "712280c168f28d784cc66a668f826e22b6b402383d5a3f65155abcf0fe273df5", 2, trials=3
    ),
    "unscaled_control": _Plan(
        "f1530477c06e7778cbc1a1bd8b9044e2a08d78cfe4cdc5dbb893c1040d031a85", 1, controls=1
    ),
    "wrong_fingerprint": _Plan(
        "fcf10c4dc063ea84171a7f65d8767dcdd3a8a66720c17cdd91e401ba3c56e66e", 1, controls=1
    ),
    "changed_file": _Plan(
        "92025983ecef2dd3bd3c6ca487b3a68a745449e89f20689b8d9be2e8ded7d2ac", 1, controls=1
    ),
    "repeat_old_revision": _Plan(
        "828cd62bb607990f2e1ddf23882fd29d66de320ad524dea1c2129cff1e368ac0", 1, controls=1
    ),
    "goal": _Plan(
        "7f77c219ad3afbab742a64dae52ec8b31803d0b48230051370bca56761c73e95", 8, controls=3
    ),
    "search": _Plan(
        "8ad7d0e1263e0bf8b5aade8d830bfdd73ac7031a215a87247572d2db6b937a53",
        22,
        trials=66,
        measured=66,
    ),
    "team": _Plan(
        "8836801a024987afdfcc7ebefc909b919d4cf8f46b6f159427ce3ec7e5e5dfe9", 15, controls=3
    ),
}


@dataclass(frozen=True)
class _Group:
    suite: str
    dataset: str
    plan: str
    variants: str
    version: str = "v1"
    source: str = LOCAL
    scope: str = "offline"
    key: str | None = None
    grader: str = LOCAL

    def expand(self) -> Iterator[Row]:
        lock = self.dataset + "." + self.scope if self.dataset == "rag-scifact-v1" else self.dataset
        for variant in self.variants.split():
            yield _PLANS[self.plan].fields() | {
                "dataset": self.dataset,
                "dataset_sha256": _DATA[lock],
                "variant": variant,
                "version": self.version,
                "scope": self.scope,
                "source": self.source,
                "grading_source": self.grader,
                "comparability_key": self.key or self.dataset,
            }


_CANDIDATES = ("bm25", "vector", "rrf", "rrf_rerank")


def _evidence() -> Iterator[_Group]:
    yield _Group(
        "research-goal",
        "research-goal.v1",
        "goal",
        "scripted.v1",
        "research.v1",
        SCRIPT,
        "development",
        "note.v1",
    )
    yield _Group("agent-state", "state-trials.v1", "state", "scripted.v1", source=SCRIPT)
    yield _Group(
        "qasper-evidence",
        "qasper-dev-v0.3",
        "qasper",
        "body section_context",
        "0.3.0",
        FROZEN,
        key="qasper-evidence-v1-dev1005-bm25-top5",
    )
    for suite in ("annotation", "annotation-papers"):
        yield _Group(suite, "annotation.v1", "rotation", "rotation", source=SCRIPT)
    yield _Group("annotation-papers", "annotation-papers.v1", "lines", "line")
    for suite in ("numeric-check", "numeric-challenge"):
        yield _Group(
            suite,
            suite + ".v1",
            suite.replace("-", "_"),
            "digits_in_citations units_in_retrieval units_in_citations units_local",
            source=SCRIPT,
        )
    yield _Group("numeric-replay", "numeric-replay.v1", "probes", "probes", source=SCRIPT)
    yield _Group(
        "team-contrast", "team-contrast.v1", "team", "one3 wide6 pooled team", source=SCRIPT
    )
    for branch in (
        "docker",
        "unscaled_control",
        "wrong_fingerprint",
        "changed_file",
        "repeat_old_revision",
    ):
        yield _Group("reproduction", "reproduction.v1", branch, branch)


def _memory() -> Iterator[_Group]:
    yield _Group(
        "memory-check", "memory.check.v1", "check", "last_five lexical memory", "workspace"
    )
    blind = "memory.blind_40.v1"
    for dataset, plan, suite in (
        ("memory.dev_104.v1", "dev104", "memory-arena"),
        (blind, "blind40", "memory-arena-blind"),
        (blind + ".returned", "returned", "memory-arena-blind"),
    ):
        if plan != "returned":
            for policy in ("naive_last_five", "c4ae3db", "208dbaa"):
                yield _Group("memory-paired", dataset, plan, policy, policy)
        yield _Group(suite, dataset, plan, "last_five lexical bm25 memory", "workspace")
        yield _Group(suite, dataset, plan, "previous", "99b4a65", FROZEN)
        yield _Group(suite, dataset, plan, "semantic", "scores.v1", FROZEN)
        yield _Group(suite, dataset, plan, "agree gated_semantic", "workspace.scores.v1")
    yield _Group(
        "memory-arena-blind", blind + ".returned", "model", "llm_or_local", "choice.v1", FROZEN
    )
    yield _Group("memory-arena-blind", blind + ".fallback", "fallback", "llm_or_local", "workspace")
    comp = "compression.holdout.v2"
    yield _Group(
        "compression",
        comp,
        "compression",
        "raw prefix ends previous duplicates current",
        "workspace",
    )
    yield _Group("compression-paired", comp, "compression", "raw", "baseline", FROZEN)
    yield _Group("compression-paired", comp, "compression", "c4ae3db", "c4ae3db", FROZEN)
    yield _Group(
        "compression-paired",
        comp,
        "compression",
        "208dbaa_compress_default 208dbaa_default 208dbaa_compress_deep 208dbaa_deep",
        "208dbaa",
        FROZEN,
    )


def _frozen() -> Iterator[_Group]:
    for commit in ("c4ae3db", "208dbaa"):
        yield _Group(
            "agent-reliability",
            "agent-reliability-v1",
            "reliability",
            f"reliability.{commit}",
            commit,
            FROZEN,
            "eight-by-three",
            "locator-or-abstain.v1",
        )
    systems = ("bm25", "dense", "equal_rrf", "rrf", "convex")
    for system in systems:
        yield _Group(
            "rag-scifact",
            "rag-scifact-v1",
            "confirmation",
            f"scifact.{system}",
            "v1",
            FROZEN,
            "confirmation",
            "complete.at10",
        )
        for split, mode in product(
            ("D16", "H32"), ("full", "prefix", "query", "center", "semantic")
        ):
            posthoc = mode in {"center", "semantic"}
            if posthoc and system not in {"rrf", "convex"}:
                continue
            scope = split + (".posthoc" if posthoc else ".original")
            key = "intact.top5.window900.overlap220." + ("full" if mode == "full" else "clip450")
            yield _Group(
                "rag-transfer",
                "rag-transfer-v1",
                split,
                f"{split}.{system}.{mode}",
                "v1",
                FROZEN,
                scope,
                key,
            )
    for i in range(1, 10):
        yield _Group(
            "rag-scifact",
            "rag-scifact-v1",
            "selection",
            f"scifact.selection.bm25_0.{i}",
            "v1",
            FROZEN,
            "selection",
            "complete.at10",
        )
    yield _Group(
        "industry",
        "industry-v1",
        "strict",
        "industry.strict",
        "ed1973b",
        FROZEN,
        "abstracts",
        "strict.or.abstain",
        FROZEN,
    )

    for system, split in product(_CANDIDATES, ("original", "paired", "rewrite")):
        original = split == "original"
        yield _Group(
            "industry",
            "industry-v1",
            "original" if original else "paired",
            f"industry.{split}.{system}",
            "ed1973b",
            FROZEN,
            "positive.112" if original else "positive.32",
            "complete.at3",
        )


def _performance() -> Iterator[_Group]:
    for system, split, budget, policy in product(
        _CANDIDATES,
        ("dev", "holdout"),
        (1500, 1800, 2400),
        ("prefix", "child", "mixed", "skip", "current"),
    ):
        yield _Group(
            "rank-replay",
            "rank.v2",
            split,
            f"{system}.{split}.{budget}.{policy}",
            "candidates.c6e515e1",
            FROZEN,
        )
    yield _Group("chunking", "chunking.v1", "chunking", "A B C", "workspace")
    yield _Group("chunking", "chunking.v1", "chunking", "D", "workspace.parent1000")
    yield _Group(
        "passages", "passages.v2", "passages", "old first any_window together", "workspace"
    )
    yield _Group("passages", "passages.v2", "formula", "formula", "workspace")
    yield _Group("search-bench", "search.v1", "search", "bm25", "workspace")
    yield _Group("edit-bench", "revision.v1", "revision", "literal keywords", "workspace")
    yield _Group(
        "edit-bench",
        "revision.v1",
        "revision",
        "old_vectors new_vectors",
        "scores.02e8bd95",
        FROZEN,
    )
    for mode in ("init", "patch", "rebuild", "natural", "natural_index"):
        yield _Group("edit-bench", "edit.v1", mode, mode, "workspace")
    yield _Group("edit-bench", "edit.v1", "edits", "direct index bm25", "workspace")
    yield _Group("edit-bench", "edit.v1", "removed", "direct_miss index_miss", "workspace")
    yield _Group("edit-bench", "edit.v1", "fuzzy", "bm25_miss", "workspace")


def expected_groups() -> dict[str, list[Row]]:
    """按每个策略的实际执行来源分组，显式保留混合套件中的冻结组。"""
    result: dict[str, list[Row]] = {}
    for group in chain(_evidence(), _memory(), _frozen(), _performance()):
        result.setdefault(group.suite, []).extend(group.expand())
    return result
