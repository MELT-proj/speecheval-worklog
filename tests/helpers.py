"""Builders for inspect-like logs and in-memory run rows used across the tests."""

from __future__ import annotations

import json
from pathlib import Path

from worklog.scanner import ScannedRun


def make_log(
    tmp_path,
    *,
    campaign="speechval-canary",
    model="canary-1b-v2",
    eval_model="melt/hf/canary",
    benchmark="fleurs24-st-xen-dev",
    slice_id="st-fleurs-de_en",
    task="st",
    status="success",
    metrics=None,
    post_scorers=(),
    dataset_id="fleurs-de_en",
    lang=None,
    src="de",
    tgt="en",
    samples=10,
    completed=10,
    created="2026-11-12T10:00:00+00:00",
    finished="2026-11-12T10:05:00+00:00",
    legacy=False,
    extra_scorers=(),
    base=None,
) -> Path:
    """Write a minimal inspect-like log and return its absolute path."""
    if metrics is None:
        metrics = {"corpus_bleu": 24.5}
    meta = {
        "melteval_model": model,
        "melteval_benchmark": benchmark,
        "melteval_slice": slice_id,
        "melteval_task": task,
        "melteval_campaign": campaign,
        "melteval_post_scorers": list(post_scorers) if isinstance(post_scorers, list) else ",".join(post_scorers),
    }
    ev = {
        "eval_id": slice_id,
        "created": created,
        "task": f"speech-{task}-{slice_id}",
        "task_args": {"dataset_id": dataset_id, "lang": lang},
        "dataset": {"name": benchmark, "location": "/nowhere", "samples": samples, "sample_ids": []},
        "model": eval_model,
        "metadata": {} if legacy else meta,
    }
    body = {
        "version": 2,
        "status": status,
        "eval": ev,
        "results": {
            "total_samples": samples,
            "completed_samples": completed,
            "scores": [
                {
                    "name": "asr_scorer" if task.startswith("asr") else "st_scorer",
                    # inspect serialises each metric as an object, not a bare number.
                    "metrics": {name: {"name": name, "value": value} for name, value in metrics.items()},
                }
            ] + [{"name": name, "metrics": {}} for name in extra_scorers],
        },
    }
    if status == "success":
        body["stats"] = {"started_at": created, "completed_at": finished}
        body["samples"] = [
            {"id": f"s{i}", "metadata": {"task": task, "lang": tgt or lang, "src_lang": src, "tgt_lang": tgt}}
            for i in range(samples)
        ]
    else:
        body["samples"] = []

    folder = Path(base or tmp_path) / "logs" / model / benchmark / slice_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{created.replace(':', '-')}.json"
    path.write_text(json.dumps(body))
    return path.resolve()


def make_sample_log(base, *, model="canary-1b-v2", benchmark="librispeech-validation-clean",
                    slice_id="asr-librispeech-validation-clean", task="asr",
                    samples=3, campaign="speechval-canary",
                    created="2026-11-12T10:00:00+00:00", extra_metrics=None):
    """Write a log with real per-sample records and return its path."""
    instructions = Path(base) / "instructions"
    instructions.mkdir(parents=True, exist_ok=True)
    instruction_file = instructions / "abc123.txt"
    instruction_file.write_text("Transcribe this {lang} audio: ")
    body = {
        "version": 2,
        "status": "success",
        "eval": {
            "eval_id": slice_id,
            "created": created,
            "task": f"speech-{slice_id}",
            "task_args": {"prompt_style": "smurf", "instruction_file": str(instruction_file)},
            "model_args": {"batch_size": 8},
            "model_generate_config": {},
            "config": {"epochs": 1},
            "packages": {"inspect_ai": "0.3.254"},
            "dataset": {"name": benchmark, "location": "/frozen", "samples": samples},
            "metadata": {
                "melteval_model": model, "melteval_benchmark": benchmark,
                "melteval_slice": slice_id, "melteval_task": task,
                "melteval_campaign": campaign,
            },
            "scorers": [{"name": "asr_scorer", "metrics": [{"name": "corpus_wer_raw"}]}],
        },
        "results": {
            "total_samples": samples,
            "completed_samples": samples,
            "scores": [{"name": "asr_scorer", "metrics": {
                "corpus_wer_raw": {"name": "corpus_wer_raw", "value": 0.1},
                **(extra_metrics or {}),
            }}],
        },
        "stats": {"started_at": created, "completed_at": created, "model_usage": {}},
        "samples": [
            {
                "id": f"03-{i:06d}", "epoch": 1, "input": "[asr 6.6s]",
                "target": f"the reference {i}.",
                "messages": [{"role": "user", "content": [{"type": "text", "text": "Transcribe this English audio: "}]}],
                "output": {
                    "model": "smurf//ckpt",
                    "choices": [{"stop_reason": "stop"}],
                    "completion": f"the generated {i}",
                    "time": 1.0 + i,
                },
                "scores": {"asr_scorer": {
                    "value": {"wer_errors": i, "ref_words": 10, "preamble": 0},
                    "answer": f"the generated {i}", "metadata": {}, "history": [],
                }},
                "metadata": {"task": task, "lang": "en", "cut_id": f"cut-{i}"},
                "store": {"melteval:prompt": "Transcribe this English audio: "},
                "total_time": 1.0 + i, "working_time": 1.0, "turn_count": 1, "error_retries": [],
                "events": [{"event": "model", "config": {"max_tokens": 256}}],
            }
            for i in range(samples)
        ],
    }
    folder = Path(base) / "logs" / model / benchmark / slice_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{created.replace(':', '-')}.json"
    path.write_text(json.dumps(body))
    return path.resolve()


