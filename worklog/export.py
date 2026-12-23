"""Export the dashboard's logs as a gzipped mirror, and move it through HF.

The inspect logs carry far more than the worklog shows: every sample's event
stream, its attachments and its agent history. This module writes a mirror
that keeps everything the dashboard reads — top-level metadata, results,
stats and status, and each sample's input/target/output/scores/messages —
and drops only the four sample keys listed in ``DROP_SAMPLE_KEYS``. Per-sample
``error`` text is capped by default because retry storms can carry hundreds of
megabytes of it (see ``error_chars``).

Layout, both on disk and in the dataset repo::

    manifest.json          counts, hashes and the trim policy
    README.md              the dataset card, generated
    data/<campaign>/logs/…/<log>.json.gz

HuggingFace is an optional dependency: the upload and download helpers import
``huggingface_hub`` lazily, so the export itself needs nothing beyond the
standard library.
"""

from __future__ import annotations

import fnmatch
import gzip
import hashlib
import io
import json
import sys
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from .scanner import ignored_path

FORMAT_VERSION = 1
DROP_SAMPLE_KEYS = ("events", "events_data", "attachments", "history")
DEFAULT_ERROR_CHARS = 2000
_MANIFEST = "manifest.json"
_README = "README.md"


def trim_log(log: dict, *, error_chars: int | None = DEFAULT_ERROR_CHARS) -> dict:
    """One log with event streams, attachments and history dropped from its samples.

    Every top-level key is kept. Per sample, the dashboard's inspector reads
    input/target/output/scores/messages/metadata/error, so those stay; only
    the keys in :data:`DROP_SAMPLE_KEYS` go. A string ``error`` longer than
    *error_chars* is truncated (``None`` keeps it whole).
    """
    samples = log.get("samples")
    if not isinstance(samples, list):
        return log
    trimmed = dict(log)
    kept: list[dict] = []
    for sample in samples:
        if not isinstance(sample, dict):
            kept.append(sample)
            continue
        entry = {key: value for key, value in sample.items() if key not in DROP_SAMPLE_KEYS}
        error = entry.get("error")
        if error_chars is not None and isinstance(error, str) and len(error) > error_chars:
            entry["error"] = error[:error_chars]
        kept.append(entry)
    trimmed["samples"] = kept
    return trimmed


