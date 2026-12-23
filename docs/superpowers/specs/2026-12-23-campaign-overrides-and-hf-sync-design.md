# Campaign/split overrides and HF sync resilience — design

**Date:** 2026-12-23
**Status:** approved (option 2 agreed in conversation)

## Intent

Keep campaign and dev/test discovery automatic for normal `speechval-*`
campaign folders, but allow `worklog.yaml` to override what a folder is called
and which results page (dev/validation or test) it belongs to. Also unblock the
local HF mirror sync: stale manifest entries currently prevent every new
campaign, including the legacyfix runs, from being restored.

## Goals

- Auto-discovery stays the default: every folder matched by `roots` /
  `include` is ingested, campaign comes from log metadata or folder name, and
  split is inferred from benchmark ids.
- `worklog.yaml` can optionally match a campaign folder and override its
  campaign name and/or split.
- An explicit split override routes that folder's rows to that page even when
  its benchmark ids would normally infer the other split; family columns still
  match the benchmark id.
- Changing an override rewrites affected cached rows without touching logs.
- HF download tolerates manifest entries whose files are missing from the
  dataset (warning + skip) while still failing on corrupt files. Upload writes
  data folders before the merged manifest so an interrupted upload cannot
  advertise missing files.
- Pull the latest HF mirror into the local data root so legacyfix results become
  visible.

## Non-goals

- No authoritative allow-list of campaign folders.
- No UI redesign; folder overrides show up through the existing campaign and
  split selectors.
- No alteration of source logs, HF dataset content, or evaluator outputs. The
  only writes remain the cache, digest sidecars, and the local mirror restore.

## Configuration

Optional top-level list in `worklog.yaml`, first matching pattern wins:

```yaml
campaigns:
  - folder: speechval-cohere
    campaign: speechval-cohere      # optional override
    split: validation               # optional: validation | test (dev aliases validation)
  - folder: "speechval-fondue-*-legacyfix"
    split: test
```

- `folder` is an `fnmatch` pattern over the campaign folder name (direct child
  of a root, same namespace as `include`).
- `campaign`, when present, overrides `eval.metadata.melteval_campaign` and the
  folder-name fallback.
- `split`, when present, overrides the benchmark-id split inference.
- Rules do not control discovery: `roots`, `include` and `ignore` still decide
  which logs are scanned. This is an override layer, not a second allow-list.

## Ingestion and storage

- Each cached run row gains a nullable `split` column (`validation` / `test`);
  old caches without it are dropped and rebuilt like previous schema upgrades.
- `sync_store` resolves the effective campaign and split for every scanned row
  using the config rules (auto fallback: metadata/folder campaign; test if the
  benchmark id is in `config.test_benchmarks`).
- Direct `Store.sync()` rows with no split stay compatible: split-scoped store
  queries fall back to the existing benchmark-id sets when `split IS NULL`.
- The sync meta key includes a hash of the campaign rules, so changing
  `worklog.yaml` forces a rewrite of cached rows and a new content version.

## Views and API

- Snapshots, feeds, failed counts and campaign choices are scoped by the stored
  split; `/` uses validation and `/test` uses test.
- Family matching for rows with a resolved split searches both the validation
  and test benchmark lists of each family (config already forbids one id in
  both), so an explicit split override still lands in the same matrix column.
  Direct `build_snapshot` calls with rows lacking a split keep the existing
  split-aware behavior.
- Trends continue to read validation rows only, but now honor stored split
  overrides and still ignore un-overridden test benchmark ids.

## HF sync fix

- `download_export()` separates missing manifest entries from corrupt ones:
  missing files are warned about and skipped; missing `manifest.json` or any
  sha256 mismatch still aborts. Restore continues for all present entries.
- `upload_export()` uploads campaign data folders first and the merged
  manifest/README last, preventing a failed upload from publishing entries that
  are not in the repo yet.
- Run the sync against `Bainbridge/melt-eval` afterwards to restore the latest
  mirror, including legacyfix.

## Verification

- Unit tests for config parsing/validation, sync-time overrides + rule-change
  invalidation, split-aware store queries, snapshot dev/test routing, trend
  filtering, and HF missing-file tolerance/upload order.
- Existing unit/API/UI suite stays green, including the campaign-scoping tests
  from the previous change.
- Local mirror pull reported with restored/reused/missing counts and legacyfix
  folders present under `/home/giuseppe/melt-data/eval-runs`.
