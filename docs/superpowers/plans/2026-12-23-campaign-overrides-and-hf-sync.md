# Campaign/split overrides and HF sync resilience — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add optional `campaigns:` folder overrides to worklog config (campaign name and dev/test split) while keeping auto-discovery, and make the HF mirror download tolerate stale manifest entries so legacyfix results can be pulled locally.

**Architecture:** Add a small config rule list and resolve campaign/split during `sync_store`; persist the resolved split in the disposable SQLite cache and scope snapshots/trends by it. Keep backward compatibility for direct `Store.sync()` rows and split-aware view tests. Separately harden `worklog/export.py` download/upload ordering.

**Tech Stack:** Python 3.10+, Flask, SQLite, pytest, Playwright (existing UI suite).

**Spec:** `docs/superpowers/specs/2026-12-23-campaign-overrides-and-hf-sync-design.md`

## Global Constraints

- Read-only dashboard rule: never modify source logs, campaign folders, or the HF dataset; writes are cache/sidecar plus the explicitly requested local mirror pull.
- `worklog.yaml` overrides are optional; unmatched folders continue to auto-discover exactly as today.
- Existing campaign-scoping and split-page behavior must remain green: validation page `/`, test page `/test`, campaign switching, trends validation-only.
- Cache schema changes must drop/rebuild old caches automatically.
- HF download must still fail on corrupt files; only manifest entries missing from the dataset are warned/skipped.

## Review Focus

- A folder entry with only `campaign` must leave split auto-inferred; only `split` must leave campaign metadata/folder-derived.
- Rule order is first-match-wins like lineages; changing rules must bump the cache version even when log mtimes are unchanged.
- Direct `Store.sync`/`build_snapshot` tests using rows without a resolved split must keep the old benchmark-id split behavior.
- A missing remote file must not block restoring present files, but a sha mismatch must still abort.
- Upload interruption must never publish a manifest before its campaign folders.

---

### Task 1: Config campaign rules

**Files:**
- Modify: `worklog/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `CampaignRule(folder: str, campaign: str | None, split: str | None)`, `Config.campaigns: tuple[CampaignRule, ...]`, `Config.campaign_rule(folder: str) -> CampaignRule | None`, `Config.campaign_fingerprint() -> str`, split values normalized to `"validation"` / `"test"` (`"dev"` accepted as alias for `"validation"`).

- [ ] **Step 1: Write failing config tests**

```python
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
    ):
        path = tmp_path / "c.yaml"
        path.write_text(body)
        with pytest.raises(ValueError):
            load_config(path)
```

- [ ] **Step 2: Run tests**

Run: `.venv/bin/python -m pytest tests/test_config.py -q`  
Expected: new tests FAIL (no `campaigns` support).

- [ ] **Step 3: Implement config parsing**

Add `CampaignRule` plus parsing in `load_config`; use `fnmatch.fnmatch(folder, rule.folder)` for first-match lookup. Normalize `dev` -> `validation`, validate split in `{"validation", "test"}`, require non-empty `folder`, require at least one of `campaign`/`split`, and reject empty `campaign` strings. Fingerprint is a stable JSON/text hash of the ordered rules.

- [ ] **Step 4: Run config tests**

Run: `.venv/bin/python -m pytest tests/test_config.py -q`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add worklog/config.py tests/test_config.py
git commit -m "feat: add optional campaign folder overrides to config"
```

---

### Task 2: Resolve and store split during sync

**Files:**
- Modify: `worklog/scanner.py`, `worklog/sync.py`, `worklog/store.py`
- Test: `tests/test_scanner.py`, `tests/test_sync.py`, `tests/test_store.py`

**Interfaces:**
- `ScannedRun.split: str | None = None`
- `scanner.campaign_folder(path: Path) -> str`
- `sync_store(config, store)` resolves campaign/split:
  - rule `campaign` wins over `run.campaign` (which already is metadata/folder)
  - rule `split` wins over `"test" if benchmark in config.test_benchmarks else "validation"`
  - version/rebuild key combines `SCAN_VERSION` and `config.campaign_fingerprint()`