def sha256_file(path: Path) -> str:
    """The hex digest of one file, read in chunks so big logs never sit in RAM."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _campaigns(root: Path, include: Iterable[str], ignore: Iterable[str]) -> Iterable[Path]:
    """Every campaign folder under *root* matching the include globs, ignores applied."""
    if not root.is_dir():
        return
    for campaign in sorted(root.iterdir()):
        if not campaign.is_dir():
            continue
        if not any(fnmatch.fnmatch(campaign.name, pat) for pat in include):
            continue
        if any(fnmatch.fnmatch(str(campaign), pat) for pat in ignore):
            continue
        yield campaign


def _export_one(task: tuple[str, str, str, int | None]) -> dict | None:
    """Trim, gzip and hash one log; the worker for both serial and parallel runs.

    The campaign-relative path is computed by the caller, so a campaign that is
    a symlink to another tree never has to be resolved (and cannot escape the
    mirror's layout).
    """
    source, out, source_relative, error_chars = task
    src = Path(source)
    try:
        raw = src.read_bytes()
        log = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return None
    trimmed = trim_log(log, error_chars=error_chars)
    body = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=body, mtime=0) as gz:
        gz.write(json.dumps(trimmed, separators=(",", ":")).encode())
    target = Path(out) / "data" / f"{source_relative}.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body.getvalue())
    return {
        "path": source_relative,
        "gz": str(target.relative_to(out)),
        "sha256": sha256_file(target),
        "bytes": target.stat().st_size,
        "raw_bytes": len(raw),
    }


def mirror_dir(out: Path, root: Path, roots: list[Path]) -> Path:
    """Where one root's mirror goes under *out*.

    Several roots each get a subdirectory named after the root, keeping their
    manifests separate. Two roots with the same basename (two ``eval-runs``
    trees) would collide silently, so that is refused: export one at a time and
    let ``upload_export`` merge the manifests instead.
    """
    if len(roots) < 2:
        return Path(out)
    names = [r.name for r in roots]
    if len(set(names)) != len(names):
        raise ValueError(
            f"roots share a basename {sorted(names)}; their mirrors would collide -- "
            "export one root per run and let upload merge the manifests"
        )
    return Path(out) / root.name


def export_tree(
    root: Path,
    out: Path,
    *,
    include: Iterable[str] = ("*",),
    ignore: Iterable[str] = (),
    jobs: int = 1,
    error_chars: int | None = DEFAULT_ERROR_CHARS,
    follow_links: bool = False,
) -> dict:
    """Mirror *root* into *out* as ``data/**/*.json.gz`` plus a manifest and card.

    Logs that are not valid JSON are skipped and left out of the manifest, so a
    half-written log never poisons the export. Campaigns that are symlinks are
    skipped unless *follow_links* is set — a shared scratch tree routinely links
    other people's runs, and publishing those is not this tool's call.
    Returns the manifest dict (also written to ``<out>/manifest.json``).
    """
    root, out = Path(root), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    sources: list[tuple[Path, str]] = []
    skipped_links: list[str] = []
    for campaign in _campaigns(root, include, ignore):
        if campaign.is_symlink() and not follow_links:
            skipped_links.append(campaign.name)
            continue
        for path in sorted(campaign.rglob("*.json")):
            if ignored_path(path, tuple(ignore)):
                continue
            sources.append((path, path.relative_to(root).as_posix()))
    tasks = [(str(path), str(out), rel, error_chars) for path, rel in sources]
    if jobs > 1 and len(tasks) > 1:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(_export_one, tasks))
    else:
        results = [_export_one(task) for task in tasks]
    files = [entry for entry in results if entry is not None]
    _prune_stale(out, {entry["gz"] for entry in files})

    manifest = {
        "format": FORMAT_VERSION,
        "generator": f"worklog-export/{FORMAT_VERSION}",
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "root": str(root),
        "include": list(include),
        "ignore": list(ignore),
        "dropped_sample_keys": list(DROP_SAMPLE_KEYS),
        "error_chars": error_chars,
        "follow_links": follow_links,
        "skipped_links": skipped_links,
        "files": files,
        "counts": {
            "files": len(files),
            "bytes": sum(entry["bytes"] for entry in files),
            "raw_bytes": sum(entry["raw_bytes"] for entry in files),
        },
    }
    write_manifest(out, manifest)
    write_readme(out, manifest)
    return manifest


def _prune_stale(out: Path, keep: set[str]) -> None:
    """Delete mirrors from earlier runs whose source log no longer exists."""
    data = Path(out) / "data"
    if not data.is_dir():
        return
    for target in data.rglob("*.json.gz"):
        if str(target.relative_to(out)) not in keep:
            target.unlink()
    for directory in sorted((path for path in data.rglob("*") if path.is_dir()), reverse=True):
        if not any(directory.iterdir()):
            directory.rmdir()


def write_manifest(out: Path, manifest: dict) -> None:
    """Write the manifest with stable formatting."""
    (Path(out) / _MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")


def write_readme(out: Path, manifest: dict) -> None:
    """Write the dataset card that explains what this mirror is."""
    (Path(out) / _README).write_text(render_readme(manifest))


def render_readme(manifest: dict) -> str:
    """The dataset card for *manifest*: what was trimmed and what it covers."""
    counts = manifest["counts"]
    ratio = counts["bytes"] / counts["raw_bytes"] if counts["raw_bytes"] else 0.0
    roots = "\n".join(f"- source root: `{r}`" for r in manifest.get("roots") or [manifest["root"]])
    card = f"""# SpeechEval worklog logs (trimmed)

A mirror of inspect evaluation logs shaped for the SpeechEval worklog
dashboard. Every log keeps its top-level metadata/results/stats/status and each
sample's input, target, output, scores, messages and metadata; only the
per-sample event stream, attachments and agent history are dropped
({", ".join(manifest["dropped_sample_keys"])}). Per-sample error text is
{"kept whole" if manifest["error_chars"] is None else f"capped at {manifest['error_chars']} characters"}.

{roots}
- campaign globs: `{", ".join(manifest["include"])}`
- files: {counts["files"]:,}
- size: {counts["bytes"] / 1e9:.2f} GB gzipped (from {counts["raw_bytes"] / 1e9:.1f} GB raw, {ratio:.0%})

Layout: `data/<campaign>/logs/.../<log>.json.gz`, plus `manifest.json`
(sha256 per file) and this card.

Download and restore a local, uncompressed mirror the dashboard can read:

```bash
python scripts/export_hf.py download --repo <user>/<dataset> --dest <dir>
```

The restored tree is `<dir>/<root name>/<campaign>/logs/...`; point the
worklog's `roots` at `<dir>/<root name>` (or set `WORKLOG_CACHE` elsewhere and
warm the cache once).
"""
    return card


def verify_export(out: Path, *, allow_missing: bool = False) -> list[str]:
    """Check every manifest file exists and matches its sha256; empty means clean.

    *allow_missing* ignores entries absent from the tree (used on download to
    tolerate a stale remote manifest) while still reporting corrupt files.
    """
    out = Path(out)
    manifest_path = out / _MANIFEST
    if not manifest_path.exists():
        return [f"missing: {_MANIFEST}"]
    manifest = json.loads(manifest_path.read_text())
    problems: list[str] = []
    for entry in manifest.get("files", []):
        target = out / entry["gz"]
        if not target.exists():
            if not allow_missing:
                problems.append(f"missing: {entry['gz']}")
        elif sha256_file(target) != entry["sha256"]:
            problems.append(f"corrupt: {entry['gz']}")
    return problems


def _remote_manifest(hub: object, repo_id: str, token: str | None) -> dict | None:
    """The manifest already in the dataset repo, or ``None`` for an empty repo."""
    try:
        from huggingface_hub.utils import EntryNotFoundError
    except ImportError:  # the injected hub in tests raises FileNotFoundError
        EntryNotFoundError = FileNotFoundError
    try:
        path = hub.hf_hub_download(repo_id=repo_id, filename=_MANIFEST, repo_type="dataset", token=token)
    except (EntryNotFoundError, FileNotFoundError):
        return None
    return json.loads(Path(path).read_text())


def merge_manifests(remote: dict, local: dict) -> dict:
    """Union of two manifests by log path; the new export wins a path it lists.

    A repo accumulates uploads, so the root manifest must describe all of them:
    replacing it with a partial export's manifest makes ``download`` silently
    skip every file the new manifest does not mention. Policy fields (trim rules,
    include globs) come from the newer manifest; the two roots must restore to the
    same directory (same basename), because entry paths are root-relative. The
    real origins are kept in ``roots``.
    Raises:
        ValueError: When the roots restore to different directories.
    """
    remote_base = Path(remote.get("root") or "").name
    local_base = Path(local.get("root") or "").name
    if remote_base != local_base:
        raise ValueError(
            f"manifest roots restore to different trees ({remote_base!r} vs {local_base!r}); "
            "refusing to merge, pass --replace-manifest to overwrite"
        )
    by_path = {entry["path"]: entry for entry in remote.get("files", [])}
    by_path.update({entry["path"]: entry for entry in local.get("files", [])})
    files = [by_path[path] for path in sorted(by_path)]
    merged = dict(local)
    merged["files"] = files
    merged["counts"] = {
        "files": len(files),
        "bytes": sum(entry["bytes"] for entry in files),
        "raw_bytes": sum(entry["raw_bytes"] for entry in files),
    }
    merged["roots"] = sorted({remote["root"], local["root"]})
    shared = {entry["path"].split("/", 1)[0] for entry in remote.get("files", [])} & {
        entry["path"].split("/", 1)[0] for entry in local.get("files", [])
    }
    if shared:
        print(
            f"warning: {len(shared)} campaign(s) exist in both roots and take the newer "
            f"files: {', '.join(sorted(shared)[:5])}",
            file=sys.stderr,
        )
    return merged


def _hub() -> object:
    """Import ``huggingface_hub`` on demand, with an install hint."""
    try:
        import huggingface_hub
    except ImportError as error:  # pragma: no cover - exercised by the missing-dep CLI path
        raise SystemExit(
            "huggingface_hub is not installed; run `uv pip install huggingface_hub` "
            "or `pip install huggingface_hub` in this environment."
        ) from error
    return huggingface_hub.HfApi()


def upload_export(
    out: Path,
    repo_id: str,
    *,
    token: str | None = None,
    private: bool = False,
    hub: object | None = None,
    replace_manifest: bool = False,
) -> None:
    """Upload the mirror to a dataset repo, one commit per campaign folder.

    The root manifest and card are merged with what the repo already holds
    (union by log path), so uploading a partial export never hides the files
    already there from ``download``. *replace_manifest* overwrites them instead.
    The manifest is uploaded first and the data folders one commit each, so a
    failed upload resumes over the campaigns that already landed.
    """
    out = Path(out)
    manifest = out / _MANIFEST
    if not manifest.exists():
        raise SystemExit(f"no manifest at {manifest}; run `export` first")
    hub = hub or _hub()
    hub.create_repo(repo_id, repo_type="dataset", exist_ok=True, token=token, private=private)
    uploads = {_MANIFEST: out / _MANIFEST, _README: out / _README}
    temporary: list[Path] = []
    if not replace_manifest:
        remote = _remote_manifest(hub, repo_id, token)
        if remote is not None:
            try:
                merged = merge_manifests(remote, json.loads(manifest.read_text()))
            except ValueError as error:
                raise SystemExit(str(error)) from error
            merged_path = out / f".{_MANIFEST}.upload"
            merged_path.write_text(json.dumps(merged, indent=2) + "\n")
            card_path = out / f".{_README}.upload"
            card_path.write_text(render_readme(merged))
            uploads = {_MANIFEST: merged_path, _README: card_path}
            temporary = [merged_path, card_path]
    try:
        for campaign in sorted((out / "data").iterdir()):
            if campaign.is_dir():
                hub.upload_folder(
                    folder_path=str(campaign),
                    path_in_repo=f"data/{campaign.name}",
                    repo_id=repo_id,
                    repo_type="dataset",
                    token=token,
                    commit_message=f"worklog export: {campaign.name}",
                )
        # Publish the manifest last so an interrupted upload never advertises
        # campaign files that have not landed in the repo yet.
        for name in (_README, _MANIFEST):
            path = uploads.get(name)
            if path is not None and path.exists():
                hub.upload_file(
                    path_or_fileobj=str(path),
                    path_in_repo=name,
                    repo_id=repo_id,
                    repo_type="dataset",
                    token=token,
                    commit_message=f"worklog export: {name}",
                )
    finally:
        for path in temporary:
            path.unlink(missing_ok=True)


def _payload_matches(target: Path, payload: Path) -> bool:
    """True when *target* already holds exactly the bytes in *payload*.

    Streams both files in chunks and compares them, so the answer comes from
    the dataset itself; there is no local state to trust.
    """
    try:
        target.stat()
    except OSError:
        return False
    with gzip.open(payload, "rb") as source, target.open("rb") as current:
        while True:
            chunk = source.read(1 << 20)
            if current.read(len(chunk)) != chunk:
                return False
            if not chunk:
                return True


def restore_base(manifest: dict, dest: Path) -> Path:
    """The single local directory a manifest restores into.

    Entry paths are relative to the source root, and the restore mirrors that
    root's *name* (``<dest>/eval-runs/...``). A merged manifest may carry several
    roots, so they must all name the same directory.
    """
    bases = {Path(r).name for r in manifest.get("roots") or [manifest["root"]]}
    if len(bases) != 1:
        raise SystemExit(f"manifest spans several restore trees: {sorted(bases)}")
    return Path(dest) / bases.pop()


def download_export(
    repo_id: str,
    dest: Path,
    *,
    token: str | None = None,
    hub: object | None = None,
    stats: dict | None = None,
) -> dict:
    """Download the dataset, verify it and restore an uncompressed mirror.

    Restores to ``<dest>/<root name>/<campaign>/logs/...`` — the layout the
    worklog expects — and copies the manifest and card next to it. A log whose
    restored copy already equals the dataset payload is left untouched, so its
    mtime stays put and the worklog's incremental rescan skips it. Returns the
    manifest; when *stats* is given it receives ``restored``/``reused``/``missing``
    counts. Manifest entries absent from the dataset snapshot are warned about
    and skipped; corrupt files still fail verification.
    """
    hub = hub or _hub()
    snapshot = Path(hub.snapshot_download(repo_id, repo_type="dataset", token=token))
    manifest_path = snapshot / _MANIFEST
    if not manifest_path.exists():
        raise SystemExit(f"download failed verification: missing: {_MANIFEST}")
    manifest = json.loads(manifest_path.read_text())
    missing = [
        entry["gz"] for entry in manifest.get("files", [])
        if not (snapshot / entry["gz"]).exists()
    ]
    problems = verify_export(snapshot, allow_missing=True)
    if problems:
        raise SystemExit("download failed verification: " + "; ".join(problems[:5]))
    if missing:
        print(
            f"warning: {len(missing)} manifest file(s) missing from dataset; skipping: "
            + "; ".join(missing[:5]),
            file=sys.stderr,
        )
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    base = restore_base(manifest, dest)
    restored = reused = 0
    for entry in manifest["files"]:
        payload = snapshot / entry["gz"]
        if not payload.exists():
            continue
        target = base / entry["path"]
        if _payload_matches(target, payload):
            reused += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(payload, "rb") as source:
            target.write_bytes(source.read())
        restored += 1
    for name in (_MANIFEST, _README):
        source = snapshot / name
        if source.exists():
            (dest / name).write_text(source.read_text())
    if stats is not None:
        stats.update(restored=restored, reused=reused, missing=len(missing))
    return manifest
