# SpeechEval worklog

A read-only dashboard over inspect_ai logs from the speechval campaigns. It
answers "how did each model do on each benchmark, and where is the log?" without
re-scoring anything, re-reading audio, or needing the evaluation harness.

```
 models × benchmark families        per-language heatmap        run feed
 ───────────────────────────       ─────────────────────        ────────
 canary-1b-v2  82.1  24.5  …       model × language, WER/BLEU   success / error,
 melt/…        …     …            or COMET, colour by value    newest first
```

## What it is, and is not

- Reads `*.json` inspect logs under one or more **campaign roots**. A log is
  recognised by its `eval.metadata.melteval_*` block (or a `speech-*` task, for
  older logs); anything else is ignored. `results/*.csv` is never read.
- Caches the extraction in SQLite, keyed by path + mtime + size, so a rescan is
  cheap and a new log appears without restarting.
- **Read-only.** The only writes are that cache and the inspector's
  rebuildable digest sidecars. There is no editing, no notes, no re-scoring;
  the sample browser is `/inspect?run=<id>`, served from per-log digests
  cached under `<cache parent>/samples`. `/trends` reads the same cache and
  plots checkpoints over training steps (see [Trends](#trends)).
- Light and dark themes, remembered per browser (the toggle sits in the header;
  the first visit follows the OS preference).
- **One shared password, off by default.** Set `WORKLOG_PASSWORD` to require a
  login; binding beyond loopback without it refuses to start. There are no
  accounts and no roles — the password is a shield for the link, not an
  access-control system.

## Install and run

```bash
cd /home/giuseppe/melt-proj/speecheval-worklog
uv venv .venv && source .venv/bin/activate      # or any Python ≥ 3.10
uv pip install -r requirements.txt

python app.py                       # uses worklog.yaml, 127.0.0.1:8765
python app.py --root /mnt/scratch-artemis/giuseppe/melt-data/eval-runs \
              --cache /mnt/scratch-artemis/giuseppe/worklog/worklog.sqlite \
              --port 8765
WORKLOG_PASSWORD=… python app.py --host 0.0.0.0   # shared: login required
```

For production, run it under gunicorn with the helper script:

```bash
WORKLOG_PASSWORD=… ./scripts/serve_prod.sh
```

It reads `worklog.yaml` (overridable with `WORKLOG_CONFIG`), sources
`$HOME/worklog/worklog.env` when present (override with `WORKLOG_ENV_FILE`),
and defaults to the deployed paths: logs under `$HOME/melt-data/eval-runs`,
cache at `$HOME/worklog/worklog.sqlite`, port `8765`, and output appended to
`$HOME/worklog/run.log`. `WORKLOG_ROOT`/`WORKLOG_ROOTS`, `WORKLOG_CACHE`,
`WORKLOG_HOST`, `WORKLOG_PORT` and `WORKLOG_PASSWORD` override those values.
The default is one gthread worker with 8 threads, because the background
scanner and login throttle live in-process; tune with `WORKLOG_WORKERS`,
`WORKLOG_THREADS` and `WORKLOG_TIMEOUT` if needed.

Without `WORKLOG_PASSWORD` the bind address must stay on loopback
(`127.0.0.1`, `localhost`, `::1`); a non-loopback host without one exits with a
message instead of serving openly.

The cache defaults to `/mnt/scratch-artemis/giuseppe/worklog/worklog.sqlite`
(`$WORKLOG_CACHE` overrides), never `$HOME`: the scanner rewrites it every
interval and the repo checkout lives on GlusterFS.

Sharing: `--host 0.0.0.0` plus an SSH tunnel or a reverse proxy, with
`WORKLOG_PASSWORD` set. The login cookie lasts seven days and **Sign out** sits
in the header. Five failed attempts from one address in ten minutes are
throttled; the counter is per process, and behind a reverse proxy the address it
sees is the proxy's. The password does not encrypt traffic: on an untrusted
network still use an SSH tunnel or an HTTPS reverse proxy.

## Configuration

`worklog.yaml`:

| key | meaning |
| --- | --- |
| `roots` | directories whose direct children are campaign folders (`<root>/<campaign>/logs/...`) |
| `include` | campaign-folder globs, e.g. `["speechval-*"]` |
| `ignore` | path-part globs to skip (`**/smoke-limit*/**`, packs, …) |
| `campaigns` | optional per-folder overrides: `{folder: glob, campaign?: name, split?: validation\|test}`; first match wins, `dev` aliases `validation`; does not change discovery |
| `variants` | `{campaign: glob, label}`: campaigns (by folder or name) that re-run a model; `label` goes into the model name before `step-<n>`, giving the re-run its own rows and trend identity |
| `cache` | SQLite path (`${VAR}` and `~` expand) |
| `port`, `host` | bind address; loopback by default |
| `interval_seconds` | background rescan period (the page polls every 10 s) |
| `aggregate` | `macro` (equal weight per language) or `weighted` (by sample count) |
| `families` | matrix columns: `{name, task, benchmarks, direction?}` |
| `metrics` | display label and `lower` direction per metric key |
| `headline` | the metric a matrix cell shows per task |
| `trends.lineages` | trend lines: `{id?, name, match: regex or [regex, ...]}` over model names |
| `trends.default_metrics` | per-task trend metric override, e.g. `{st: metricx}` |

`WORKLOG_PASSWORD` is an environment variable, not a config key: this repository
is public and `worklog.yaml` is committed. The only paths reachable without a
session are `/login` and `/static/*` (the page shell and vendored libraries);
everything else, including `/api/*` and `/inspect`, needs the password.

Add a new campaign: drop its folder under a root and let `include` match it. Add
a new benchmark: add its `melteval_benchmark` id to a family's `benchmarks` (and
set `direction: xen|enx` if one benchmark carries both directions, as
EuroparlST does). No code change.

Campaigns are distinct evaluation revisions, not retries of one another. Within
one campaign the newest successful log per `(campaign, model, benchmark, slice)`
wins; every campaign stays in the campaign selector even when a newer campaign
reuses its model names. With **All** selected, duplicate copies of the same
model/benchmark/slice across campaigns collapse to the newest success so old and
new numbers are never double-counted or averaged; selecting a campaign shows
that campaign's own per-campaign winners. The same scope is available through
`?campaign=` on `/api/snapshot`, `/api/trends` and `/api/trends/languages`.

A re-run that logs the *same* model name as the original (the `-legacyfix`
campaigns) would be collapsed into it by that rule. A `variants` entry prevents
this by renaming the re-run's rows, e.g.
`fondue-anneal-synth-legacyfix-step-67000`. The inspector still shows what the
log itself recorded.

Auto-discovery remains the default: matched folders are scanned, campaign names
come from log metadata (else the folder name), and dev/test split is inferred
from benchmark ids. An optional `campaigns:` block in `worklog.yaml` overrides
either per folder without making the list authoritative:

```yaml
campaigns:
  - folder: "speechval-cohere"        # fnmatch over the campaign folder name
    campaign: speechval-cohere        # optional; overrides metadata/folder
    split: validation                 # optional; validation (or dev) / test
```

Rules are first-match-wins and only override metadata; `roots`/`include`/`ignore`
still decide which folders are ingested. Changing a rule bumps the cached
content so snapshots rebuild without waiting for log files to change.

Each table has its own **metric selector** (BLEU, chrF, spBLEU, MetricX, …),
and slices whose benchmark is not in `worklog.yaml` are listed under
**Unclassified** with their log path instead of vanishing.

The same tables cover `audio_mcq` benchmarks (for example PolySpeech): accuracy
and unresolved rates render as percentages, and the drill-down and heatmap use
one column per language.

The matrix cell is the **macro average of the per-slice values** for that
model and family (or sample-weighted with `aggregate: weighted`), labelled with
`scored/present`. ST defaults to **MetricX**; a family that never ran that
scorer (for example MCIF ST, which reports BLEU/chrF/COMET) falls back to the
first configured metric it does report, and its column header names that metric.
Hovering (or keyboard-focusing) a column header shows the real benchmark ids and
slice names behind the friendly label—for example `mcif-chunked-asr` and its
`chunked_asr-mcif-short-*` slices under **MCIF ASR**. The drill-down shows the
per-slice corpus figures, which are the numbers to
quote. A cell is `–` when nothing ran, `…` when the slices are scored but their
post-scorer has not run yet, and `*` when only part of the family is scored.

### Trends

`/trends` answers "which checkpoint should we merge?" from the same cache. Each
line is a configured **lineage** (`trends.lineages`), not a campaign: model
names match a regex (or list of regexes), and every base matching one entry
lands on one line. Campaign renames therefore do not move a line; a model-name
rename is absorbed by adding a pattern to the existing entry, and an unmatched
lineage still appears with a derived label. Bare `step-108000` names fold into a
single `step` base, while `eurollm-speech-16n-step-…` stays its own lineage.
The **Campaign** selector scopes the page (and its Languages tab) to one
campaign; **All** uses the same newest-success-per-model/slice default as the
results page, while an explicit campaign shows that campaign's own numbers even
when another campaign reuses the same model names, lineage ids and steps.

The page shows one line per lineage over checkpoint steps, one panel per
benchmark family, grouped by task, with best and worst points marked in each
metric's own direction. **Progress %** is the default x-axis; **Step** switches
to absolute checkpoints. ST defaults to **MetricX** on the matrix and trends
(`headline.st` and `trends.default_metrics`). The **checkpoint
leaderboard** ranks every checkpoint across the benchmarks it covered (mean
rank, with coverage shown), ignores lineages you have hidden, and pins a chosen
checkpoint as a vertical line on every panel. It shows the top five until you
ask for the rest. The **Languages** tab loads one benchmark at a time and lists
its weakest languages now and the biggest regressions from each language's own
best, with the step where the final sustained drop starts. Tune the regression
threshold and list size there.

### Inspecting a run

`/inspect?run=<id>` opens one log in the browser: the slice's setup (prompt
style, instruction text and the instruction file it came from, format spec,
effective generate config, model args, declared scorers, package versions),
the aggregate scores, and paged per-sample cards — id, WER, time, issue flags
(`error`, `empty`, `truncated`, `preamble`), reference, the normalized answer
the metric used, the raw completion, the rendered prompt, and collapsible
messages/scores/metadata. Reach it from the **Inspect** column of the matrix
drill-down or from any run-feed row; the back link returns to the filters the
link came from.