- Store persists nullable `split`, adds `split` filters to `winning`, `campaigns`, `history`, `count`; when `split` is given with `benchmarks`/`exclude_benchmarks`, rows with `split IS NULL` fall back to the benchmark clauses.

- [ ] **Step 1: Write failing tests**

In `tests/test_sync.py`:

```python
def test_campaign_folder_override_sets_campaign_and_split(tmp_path, cfg):
    from dataclasses import replace
    from worklog.config import CampaignRule

    make_log(tmp_path / "speechval-old-a", campaign="metadata-name",
             model="m", benchmark="covost2-dev", slice_id="st-covost2-de_en")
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


def test_campaign_rule_change_rewrites_cached_rows(tmp_path, cfg):
    from dataclasses import replace
    from worklog.config import CampaignRule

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
    from dataclasses import replace

    make_log(tmp_path / "speechval-dev", benchmark="fleurs24-st-xen-dev")
    make_log(tmp_path / "speechval-test", benchmark="fleurs24-st-xen-test", slice_id="st-fleurs-de_en")
    config = replace(cfg, roots=(tmp_path,), include=("speechval-*",), cache=tmp_path / "w.sqlite")
    store = Store(config.cache)
    sync_store(config, store)
    assert {r.campaign: r.split for r in store.all()} == {
        "speechval-dev": "validation",
        "speechval-test": "test",
    }
```

Add store test with explicit split rows: `winning(split="test")`, `campaigns(split="test")`, `history(split="test")`, `count(split="test")`; plus legacy-null fallback with `benchmarks={"test-id"}` returning rows where split is null.

- [ ] **Step 2: Run tests**

Run: `.venv/bin/python -m pytest tests/test_sync.py tests/test_store.py tests/test_scanner.py -q`  
Expected: new tests FAIL.

- [ ] **Step 3: Implement**

Add `split` to `ScannedRun`, `campaign_folder()` helper, schema/upsert/read path, split-aware store queries with null fallback, and sync resolution + config fingerprint rebuild/salt.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest tests/test_sync.py tests/test_store.py tests/test_scanner.py -q`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add worklog/scanner.py worklog/sync.py worklog/store.py tests/test_scanner.py tests/test_sync.py tests/test_store.py
git commit -m "feat: persist campaign folder split overrides in the cache"
```

---

### Task 3: Route snapshots and trends by stored split

**Files:**
- Modify: `worklog/app.py`, `worklog/views.py`, `worklog/trends.py`
- Test: `tests/test_api.py`, `tests/test_views.py`, `tests/test_trends.py`

**Interfaces:**
- `match_family(..., split: str | None = "validation")`: `split=None` matches the union of validation+test benchmark ids.
- `build_snapshot` / `_slice_row` use union matching for runs with a resolved `run.split`, legacy split-aware matching when `run.split is None`.
- `app.snapshot` queries `store.winning/history/count/campaigns` with `split=split` and split benchmark fallback sets; trends uses `split="validation"`.
- Trends ignore resolved `run.split == "test"` rows and un-overridden test benchmark ids.

- [ ] **Step 1: Write failing API/views/trends tests**

Add API regression using `sync_store` + temp config override: a folder with a dev benchmark explicitly mapped to `split: test` appears on `/api/snapshot?split=test` under its overridden campaign and family column, not on validation; unmatched folder still auto-infers; campaign choices stay split-scoped.

Add view/trends test for a run with `split="test"` + test benchmark being excluded from trends, while a validation-overridden test benchmark row (if included) follows split.

- [ ] **Step 2: Run tests**

Run: `.venv/bin/python -m pytest tests/test_api.py tests/test_views.py tests/test_trends.py -q`  
Expected: new tests FAIL.