def run(
    path="a.json",
    *,
    mtime_ns=1,
    size=1,
    campaign="c",
    model="m",
    benchmark="fleurs24-st-xen-dev",
    slice="st-fleurs-de_en",
    task="st",
    src="de",
    tgt="en",
    status="success",
    total_samples=10,
    completed_samples=10,
    created="2026-11-12T10:00:00+00:00",
    finished="2026-11-12T10:05:00+00:00",
    log_id="x",
    provider="",
    lang=None,
    metrics=None,
    pending=(),
    row_id: int | None = None,
    split: str | None = None,
) -> ScannedRun:
    """A ScannedRun with sensible defaults, for store/views tests."""
    return ScannedRun(
        path=path,
        mtime_ns=mtime_ns,
        size=size,
        campaign=campaign,
        model=model,
        benchmark=benchmark,
        slice=slice,
        task=task,
        src=src,
        tgt=tgt,
        status=status,
        total_samples=total_samples,
        completed_samples=completed_samples,
        created=created,
        finished=finished,
        log_id=log_id,
        provider=provider,
        lang=lang,
        split=split,
        metrics={"corpus_bleu": 20.0} if metrics is None else metrics,
        pending=pending,
        row_id=row_id,
    )


def make_mcq_log(
    base,
    *,
    model="eurollm-speech-16n-step-0600000",
    eval_model="smurf//checkpoints/step=600000.ckpt",
    benchmark="polyspeech-100-pa_qt-200",
    slice_id=None,
    task="audio_mcq",
    lang="de",
    campaign="speechval-polyspeech",
    accuracy=0.465,
    unresolved=0.0,
    correct=1,
    resolved=1,
    samples=3,
    created="2026-11-19T01:00:00+00:00",
):
    """Write a minimal inspect log for the PolySpeech multiple-choice task."""
    slice_id = slice_id or f"audio_mcq-polyspeech-pa_qt-{lang}"
    body = {
        "version": 2,
        "status": "success",
        "eval": {
            "eval_id": slice_id,
            "created": created,
            "task": f"speech-{task}-{slice_id}",
            "task_args": {"dataset_id": f"polyspeech-pa_qt-{lang}", "lang": None},
            "dataset": {"name": benchmark, "location": "/frozen", "samples": samples},
            "model": eval_model,
            "metadata": {
                "melteval_model": model,
                "melteval_benchmark": benchmark,
                "melteval_slice": slice_id,
                "melteval_task": task,
                "melteval_campaign": campaign,
            },
        },
        "results": {
            "total_samples": samples,
            "completed_samples": samples,
            "scores": [{
                "name": "mcq_scorer",
                "metrics": {
                    "choice_accuracy": {"name": "choice_accuracy", "value": accuracy},
                    "unresolved_rate": {"name": "unresolved_rate", "value": unresolved},
                },
            }],
        },
        "stats": {"started_at": created, "completed_at": created},
        "samples": [
            {
                "id": f"09-{i:06d}",
                "epoch": 1,
                "input": "{audio_token}\nQuestion?",
                "target": "Correct option",
                "messages": [],
                "output": {"completion": "B. Correct option", "stop_reason": "stop"},
                "scores": {"mcq_scorer": {
                    "value": {"correct": correct, "resolved": resolved},
                    "answer": "B. Correct option",
                    "metadata": {"chosen": "Correct option", "reference": "Correct option"},
                    "history": [],
                }},
                "metadata": {"task": task, "lang": lang, "src_lang": "", "tgt_lang": ""},
                "total_time": 1.0,
                "working_time": 1.0,
                "turn_count": 1,
                "error_retries": [],
            }
            for i in range(samples)
        ],
    }
    folder = Path(base) / "logs" / model / benchmark / slice_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{created.replace(':', '-')}.json"
    path.write_text(json.dumps(body))
    return path.resolve()
