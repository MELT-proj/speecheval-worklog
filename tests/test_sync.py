from dataclasses import replace
from pathlib import Path

from worklog.config import CampaignRule
from worklog.store import Store
from worklog.sync import sync_store
from worklog.views import build_snapshot

from .helpers import make_log


def test_only_changed_logs_are_parsed(tmp_path, cfg):
    make_log(tmp_path, slice_id="st-fleurs-de_en")
    make_log(tmp_path, slice_id="st-fleurs-fr_en", src="fr")
    config = replace(cfg, roots=(tmp_path,), include=("*",), cache=tmp_path / "w.sqlite")
    store = Store(config.cache)
    assert sync_store(config, store).parsed == 2
    assert sync_store(config, store).parsed == 0
    assert len(store.all()) == 2


def test_a_scanner_version_change_reparses_and_rewrites_unchanged_logs(tmp_path, cfg):
    make_log(tmp_path, slice_id="st-fleurs-de_en")
    config = replace(cfg, roots=(tmp_path,), include=("*",), cache=tmp_path / "w.sqlite")
    store = Store(config.cache)
    assert sync_store(config, store).parsed == 1

    # Simulate rows written by an older scanner: same file, stale metrics, and
    # the salt-free version the old code used.
    import sqlite3

    with sqlite3.connect(config.cache) as conn:
        conn.execute("DELETE FROM metrics")
    store.set_meta("scan_version", "1")
    store.sync(store.all())
    old_version = store.version()

    assert sync_store(config, store).parsed == 1
    assert store.all()[0].metrics["corpus_bleu"] == 24.5
    assert store.version() != old_version


def test_touched_and_deleted_logs(tmp_path, cfg):
    first = make_log(tmp_path, slice_id="st-fleurs-de_en")
    second = make_log(tmp_path, slice_id="st-fleurs-fr_en", src="fr")
    config = replace(cfg, roots=(tmp_path,), include=("*",), cache=tmp_path / "w.sqlite")
    store = Store(config.cache)
    sync_store(config, store)

    first.write_text(first.read_text())  # same bytes, new mtime
    assert sync_store(config, store).parsed == 1

    second.unlink()
    sync_store(config, store)
    assert [row.slice for row in store.all()] == ["st-fleurs-de_en"]


def test_truncated_log_warns_and_is_retried(tmp_path, cfg):
    from dataclasses import replace as dc_replace

    make_log(tmp_path, slice_id="st-fleurs-de_en")
    broken = tmp_path / "logs" / "canary-1b-v2" / "fleurs24-st-xen-dev" / "st-fleurs-fr_en" / "broken.json"
    broken.parent.mkdir(parents=True)
    broken.write_text('{"eval": {"task":')
    config = dc_replace(cfg, roots=(tmp_path,), include=("*",), cache=tmp_path / "w.sqlite")
    store = Store(config.cache)
    first = sync_store(config, store)
    assert (first.parsed, first.warnings) == (2, 1)
    assert len(store.all()) == 1

    broken.write_text('{"eval": {"task": "x"}}')
    second = sync_store(config, store)
    assert second.warnings == 0


def test_unrelated_json_does_not_warn(tmp_path, cfg):
    from dataclasses import replace as dc_replace

    (tmp_path / "campaign").mkdir()
    (tmp_path / "campaign" / "config.json").write_text("{not json")
    config = dc_replace(cfg, roots=(tmp_path,), include=("campaign",), cache=tmp_path / "w.sqlite")
    assert sync_store(config, Store(config.cache)).warnings == 0


def test_campaign_folder_override_sets_campaign_and_split(tmp_path, cfg):
    make_log(
        tmp_path / "speechval-old-a",
        campaign="metadata-name",
        model="m",
        benchmark="covost2-dev",
        slice_id="st-covost2-de_en",
    )
    config = replace(
        cfg,
        roots=(tmp_path,),
        include=("speechval-*",),
        cache=tmp_path / "w.sqlite",
        campaigns=(CampaignRule("speechval-old-*", campaign="speechval-renamed", split="test"),),
    )
    store = Store(config.cache)
    sync_store(config, store)
    row = store.all()[0]
    assert (row.campaign, row.split) == ("speechval-renamed", "test")


def test_default_config_does_not_rebuild_an_existing_cache(tmp_path, cfg):
    make_log(tmp_path / "speechval-a", campaign="speechval-a", model="m")
    config = replace(cfg, roots=(tmp_path,), include=("speechval-*",), cache=tmp_path / "w.sqlite", variants=())
    store = Store(config.cache)
    assert sync_store(config, store).parsed == 1
    store.set_meta("scan_version", "3")
    store.set_meta("campaign_fingerprint", "")
    assert sync_store(config, store).parsed == 0