- [ ] **Step 3: Implement routing**

Update view matching for resolved splits, update app store calls, update trends filtering/family matching, preserve legacy behavior for rows with `split is None`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest tests/test_api.py tests/test_views.py tests/test_trends.py -q`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add worklog/app.py worklog/views.py worklog/trends.py tests/test_api.py tests/test_views.py tests/test_trends.py
git commit -m "feat: route snapshots and trends by resolved campaign split"
```

---

### Task 4: Config documentation and sample YAML

**Files:**
- Modify: `worklog.yaml`, `README.md`, `docs/design.md`
- Test: existing `tests/test_config.py` + static checks

- [ ] **Step 1: Document optional `campaigns:` override block**

Add commented example to `worklog.yaml` (no active overrides), configuration table row in README, and precedence/auto-discovery note in README + design B2. Document that overrides do not control inclusion and that `dev` aliases `validation`.

- [ ] **Step 2: Run targeted tests**

Run: `.venv/bin/python -m pytest tests/test_config.py tests/test_static.py -q`  
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add worklog.yaml README.md docs/design.md
git commit -m "docs: document optional campaign folder overrides"
```

---

### Task 5: HF sync resilience and upload ordering

**Files:**
- Modify: `worklog/export.py`, `scripts/export_hf.py`
- Test: `tests/test_export.py`

**Interfaces:**
- `verify_export(out: Path, *, allow_missing: bool = False) -> list[str]`
- `download_export(...)` skips manifest entries missing from snapshot, prints a warning to stderr, adds `stats["missing"]`, still fails on corrupt files or missing manifest.
- `upload_export(...)` uploads campaign folders before manifest/README.

- [ ] **Step 1: Write failing export tests**

Add test with manifest listing two files, snapshot containing only one: download restores the present one, warns about the missing one, `stats["missing"] == 1`; corrupt present file still raises. Update existing download stats assertions for `"missing": 0` if stats includes it. Update upload order test: data folders are uploaded before `manifest.json` / `README.md`.

- [ ] **Step 2: Run export tests**

Run: `.venv/bin/python -m pytest tests/test_export.py -q`  
Expected: new tests FAIL.

- [ ] **Step 3: Implement export fixes**

Separate missing/corrupt verification in download, skip missing entries while warning, persist stats; reorder upload calls so campaign `upload_folder` runs before manifest/README upload file; keep merge behavior unchanged.

- [ ] **Step 4: Run export tests**

Run: `.venv/bin/python -m pytest tests/test_export.py -q`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add worklog/export.py scripts/export_hf.py tests/test_export.py
git commit -m "fix: tolerate stale HF manifest entries on download"
```

---

### Task 6: Full verification and pull latest HF mirror

**Files:**
- Operational: local mirror under `/home/giuseppe/melt-data`

- [ ] **Step 1: Run full test suite**

Run:

```bash
export LD_LIBRARY_PATH=$(find /tmp/opencode/pwlibs -type d -name '*-linux-gnu' | tr '\n' ':')
.venv/bin/python -m pytest tests -q
```

Expected: all tests PASS.

- [ ] **Step 2: Pull latest HF dataset into local mirror**

Run `/home/giuseppe/venvs/hf-export/bin/python scripts/export_hf.py download --repo Bainbridge/melt-eval --dest /home/giuseppe/melt-data` (or `/home/giuseppe/bin/hf-sync.sh`), verify legacyfix folders now exist under `/home/giuseppe/melt-data/eval-runs`, and report restored/reused/missing counts.

- [ ] **Step 3: Verify dashboard ingestion/snapshot**

Run a local check that campaigns now include `speechval-fondue-anneal-synth-legacyfix` and `speechval-fondue-anneal-synth-test-legacyfix` (or note if production process needs restart).

- [ ] **Step 4: Final report**

Report files changed, config schema/precedence, HF sync fix/pull result, full pytest result, and deployment/restart notes.
