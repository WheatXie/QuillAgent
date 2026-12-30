"""数值核验与证据套件登记。skip 是数值分类标签，不表示试验缺失。"""

import json
from collections import Counter
from functools import partial

from qa_lib import tool_signals
from qa_lib.attribution import digest, require
from qa_lib.case_projection import Adapter, Gap, Group, Row
from qa_lib.evidence_annotation import annotation
from qa_lib.evidence_checks import fields, registered, trial
from qa_lib.evidence_reproduction import reproduction
from qa_lib.evidence_team import contrast

_NUMERIC = {
    "numeric-check": (66, "521ca390b70d9cec2079e8054e7251f5a19605d341b249018319cd1a39473d43"),
    "numeric-challenge": (36, "2aba9c282826ed7e1ed696eabdaafbc18d71cffdcc1ef43418f0b0fdf29f699f"),
}
_MODES = ("digits_in_citations", "units_in_retrieval", "units_in_citations", "units_local")
_LABELS = ("skip", "review", "match")


def _ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def _mode(gold: dict[str, str], predictions: Row, mode: str, score: Row) -> list[Row]:
    rows = []
    errors: dict[str, list[str]] = {"false_review": [], "missed_review": [], "match_skip_mixup": []}
    for task, target in gold.items():
        actual = predictions[task][mode]
        require(actual in _LABELS)
        rows.append(trial(task, actual == target, "numeric", [task, mode, target, actual]))
        if actual != target:
            if mode == "units_local":
                rows[-1]["measurements"] = {
                    "expected_label": _LABELS.index(target),
                    "actual_label": _LABELS.index(actual),
                }
            key = (
                "false_review"
                if actual == "review"
                else "missed_review"
                if target == "review"
                else "match_skip_mixup"
            )
            errors[key].append(task)
    fp, fn = len(errors["false_review"]), len(errors["missed_review"])
    tp = list(gold.values()).count("review") - fn
    correct = len(rows) - sum(map(len, errors.values()))
    require(
        digest(score)
        == digest(
            {
                "correct": correct,
                "accuracy": _ratio(correct, len(rows)),
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "review_precision": _ratio(tp, tp + fp),
                "review_recall": _ratio(tp, tp + fn),
                "errors": errors,
            }
        )
    )
    return rows


def _numeric(name: str, data: Row) -> list[Group]:
    n, sha = _NUMERIC[name]
    specs = json.loads(registered(f"eval/datasets/{name}.v1.json", sha))
    gold = {s["id"]: s["expected"] for s in specs}
    if "predictions" not in data:
        raise Gap("aggregate_only")
    fields(data, "cases labels values scores predictions")
    require(type(data["cases"]) is int and data["cases"] == len(gold) == n)
    require(digest(data["labels"]) == digest(Counter(gold.values())))
    values = data["values"]
    fields(values, "checked retrieved cited_anywhere cited_locally")
    require(all(type(x) is int for x in values.values()))
    require(
        values["checked"]
        >= values["retrieved"]
        >= values["cited_anywhere"]
        >= values["cited_locally"]
        >= 0
    )
    predictions = data["predictions"]
    require(gold.keys() == predictions.keys() and data["scores"].keys() == set(_MODES))
    require(all(p.keys() == set(_MODES) for p in predictions.values()))
    return [
        Group(
            name + ".v1",
            sha,
            "v1",
            mode,
            "synthetic",
            dict.fromkeys(gold, 1),
            _mode(gold, predictions, mode, data["scores"][mode]),
        )
        for mode in _MODES
    ]


_SNAPSHOT = "e84c693d54b46651e7ef0ae07456458bc71aa244a270eb088a3cff90dc4c0830"
_PROBES = "e25de91c331e6878f97f726a4f33a2a6945487cec6e97a610ba17ddc42b32b14"


def _replay(data: Row) -> list[Group]:
    fields(data, "snapshot synthetic_controls probes_sha256 ungraded_history")
    if data["snapshot"] != _SNAPSHOT or data["probes_sha256"] != _PROBES:
        raise Gap("fingerprint_mismatch")
    require(digest(data["ungraded_history"]) == digest([10, 8, 6]))
    keys = [
        "q11/E2",
        "q11/E2",
        "q11/E32",
        "q12/E4",
        "q12/E5",
        "q14/E1",
        "q14/E1",
        "q14/E4",
        "q14/E11",
        "q23/E14",
        "q23/E14",
    ]
    labels = [
        "match",
        "review",
        "match",
        "match",
        "match",
        "match",
        "review",
        "match",
        "match",
        "skip",
        "review",
    ]
    tasks = {}
    rows = []
    controls = {}
    for i, (key, target, item) in enumerate(
        zip(keys, labels, data["synthetic_controls"], strict=True), 1
    ):
        fields(item, "id expected actual values" + (" audit" if "audit" in item else ""))
        task = f"probe-{i:02d}-" + key.replace("/", ".")
        tasks[task] = 1
        if target == "review":
            controls[task] = "numeric_mismatch"
        require(item["id"] == key and item["expected"] == target and item["actual"] in _LABELS)
        n = item["values"]
        require(type(n) is int and n >= 0 and (n == 0) == (item["actual"] == "skip"))
        base = {k: item[k] for k in ("id", "expected", "actual", "values")}
        row = trial(task, target == item["actual"], "numeric", base)
        if "audit" in item:
            fields(item["audit"], "probe matched missing")
            m = item["audit"] | {"checked": n}
            tool_signals.check("numeric-replay", "probes", task, row["status"], m)
            row["measurements"] = m
        rows.append(row)
    return [
        Group(
            "numeric-replay.v1",
            digest([_SNAPSHOT, _PROBES]),
            "v1",
            "probes",
            "synthetic",
            tasks,
            rows,
            controls,
        )
    ]


ADAPTERS: dict[str, Adapter] = {
    name: Adapter(partial(_numeric, name), n * 4, "synthetic") for name, (n, _) in _NUMERIC.items()
} | {
    "reproduction": Adapter(reproduction, 7, "local_execution"),
    "team-contrast": Adapter(contrast, 60, "synthetic"),
    "numeric-replay": Adapter(_replay, 11, "synthetic"),
    "annotation": Adapter(annotation, 128, "synthetic"),
    "annotation-papers": Adapter(partial(annotation, papers=True), 1280, "local_execution"),
}