The limits are the honest ones. Audio is a pointer, not playback — playing it
would mean depending on lhotse and the corpora, which this app does not. When
a checkpoint's chat template is applied inside the provider, the templated
prompt is not in the log, and the page says so rather than pretending the
bare messages are what the model saw. A log over 256 MB is refused with a
clear error, not parsed into memory.

What the page shows comes from a JSONL digest per log cached under
`<cache parent>/samples`: pure cache, rebuildable from the log, safe to delete
entirely. A rebuild names the sidecar by the log's `(mtime, size)` and schema
version, so a changed log never serves a stale digest and the superseded files
for that log are dropped; after each fresh build the directory is also pruned
to a 1 GB budget, oldest sidecars first (a failed sweep is ignored — it can
never fail a request). `run`, `q`, `sort`, `filter` and `offset` all live in
the URL, so any page of samples is linkable as-is.

## Sharing the logs on HuggingFace

`scripts/export_hf.py` builds a trimmed, gzipped mirror of the logs the
dashboard reads and moves it through an HF dataset repo. Trimmed means: every
top-level log key and each sample's input/target/output/scores/messages/
metadata are kept; only `events`, `events_data`, `attachments` and `history`
are dropped, and per-sample `error` text is capped at 2,000 chars
(`--keep-errors` keeps it whole). The mirror is usually ~1-2% of the raw tree.