def test_campaign_rule_change_rewrites_cached_rows(tmp_path, cfg):
    make_log(tmp_path / "speechval-a", model="m")
    base = dict(roots=(tmp_path,), include=("speechval-*",), cache=tmp_path / "w.sqlite")
    config = replace(cfg, **base)
    store = Store(config.cache)
    sync_store(config, store)
    v1 = store.version()
    changed = replace(config, campaigns=(CampaignRule("speechval-a", campaign="renamed"),))
    sync_store(changed, store)
    assert store.all()[0].campaign == "renamed"
    assert store.version() != v1


def test_sync_auto_split_stays_benchmark_derived(tmp_path, cfg):
    make_log(tmp_path / "speechval-dev", campaign="speechval-dev", benchmark="fleurs24-st-xen-dev")
    make_log(
        tmp_path / "speechval-test",
        campaign="speechval-test",
        benchmark="fleurs24-st-xen-test",
        slice_id="st-fleurs-de_en",
    )
    config = replace(cfg, roots=(tmp_path,), include=("speechval-*",), cache=tmp_path / "w.sqlite")
    store = Store(config.cache)
    sync_store(config, store)
    assert {r.campaign: r.split for r in store.all()} == {
        "speechval-dev": "validation",
        "speechval-test": "test",
    }


FONDUE_RERUNS = (
    ("speechval-fondue-anneal-synth-test", "fondue-anneal-synth-step-67000", 0.30),
    ("speechval-fondue-anneal-synth-test-legacyfix", "fondue-anneal-synth-step-67000", 0.20),
    ("speechval-fondue-anneal-synth-true-cased-test", "fondue-anneal-synth-step-67000", 0.25),
    ("speechval-fondue-anneal-truecase-test", "fondue-anneal-truecase-step-640", 0.10),
)


def _fondue_reruns(tmp_path):
    for hour, (campaign, model, wer) in enumerate(FONDUE_RERUNS):
        make_log(
            tmp_path / campaign, campaign=campaign, model=model, eval_model=f"melt//ckpt/{model}",
            benchmark="voxpopuli-test", slice_id="asr-voxpopuli-en", task="asr",
            dataset_id="voxpopuli-en", lang="en", src=None, tgt=None,
            metrics={"corpus_wer_raw": wer}, created=f"2026-12-2{hour}T10:00:00+00:00",
        )


def test_reruns_of_one_checkpoint_are_separate_rows_of_the_same_table(tmp_path, cfg):
    _fondue_reruns(tmp_path)
    config = replace(cfg, roots=(tmp_path,), include=("speechval-*",), cache=tmp_path / "w.sqlite")
    store = Store(config.cache)
    sync_store(config, store)

    snapshot = build_snapshot(config, store.winning(split="test"), [], "v", "now", split="test")
    cells = {
        cell["model"]: cell["value"]
        for cell in snapshot["matrix"]["asr"]["cells"]
        if cell["family"] == "VoxPopuli"
    }
    assert cells == {
        "fondue-anneal-synth-step-67000": 0.30,
        "fondue-anneal-synth-legacyfix-step-67000": 0.20,
        "fondue-anneal-synth-true-case-step-67000": 0.25,
        "fondue-anneal-truecase-step-640": 0.10,
    }
    # Each row is its own base, so "latest checkpoint only" hides none of them.
    assert all(flags["latest"] for flags in snapshot["checkpoints"].values())
    assert {row["model"]: Path(row["path"]).relative_to(tmp_path).parts[0] for row in snapshot["slices"]} == {
        "fondue-anneal-synth-step-67000": "speechval-fondue-anneal-synth-test",
        "fondue-anneal-synth-legacyfix-step-67000": "speechval-fondue-anneal-synth-test-legacyfix",
        "fondue-anneal-synth-true-case-step-67000": "speechval-fondue-anneal-synth-true-cased-test",
        "fondue-anneal-truecase-step-640": "speechval-fondue-anneal-truecase-test",
    }


def test_adding_variant_rules_renames_rows_already_cached(tmp_path, cfg):
    _fondue_reruns(tmp_path)
    config = replace(cfg, roots=(tmp_path,), include=("speechval-*",), cache=tmp_path / "w.sqlite")
    store = Store(config.cache)
    sync_store(replace(config, variants=()), store)
    assert len(store.winning(split="test")) == 2
    version = store.version()

    sync_store(config, store)
    assert len(store.winning(split="test")) == 4
    assert store.version() != version
    assert sync_store(config, store).parsed == 0
