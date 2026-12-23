"""Turn inspect_ai log files into one flat row each.

The worklog reads logs, not the evaluation harness: a log is interesting when it
carries ``metadata.melteval_*`` (written by the speech task), and every field here
comes from the log itself. A log that is unparseable or half-written returns
``None`` and is retried on the next scan.
"""

from __future__ import annotations

import fnmatch
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config

#: ``dataset_id`` / slice ids end in ``-<src>_<tgt>``, optionally with a region
#: code on either side (``zh-CN``) and a ``-dev``/``-test`` suffix.
_PAIR_RE = re.compile(r"-([a-z]{2}(?:-[A-Z]{2})?)_([a-z]{2}(?:-[A-Z]{2})?)(?:-(?:dev|test))?$")


class UnreadableLog(Exception):
    """A file under a campaign's ``logs/`` that is not valid JSON (yet); retried next scan."""


@dataclass(frozen=True)
class ScannedRun:
    """One inspect log, flattened to what the matrix and the feed need."""

    path: str
    mtime_ns: int
    size: int
    campaign: str
    model: str
    benchmark: str
    slice: str
    task: str
    src: str | None
    tgt: str | None
    status: str
    total_samples: int
    completed_samples: int
    created: str | None
    finished: str | None
    log_id: str | None
    provider: str = ""
    lang: str | None = None
    split: str | None = None
    metrics: dict[str, float] = field(default_factory=dict)
    pending: tuple[str, ...] = ()
    row_id: int | None = None


def model_family(model: str) -> str:
    """Row group in the matrix: a Hub baseline, a MELT checkpoint, or a SMURF one."""
    if model.startswith("smurf/"):
        return "smurf"
    if model.startswith("melt/hf/"):
        return "baseline"
    if model.startswith("melt/"):
        return "melt"
    return "other"


def direction_of(src: str | None, tgt: str | None) -> str | None:
    """``xen`` for X→en, ``enx`` for en→X, ``None`` otherwise (including ASR)."""
    if src and tgt:
        if tgt == "en" and src != "en":
            return "xen"
        if src == "en" and tgt != "en":
            return "enx"
    return None


def parse_pair(
    dataset_id: str | None,
    slice_id: str | None,
    task: str,
    sample_meta: dict | None,
) -> tuple[str | None, str | None]:
    """Source and target language codes for one slice.

    The per-sample metadata is the most reliable source; older logs fall back to
    the ``dataset_id`` and then the slice id. ASR has no direction.
    """
    if task in ("asr", "chunked_asr"):
        return (None, None)
    if sample_meta:
        src, tgt = sample_meta.get("src_lang"), sample_meta.get("tgt_lang")
        if src and tgt:
            return (src, tgt)
    for candidate in (dataset_id, slice_id):
        if not candidate:
            continue
        match = _PAIR_RE.search(candidate)
        if match:
            return (match.group(1), match.group(2))
    return (None, None)


#: Grouped ASR metrics the scorer writes per language: ``wer_de``, ``cer_fr``.
#: Dataset ids with hyphens (MCIF's ``wer_mcif-short-fixed-en``) do not match.
_GROUPED_ASR_RE = re.compile(r"^(?:wer|cer)_([a-z]{2})$")


def grouped_asr_language(metric: str) -> str | None:
    """The language code of a grouped ASR metric name, or ``None``."""
    match = _GROUPED_ASR_RE.match(metric)
    return match.group(1) if match else None


def grouped_asr_languages(metrics: dict[str, float]) -> tuple[str, ...]:
    """Language codes carried by a pooled ASR log's grouped metrics.

    A pooled slice such as FLEURS ASR logs one score vector with
    ``wer_<lang>``/``cer_<lang>`` per language instead of one slice per
    language. Require at least two codes so single-language ASR runs keep the
    slice's own ``lang``.
    """
    languages = {code for name in metrics if (code := grouped_asr_language(name))}
    return tuple(sorted(languages)) if len(languages) > 1 else ()


def _flatten_metrics(scores: list[dict]) -> dict[str, float]:
    """Every scorer's numeric metrics; namespaced only when two scorers collide."""
    seen: dict[str, int] = {}
    for score in scores:
        for name in (score.get("metrics") or {}):
            seen[name] = seen.get(name, 0) + 1
    out: dict[str, float] = {}
    for score in scores:
        scorer = score.get("name") or "scorer"
        for name, value in (score.get("metrics") or {}).items():
            # inspect serialises a metric as {"name": ..., "value": ...}; older
            # logs in other tools may carry a bare number.
            if isinstance(value, dict):
                value = value.get("value")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            if not math.isfinite(value):
                continue
            key = f"{scorer}.{name}" if seen.get(name, 0) > 1 else name
            out[key] = float(value)
    return out


#: Task prefixes the speech task writes into ``eval.task``; used to recover the
#: task of a log that predates the ``melteval_task`` metadata.
_TASK_PREFIXES = ("chunked_asr", "chunked_st", "audio_mcq", "audio_chat", "asr", "st")

#: The chunked (MCIF) scorers prefix the same corpus figures the matrix shows
#: with ``chunked_`` (and the official post-scorer names COMET differently).
#: Mirror those values under the canonical keys so a chunked slice lands in the
#: cell of its task instead of staying an empty column. The original keys stay.
_CHUNKED_METRIC_ALIASES = {
    "chunked_asr": {
        "chunked_wer_en": "corpus_wer_raw",
        "chunked_wer_en_extracted": "corpus_wer_extracted",
        "chunked_cer_en": "corpus_cer_raw",
    },
    "chunked_st": {
        "chunked_bleu": "corpus_bleu",
        "chunked_chrf": "corpus_chrf",
        "official_trans_comet": "comet",
    },
}