```bash
# build from worklog.yaml's roots/include (skips symlinked campaigns)
python scripts/export_hf.py export --out /mnt/scratch-artemis/giuseppe/worklog-hf/export

# check it, then upload (HF_TOKEN is read from the environment)
python scripts/export_hf.py verify --dir /mnt/scratch-artemis/giuseppe/worklog-hf/export
HF_TOKEN=hf_… python scripts/export_hf.py upload \
    --out /mnt/scratch-artemis/giuseppe/worklog-hf/export --repo <user>/<dataset>
# optional: --dry-run, --private, --follow-links

# on the destination server: restore an uncompressed tree for the worklog
python scripts/export_hf.py download --repo <user>/<dataset> --dest <dir>
```

The mirror is `data/<campaign>/logs/.../<log>.json.gz` plus `manifest.json`
(sha256 per file, trim policy, skipped links) and a generated `README.md`
dataset card. Upload **merges** the root manifest and card with what the repo
already holds (union by log path), so uploading a partial export never hides
earlier files from `download`; `--replace-manifest` overwrites them instead
(only for a full re-upload). Upload commits once per campaign folder, so a
failed upload resumes over what already landed. `download` verifies every file against the
manifest and restores `<dest>/<root name>/<campaign>/logs/...` — point the
destination `worklog.yaml`'s `roots` at `<dest>/<root name>`. Upload and
download need `huggingface_hub` (`uv pip install huggingface_hub`); `export`
and `verify` use only the standard library.

## Development

```bash
uv pip install -r requirements-dev.txt
pytest tests -q
```

The browser tests (`tests/test_ui.py`) skip without Playwright. Chromium needs
the system libraries `playwright install-deps` installs; on artemis they are
staged without root:

```bash
mkdir -p /tmp/opencode/pwlibs /tmp/opencode/debs && cd /tmp/opencode/debs
apt-get download libasound2 libatk1.0-0 libatk-bridge2.0-0 libatspi2.0-0 \
    libgbm1 libxcomposite1 libxdamage1 libxfixes3 libxkbcommon0 libxrandr2 \
    libxrender1 libxext6 libxi6 libxtst6 libcairo2 libpango-1.0-0 \
    libpangocairo-1.0-0 libfontconfig1 libgdk-pixbuf-2.0-0 \
    libwayland-server0 libxcb-randr0
for d in *.deb; do dpkg-deb -x "$d" /tmp/opencode/pwlibs; done
export LD_LIBRARY_PATH=$(find /tmp/opencode/pwlibs -type d -name '*-linux-gnu' | tr '\n' ':')
pytest tests -q
```

ECharts is vendored under `worklog/static/vendor/` (no CDN at runtime);
`scripts/vendor.sh` re-downloads the pinned version.

## Layout

```
app.py                  entry point
worklog/config.py       YAML config, defaults, metric/family lookups
worklog/scanner.py      inspect log -> one flat row
worklog/store.py        SQLite cache, duplicate policy
worklog/views.py        family matching, aggregation, snapshot payload
worklog/trends.py       lineage folding, trend panels, language onset, leaderboard feed
worklog/samples.py      one log -> per-sample digest, sidecar cache
worklog/auth.py         single-password login, session guard, login throttle
worklog/app.py          Flask routes + scanner thread
worklog/static/         page, style, matrix.js, charts.js, trends.js, feed.js, app.js
tests/                  unit + API + headless-browser tests
```
