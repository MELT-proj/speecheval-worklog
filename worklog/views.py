"""Aggregation from winning log rows to the payload the page reads.

The matrix is one column per configured family and one cell per
``(model, family)``: the aggregate of the per-slice values, labelled with how
many slices went into it. A cell knows the difference between "not run",
"scored but the post-scorer has not run" and "partially scored".
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from .config import Config, Family
from .scanner import ScannedRun, direction_of, grouped_asr_language, grouped_asr_languages, model_family

_STEP_RE = re.compile(r"^(?P<base>.+)-step-(?P<step>\d+)$")


def checkpoint_of(model: str) -> tuple[str, int | None]:
    """The base name and numeric step of ``<base>-step-<n>``; ``None`` without a step."""
    match = _STEP_RE.match(model)
    if match is None:
        return model, None
    return match.group("base"), int(match.group("step"))


_GROUP_RANK = {"baseline": 0, "melt": 1, "smurf": 2, "other": 3}


def _model_sort_key(model: str, group: str) -> tuple:
    """Group, base checkpoint, numeric step, then name; steps ascend."""
    base, step = checkpoint_of(model)
    return (_GROUP_RANK.get(group, 3), base, -1 if step is None else step, model)


def checkpoint_flags(models: Sequence[str], groups: dict[str, str]) -> dict[str, dict]:
    """Per-model base, step and whether it is the highest step of its group.

    Models without a step are always latest; a baseline that happens to carry a
    step suffix cannot displace a MELT or SMURF checkpoint, because the group is
    part of the key.
    """
    parsed = {model: checkpoint_of(model) for model in models}
    highest: dict[tuple[str, str], int] = {}
    for model, (base, step) in parsed.items():
        if step is None:
            continue
        key = (groups.get(model, "other"), base)
        highest[key] = max(highest.get(key, step), step)
    return {
        model: {
            "base": base,
            "step": step,
            "latest": step is None or step == highest[(groups.get(model, "other"), base)],
        }
        for model, (base, step) in parsed.items()
    }


def _task_key(task: str) -> str:
    return task.removeprefix("chunked_")


#: Corpus metrics a pooled ASR log writes once over all languages; per-language
#: rows get their own values from the grouped ``wer_<lang>``/``cer_<lang>`` keys.
_POOLED_ASR_METRICS = frozenset({
    "corpus_wer_raw",
    "corpus_wer_extracted",
    "corpus_cer",
    "corpus_cer_extracted",
    "corpus_cer_raw",
    "preamble_rate",
})


def expand_grouped_languages(run: ScannedRun) -> list[ScannedRun]:
    """Split a pooled multilingual ASR run into one run per language.

    ``fleurs24-asr-test`` is one pooled slice whose scorer logs grouped
    ``wer_<lang>``/``cer_<lang>`` metrics. The matrix, language heatmap,
    filters and trends all work on one row per language, so expand the grouped
    metrics here; the stored log row and its ``row_id`` stay untouched and
    every language still points at the same inspectable log.
    """
    if _task_key(run.task) != "asr":
        return [run]
    languages = grouped_asr_languages(run.metrics)
    if not languages:
        return [run]
    base = {
        name: value
        for name, value in run.metrics.items()
        if grouped_asr_language(name) is None and name not in _POOLED_ASR_METRICS
    }
    expanded: list[ScannedRun] = []
    for language in languages:
        metrics = dict(base)
        for kind in ("wer", "cer"):
            value = run.metrics.get(f"{kind}_{language}")
            if value is not None:
                metrics[f"{kind}_{language}"] = value
        if (wer := run.metrics.get(f"wer_{language}")) is not None:
            metrics["corpus_wer_raw"] = wer
        if (cer := run.metrics.get(f"cer_{language}")) is not None:
            metrics["corpus_cer"] = cer
            metrics["corpus_cer_raw"] = cer
        expanded.append(
            replace(run, lang=language, slice=f"{run.slice}-{language}", metrics=metrics)
        )
    return expanded


def match_family(
    families: Sequence[Family],
    benchmark: str,
    task: str,
    direction: str | None,
    split: str | None = "validation",
) -> Family | None:
    """The configured column a slice belongs to, or ``None`` if unclassified.

    A validation view matches ``family.benchmarks``, the test view matches
    ``family.test_benchmarks``, so one benchmark id belongs to exactly one view.
    ``split=None`` matches the union, used when a run carries an explicit
    resolved split override.
    """
    for family in families:
        if split == "test":
            ids = family.test_benchmarks
        elif split == "validation":
            ids = family.benchmarks
        else:
            ids = family.benchmarks + family.test_benchmarks
        if family.task != _task_key(task) or benchmark not in ids:
            continue
        if family.direction is None or family.direction == direction:
            return family
    return None


def family_of(config: Config, run: ScannedRun, split: str | None = "validation") -> Family | None:
    return match_family(config.families, run.benchmark, run.task, direction_of(run.src, run.tgt), split)


def family_for_run(config: Config, run: ScannedRun, split: str) -> Family | None:
    """Family matching for one run; resolved splits search both split id lists."""
    return family_of(config, run, None if run.split is not None else split)


def aggregate(values: Sequence[tuple[float, int]], kind: str) -> float | None:
    """One number for a list of ``(value, samples)``: macro mean, or sample-weighted."""
    if not values:
        return None
    if kind == "weighted":
        weights = [(value, samples) for value, samples in values if samples > 0]
        total = sum(samples for _, samples in weights)
        return sum(value * samples for value, samples in weights) / total if total else None
    return sum(value for value, _ in values) / len(values)


def _slice_row(config: Config, run: ScannedRun, split: str = "validation") -> dict:
    family = family_for_run(config, run, split)
    return {
        "id": f"{run.model}|{run.benchmark}|{run.slice}",
        "run_id": run.row_id,
        "campaign": run.campaign,
        "model": run.model,
        "benchmark": run.benchmark,
        "slice": run.slice,
        "family": family.name if family else "unclassified",
        "task": _task_key(run.task),
        "src": run.src,
        "tgt": run.tgt,
        "direction": direction_of(run.src, run.tgt),
        "lang": run.lang,
        "status": run.status,
        "samples": run.total_samples,
        "completed": run.completed_samples,
        "created": run.created,
        "finished": run.finished,
        "metrics": dict(sorted(run.metrics.items())),
        "pending": list(run.pending),
        "path": run.path,
    }


def _family_metric(config: Config, default: str, rows: Sequence[ScannedRun]) -> str:
    """The metric a family's cells use when the table has no explicit choice.

    The task headline wins whenever the family reports it (ST is MetricX); a
    family that never ran that scorer falls back to the first configured metric
    it does report, so a benchmark is not silently reduced to an empty column.
    """
    def has(name: str) -> bool:
        return any(isinstance(row.metrics.get(name), (int, float)) for row in rows)

    if has(default):
        return default
    for name in config.metrics:
        if name != default and has(name):
            return name
    return default


def _family_info(family: Family, rows: Sequence[ScannedRun], split: str) -> dict:
    """What a column actually covers: configured benchmark ids plus observed slices.

    The header shows the friendly family name; this is the tooltip's payload,
    so a name like "MCIF ST" still reveals the real ``mcif-chunked-st``
    benchmark and the slices (``chunked_st-mcif-short-mixed-de``) behind it.
    """
    configured = family.test_benchmarks if split == "test" else family.benchmarks
    return {
        "benchmarks": sorted(set(configured) | {row.benchmark for row in rows}),
        "slices": sorted({row.slice for row in rows}),
    }


def _cell(
    model: str, family: Family, rows: Sequence[ScannedRun], metric: str, kind: str
) -> dict:
    values = [
        (row.metrics[metric], row.total_samples)
        for row in rows
        if isinstance(row.metrics.get(metric), (int, float))
    ]
    pending = sum(1 for row in rows if row.pending)
    total = len(rows)
    if not values:
        status = "pending" if pending and total else "empty"
    elif len(values) < total:
        status = "partial"
    else:
        status = "ok"
    return {
        "model": model,
        "family": family.name,
        "metric": metric,
        "value": aggregate(values, kind) if values else None,
        "n": len(values),
        "total": total,
        "status": status,
    }


def build_snapshot(
    config: Config,
    runs: Sequence[ScannedRun],
    feed: Sequence[ScannedRun],
    version: str,
    now: str,
    failed: int | None = None,
    warnings: int = 0,
    split: str = "validation",
    campaigns: Sequence[str] | None = None,
) -> dict:
    """The whole view payload: slices, server-side matrix, filters, KPIs and feed."""
    runs = [part for run in runs for part in expand_grouped_languages(run)]
    slices = [_slice_row(config, run, split) for run in runs]
    all_campaigns = (
        sorted(set(campaigns))
        if campaigns is not None
        else sorted({row["campaign"] for row in slices})
    )
    providers = {run.model: (run.provider or run.model) for run in runs}
    model_groups = {model: model_family(provider) for model, provider in providers.items()}
    models = sorted(providers, key=lambda model: _model_sort_key(model, model_groups[model]))
    slices_by_family: dict[str, list[ScannedRun]] = {}
    for run in runs:
        family = family_for_run(config, run, split)
        if family is not None:
            slices_by_family.setdefault(family.name, []).append(run)

    matrix: dict[str, dict] = {}
    for task in sorted({family.task for family in config.families}):
        rule_name = config.headline.get(task)
        rule = config.metrics.get(rule_name) if rule_name else None
        if not rule or not rule_name:
            continue
        families = [family for family in config.families if family.task == task]
        family_metrics = {
            family.name: _family_metric(config, rule_name, slices_by_family.get(family.name, []))
            for family in families
        }
        cells = [
            _cell(
                model,
                family,
                [r for r in slices_by_family.get(family.name, []) if r.model == model],
                family_metrics[family.name],
                config.aggregate,
            )
            for family in families
            for model in models
        ]
        matrix[task] = {
            "metric": rule_name,
            "label": rule.label,
            "lower": rule.lower,
            "family_metrics": family_metrics,
            "family_info": {
                family.name: _family_info(family, slices_by_family.get(family.name, []), split)
                for family in families
            },
            "metrics": [
                {"name": name, "label": metric.label, "lower": metric.lower}
                for name, metric in config.metrics.items()
            ],
            "cells": cells,
        }

    languages = sorted({lang for row in slices for lang in (row["lang"], row["src"], row["tgt"]) if lang})
    return {
        "version": version,
        "generated_at": now,
        "split": split,
        "aggregate": config.aggregate,
        "kpis": {
            "models": len(models),
            "families": len(config.families),
            "slices": len(slices),
            "pending": sum(1 for row in slices if row["pending"]),
            "failed": failed if failed is not None else sum(1 for row in feed if row.status == "error"),
            "warnings": warnings,
        },
        "filters": {
            "campaigns": all_campaigns,
            "models": models,
            "families": [family.name for family in config.families],
            "languages": languages,
        },
        "model_families": model_groups,
        "checkpoints": checkpoint_flags(models, model_groups),
        "slices": slices,
        "matrix": matrix,
        "runs": [
            {
                "id": row.row_id or 0,
                "campaign": row.campaign,
                "model": row.model,
                "benchmark": row.benchmark,
                "slice": row.slice,
                "status": row.status,
                "created": row.created,
                "finished": row.finished,
                "path": row.path,
            }
            for row in feed
        ],
    }
