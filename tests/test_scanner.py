from worklog.scanner import campaign_folder, direction_of, model_family, parse_pair, scan_run

from .helpers import make_log


def test_success_st_fields(tmp_path):
    p = make_log(tmp_path)
    run = scan_run(p)
    assert (run.campaign, run.model, run.benchmark, run.slice, run.task) == (
        "speechval-canary",
        "canary-1b-v2",
        "fleurs24-st-xen-dev",
        "st-fleurs-de_en",
        "st",
    )
    assert (run.src, run.tgt) == ("de", "en")
    assert direction_of(run.src, run.tgt) == "xen"
    assert run.metrics == {"corpus_bleu": 24.5}
    assert run.status == "success" and run.finished == "2026-11-12T10:05:00+00:00"


def test_metric_objects_are_unwrapped(tmp_path):
    assert scan_run(make_log(tmp_path, metrics={"corpus_bleu": 12.5})).metrics["corpus_bleu"] == 12.5


def test_chunked_asr_metrics_gain_the_asr_headline(tmp_path):
    p = make_log(
        tmp_path,
        benchmark="mcif-chunked-asr",
        slice_id="chunked_asr-mcif-short-fixed-en",
        task="chunked_asr",
        dataset_id="mcif-short-fixed-en",
        src=None,
        tgt=None,
        lang="en",
        metrics={
            "chunked_wer_en": 0.21,
            "chunked_wer_en_extracted": 0.18,
            "chunked_cer_en": 0.08,
        },
    )
    metrics = scan_run(p).metrics
    assert metrics["corpus_wer_raw"] == 0.21
    assert metrics["corpus_wer_extracted"] == 0.18
    assert metrics["corpus_cer_raw"] == 0.08
    assert metrics["chunked_wer_en"] == 0.21


def test_chunked_st_metrics_gain_the_st_headline(tmp_path):
    p = make_log(
        tmp_path,
        benchmark="mcif-chunked-st",
        slice_id="chunked_st-mcif-short-fixed-de",
        task="chunked_st",
        dataset_id="mcif-short-fixed-de",
        src=None,
        tgt=None,
        lang="de",
        metrics={"chunked_bleu": 31.0, "chunked_chrf": 48.0, "official_trans_comet": 0.72},
    )
    metrics = scan_run(p).metrics
    assert metrics["corpus_bleu"] == 31.0
    assert metrics["corpus_chrf"] == 48.0
    assert metrics["comet"] == 0.72
    assert metrics["chunked_bleu"] == 31.0


def test_pending_post_scorer(tmp_path):
    p = make_log(tmp_path, post_scorers=("melteval/rescore.py@metricx_scorer",), metrics={"corpus_bleu": 24.5})
    assert scan_run(p).pending == ("metricx_scorer",)


def test_error_log_has_no_samples_and_is_extracted(tmp_path):
    p = make_log(tmp_path, status="error", metrics={}, samples=0)
    run = scan_run(p)
    assert run.status == "error" and run.finished is None


def test_unrelated_json_is_ignored(tmp_path):
    p = tmp_path / "something.json"
    p.write_text('{"hello": "world"}')
    assert scan_run(p) is None


def test_half_written_file_raises_unreadable(tmp_path):
    import pytest

    from worklog.scanner import UnreadableLog

    p = tmp_path / "broken.json"
    p.write_text('{"eval": {"task":')
    with pytest.raises(UnreadableLog):
        scan_run(p)


def test_region_codes_and_missing_task_args(tmp_path):
    assert parse_pair("covost2-en_zh-CN-dev", None, "st", None) == ("en", "zh-CN")
    assert parse_pair(None, "st-fleurs-de_en", "st", None) == ("de", "en")
    assert parse_pair(None, "asr-bg", "asr", {"lang": "bg"}) == (None, None)


def test_model_family():
    assert model_family("melt/hf/canary") == "baseline"
    assert model_family("melt/checkpoints/x") == "melt"
    assert model_family("smurf//e/x.ckpt") == "smurf"


def test_language_field_only_for_asr(tmp_path):
    st = scan_run(make_log(tmp_path))
    assert st.lang is None
    asr = scan_run(
        make_log(
            tmp_path,
            benchmark="voxpopuli-dev",
            slice_id="asr-en",
            task="asr",
            dataset_id="voxpopuli-en-dev",
            lang="en",
            src=None,
            tgt=None,
        )
    )
    assert asr.lang == "en"


def test_pooled_asr_grouped_metrics_do_not_claim_the_first_sample_language(tmp_path):
    pooled = scan_run(
        make_log(
            tmp_path,
            benchmark="fleurs24-asr-test",
            slice_id="asr",
            task="asr",
            dataset_id="fleurs",
            src=None,
            tgt=None,
            lang="en",
            metrics={"corpus_wer_raw": 0.11, "wer_en": 0.05, "wer_de": 0.08, "cer_de": 0.03},
        )
    )
    assert pooled.lang is None
    assert pooled.metrics["wer_de"] == 0.08
    single = scan_run(
        make_log(
            tmp_path,
            benchmark="voxpopuli-dev",
            slice_id="asr-en",
            task="asr",
            dataset_id="voxpopuli-en-dev",
            src=None,
            tgt=None,
            lang="en",
            metrics={"corpus_wer_raw": 0.1, "wer_en": 0.1},
        )
    )
    assert single.lang == "en"


def test_list_shaped_post_scorers_that_already_ran(tmp_path):
    p = make_log(
        tmp_path,
        post_scorers=["melteval/rescore.py@metricx_scorer", "melteval/rescore.py@comet_scorer"],
        extra_scorers=("metricx_scorer",),
    )
    assert scan_run(p).pending == ("comet_scorer",)


def test_non_finite_metrics_are_dropped(tmp_path):
    p = make_log(tmp_path, metrics={"corpus_bleu": float("nan"), "corpus_chrf": float("inf")})
    assert scan_run(p).metrics == {}


def test_campaign_folder_from_path(tmp_path):
    p = make_log(tmp_path / "speechval-canary", slice_id="st-fleurs-de_en")
    assert campaign_folder(p) == "speechval-canary"


def test_legacy_log_without_metadata(tmp_path):
    base = tmp_path / "campaign-a"
    p = make_log(base, legacy=True, benchmark="fleurs24-st-xen-dev", slice_id="st-fleurs-de_en")
    run = scan_run(p)
    assert run is not None
    assert (run.campaign, run.benchmark, run.slice, run.task) == (
        "campaign-a",
        "fleurs24-st-xen-dev",
        "st-fleurs-de_en",
        "st",
    )
    assert (run.src, run.tgt) == ("de", "en")
