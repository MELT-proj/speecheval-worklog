import pytest

from worklog.config import load_config


def test_defaults_load_shipped_yaml():
    cfg = load_config()
    assert cfg.port == 8765 and cfg.host == "127.0.0.1"
    assert cfg.aggregate == "macro"
    assert cfg.roots[0].name == "eval-runs"


def test_cache_expands_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKLOG_CACHE", str(tmp_path / "w.sqlite"))
    p = tmp_path / "c.yaml"
    p.write_text("roots: [/x]\ncache: ${WORKLOG_CACHE}\n")
    assert load_config(p).cache == tmp_path / "w.sqlite"


def test_metric_lookup(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(
        "roots: [/x]\n"
        "metrics:\n  corpus_wer_raw: {label: WER, lower: true}\n"
        "headline: {asr: corpus_wer_raw}\n"
    )
    cfg = load_config(p)
    assert cfg.headline_metric("asr").label == "WER"
    assert cfg.headline_metric("st") is None
    assert cfg.metric_names("asr") == ("corpus_wer_raw",)


def test_partial_file_keeps_shipped_defaults(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("roots: [/x]\n")
    cfg = load_config(p)
    assert cfg.families and cfg.headline_metric("asr").label == "WER"


def test_worklog_cache_env_beats_yaml(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKLOG_CACHE", str(tmp_path / "env.sqlite"))
    assert load_config().cache == tmp_path / "env.sqlite"


def test_missing_explicit_config_raises(tmp_path):
    import pytest

    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.yaml")


def test_trends_lineages_parse_ids_names_and_pattern_lists(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text(
        "trends:\n"
        "  lineages:\n"
        "    - {id: smurf/16n, name: SMURF 16n, match: '^eurollm'}\n"
        "    - {name: SMURF batch, match: ['^step-', '^batch-']}\n"
    )
    cfg = load_config(path)
    assert [lineage.id for lineage in cfg.lineages] == ["smurf/16n", "smurf-batch"]
    assert cfg.lineage_for("eurollm-speech-16n-step-0108000").id == "smurf/16n"
    assert cfg.lineage_for("batch-3000").id == "smurf-batch"
    assert cfg.lineage_for("canary-1b-v2") is None


def test_trends_lineage_regex_must_compile(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("trends:\n  lineages:\n    - {name: Broken, match: '[unclosed'}\n")
    with pytest.raises(ValueError, match="Broken"):
        load_config(path)


def test_trends_default_metrics_parse(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("trends:\n  default_metrics: {st: metricx}\n")
    cfg = load_config(path)
    assert cfg.trend_metrics == {"st": "metricx"}
    assert load_config().trend_metrics == {"st": "metricx"}


def test_test_benchmarks_parse(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text(
        "families:\n"
        "  - {name: A, task: asr, benchmarks: [x-dev], test_benchmarks: [a-test, b-test]}\n"
        "test_benchmarks: [c-test]\n"
    )
    cfg = load_config(path)
    assert cfg.families[0].test_benchmarks == ("a-test", "b-test")
    assert cfg.test_benchmarks == {"a-test", "b-test", "c-test"}


def test_seeded_test_ids():
    cfg = load_config()
    assert cfg.test_benchmarks == {
        "librispeech-test-clean",
        "librispeech-test-other",
        "voxpopuli-test",
        "fleurs24-st-xen-test",
        "fleurs24-st-enx-test",
        "covost2-test",
        "covost2-xen-test",
        "covost2-enx-test",
        "europarl-st-test",
        "europarl-st-xen-test",
        "europarl-st-enx-test",
        "europarl-st-multilingual-test",
        "falar-test",
        "mls-test",
        "fleurs24-asr-test",
        "mcif-chunked-asr",
        "mcif-asr",
        "mcif-chunked-st",
        "mcif-st",
        "mcif-sfp",
        "air-bench-chat-speech",
        "voicebench-programmatic",
    }
    polyspeech = next(family for family in cfg.families if family.name == "PolySpeech")
    assert polyspeech.test_benchmarks == ()


def test_test_only_families_have_columns_not_feed_only_ids():
    cfg = load_config()
    for name, benchmarks in (
        ("FALAR", ("falar-test",)),
        ("MLS", ("mls-test",)),
        ("FLEURS ASR", ("fleurs24-asr-test",)),
        ("MCIF ASR", ("mcif-chunked-asr", "mcif-asr")),
        ("MCIF ST", ("mcif-chunked-st", "mcif-st")),
    ):
        family = next(family for family in cfg.families if family.name == name)
        assert family.benchmarks == ()
        assert family.test_benchmarks == benchmarks
        assert not set(benchmarks) & cfg.columnless_test_benchmarks
    assert cfg.columnless_test_benchmarks == {
        "mcif-sfp",
        "air-bench-chat-speech",
        "voicebench-programmatic",
    }


def test_campaigns_parse_overrides_and_first_match_wins(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text(
        "campaigns:\n"
        "  - {folder: 'speechval-cohere', split: dev}\n"
        "  - {folder: 'speechval-old-*', campaign: speechval-new, split: test}\n"
    )
    cfg = load_config(path)
    assert cfg.campaign_rule("speechval-cohere").split == "validation"
    rule = cfg.campaign_rule("speechval-old-a")
    assert (rule.campaign, rule.split) == ("speechval-new", "test")
    assert cfg.campaign_rule("speechval-other") is None
    assert cfg.campaign_fingerprint() != load_config().campaign_fingerprint()


def test_campaign_rule_rejects_bad_split_and_empty_noop(tmp_path):
    import pytest

    for body in (
        "campaigns:\n  - {folder: x, split: banana}\n",
        "campaigns:\n  - {folder: x}\n",
        "campaigns:\n  - {split: test}\n",
        "campaigns:\n  - {folder: x, campaign: ''}\n",
    ):
        path = tmp_path / "c.yaml"
        path.write_text(body)
        with pytest.raises(ValueError):
            load_config(path)


def test_a_benchmark_cannot_be_validation_and_test(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text(
        "families:\n  - {name: A, task: asr, benchmarks: [x-dev]}\n"
        "test_benchmarks: [x-dev]\n"
    )
    with pytest.raises(ValueError, match="x-dev"):
        load_config(path)


@pytest.mark.parametrize(
    ("campaign", "model", "expected"),
    [
        ("speechval-fondue-legacyfix", "fondue-step-55167", "fondue-legacyfix-step-55167"),
        ("speechval-fondue-anneal-nosynth-legacyfix", "fondue-anneal-nosynth-step-64000",
         "fondue-anneal-nosynth-legacyfix-step-64000"),
        ("speechval-x-legacyfix", "step-100", "legacyfix-step-100"),
        ("speechval-x-legacyfix", "canary-1b-v2", "canary-1b-v2-legacyfix"),
        ("speechval-x-legacyfix", "fondue-legacyfix-step-1", "fondue-legacyfix-step-1"),
        ("speechval-fondue-anneal-synth-true-cased-test", "fondue-anneal-synth-step-67000-true-case",
         "fondue-anneal-synth-step-67000-true-case"),
        ("speechval-fondue-anneal-truecase-test", "fondue-anneal-truecase-step-640",
         "fondue-anneal-truecase-step-640"),
        ("speechval-fondue", "fondue-step-55167", "fondue-step-55167"),
    ],
)  # fmt: skip
def test_variant_campaigns_rename_their_models(campaign, model, expected):
    assert load_config().variant_model(model, campaign) == expected


def test_variant_rule_needs_a_campaign_and_a_label(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("variants:\n  - {campaign: '*-x'}\n")
    with pytest.raises(ValueError, match="variant rule"):
        load_config(path)