#: Bump when extraction changes shape without the source logs changing, so the
#: cache is rebuilt instead of reusing rows produced by the old scanner.
SCAN_VERSION = "3"


def _task_from_eval(task_name: str) -> str:
    for prefix in _TASK_PREFIXES:
        if task_name.startswith(f"speech-{prefix}-") or task_name == f"speech-{prefix}":
            return prefix
    return ""


def _canonical_metrics(metrics: dict[str, float], task: str) -> dict[str, float]:
    """Add a chunked log's metrics under the canonical names the matrix reads."""
    aliases = _CHUNKED_METRIC_ALIASES.get(task)
    if not aliases:
        return metrics
    out = dict(metrics)
    for source, target in aliases.items():
        if target not in out and source in out:
            out[target] = out[source]
    return out


def _path_parts(path: Path) -> tuple[str, str, str]:
    """``(campaign, benchmark, slice)`` from ``<root>/<campaign>/logs/<model>/<benchmark>/<slice>/``."""
    parts = Path(path).parts
    if "logs" in parts:
        index = parts.index("logs")
        campaign = parts[index - 1] if index >= 1 else ""
        benchmark = parts[index + 2] if len(parts) > index + 2 else ""
        slice_id = parts[index + 3] if len(parts) > index + 3 else ""
        return campaign, benchmark, slice_id
    return "", "", ""


def campaign_folder(path: Path) -> str:
    """The direct campaign folder name a log path belongs to."""
    return _path_parts(Path(path))[0]


def scan_run(path: Path) -> ScannedRun | None:
    """Read one log; ``None`` for a file that is not a speech log or not stable while read."""
    before = Path(path).stat()
    try:
        body = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UnreadableLog(str(path)) from error
    after = Path(path).stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        return None  # rewritten while reading: the next scan gets a whole one
    ev = body.get("eval")
    if not isinstance(ev, dict):
        return None
    meta = ev.get("metadata") or {}
    path_campaign, path_benchmark, path_slice = _path_parts(path)
    task = str(meta.get("melteval_task") or "") or _task_from_eval(str(ev.get("task") or ""))
    benchmark = str(meta.get("melteval_benchmark") or path_benchmark or "")
    if not benchmark or not task:
        return None

    slice_id = str(meta.get("melteval_slice") or path_slice or "")
    args = ev.get("task_args") or {}
    sample_meta = (body.get("samples") or [{}])[0].get("metadata") if body.get("samples") else None
    src, tgt = parse_pair(args.get("dataset_id"), slice_id, task, sample_meta)
    # A language only for ASR: an ST sample's `lang` is its target, which would
    # make a X->en heatmap collapse into one "en" column.
    lang = None
    if src is None and tgt is None:
        lang = str(args.get("lang") or (sample_meta or {}).get("lang") or "") or None

    results = body.get("results") or {}
    scores = results.get("scores") or []
    metrics = _canonical_metrics(_flatten_metrics(scores), task)
    if lang and grouped_asr_languages(metrics):
        # A pooled multilingual slice: the first sample's language is not the
        # run's language. Views expand the grouped metrics into one row each.
        lang = None
    got_scorers = {str(s.get("name") or "").split("/")[-1] for s in scores}
    raw_declared = meta.get("melteval_post_scorers")
    if isinstance(raw_declared, str):
        declared = raw_declared.split(",")
    elif isinstance(raw_declared, list):
        declared = raw_declared
    else:
        declared = []
    declared = [str(part).strip().split("@")[-1] for part in declared if str(part).strip()]
    pending = tuple(name for name in declared if name not in got_scorers)

    stat = after
    return ScannedRun(
        path=str(Path(path).resolve()),
        mtime_ns=stat.st_mtime_ns,
        size=stat.st_size,
        campaign=str(meta.get("melteval_campaign") or path_campaign or ""),
        model=str(meta.get("melteval_model") or ev.get("model") or "unknown"),
        benchmark=str(benchmark),
        slice=slice_id,
        task=task,
        src=src,
        tgt=tgt,
        status=str(body.get("status") or "unknown"),
        total_samples=int((ev.get("dataset") or {}).get("samples") or results.get("total_samples") or 0),
        completed_samples=int(results.get("completed_samples") or 0),
        created=ev.get("created"),
        finished=(body.get("stats") or {}).get("completed_at"),
        log_id=ev.get("eval_id"),
        provider=str(ev.get("model") or ""),
        lang=lang,
        metrics=metrics,
        pending=pending,
    )


def ignored_path(path: Path, patterns: tuple[str, ...]) -> bool:
    for pattern in patterns:
        bare = pattern.removeprefix("**/").removesuffix("/**")
        if any(fnmatch.fnmatch(part, bare) for part in path.parts):
            return True
    return False


def iter_log_paths(config: Config) -> Iterator[Path]:
    """Every candidate log under the configured campaign folders, once."""
    seen: set[Path] = set()
    for root in config.roots:
        if not root.is_dir():
            continue
        for campaign_dir in sorted(root.iterdir()):
            if not campaign_dir.is_dir():
                continue
            if not any(fnmatch.fnmatch(campaign_dir.name, pattern) for pattern in config.include):
                continue
            for path in sorted(campaign_dir.rglob("*.json")):
                if ignored_path(path, config.ignore) or path in seen:
                    continue
                seen.add(path)
                yield path
