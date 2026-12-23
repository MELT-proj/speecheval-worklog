"""The HF export: trim one log, mirror a tree, upload and download it."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from worklog import export


def _log(samples=2, error=None):
    return {
        "version": 1,
        "status": "success",
        "eval": {"task": "asr"},
        "metadata": {"melteval_benchmark": "b"},
        "results": {"scores": [{"metrics": {"corpus_wer_raw": {"value": 0.1}}}]},
        "samples": [
            {
                "id": f"s{i}",
                "input": "clip.wav",
                "output": {"completion": "hello"},
                "scores": {"asr_scorer": {"value": {"wer_errors": 1, "ref_words": 2}}},
                "events": [{"big": "x" * 100}],
                "events_data": {"big": "y" * 100},
                "attachments": {"audio/wav": "z" * 100},
                "history": [{"turn": 1}],
                "error": error,
            }
            for i in range(samples)
        ],
    }


def test_trim_drops_event_streams_but_keeps_the_metrics_and_completions():
    trimmed = export.trim_log(_log())
    sample = trimmed["samples"][0]
    assert trimmed["results"] == _log()["results"]
    assert sample["output"] == {"completion": "hello"}
    assert sample["scores"] == _log()["samples"][0]["scores"]
    for dropped in ("events", "events_data", "attachments", "history"):
        assert dropped not in sample


def test_trim_caps_the_error_text_unless_asked_to_keep_it():
    long_error = "x" * 5000
    capped = export.trim_log(_log(error=long_error), error_chars=2000)
    assert len(capped["samples"][0]["error"]) < len(long_error)
    assert capped["samples"][0]["error"].startswith("x" * 2000)
    kept = export.trim_log(_log(error=long_error), error_chars=None)
    assert kept["samples"][0]["error"] == long_error


def _write_log(root: Path, campaign: str, rel: str, data: dict) -> Path:
    path = root / campaign / "logs" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def test_export_tree_writes_gzipped_mirror_and_a_verifiable_manifest(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "keep-me", "m/b/s/a.json", _log())
    _write_log(root, "skip-me", "m/b/s/b.json", _log())
    out = tmp_path / "out"
    manifest = export.export_tree(root, out, include=["keep-me"], jobs=1)

    mirrored = out / "data" / "keep-me" / "logs" / "m" / "b" / "s" / "a.json.gz"
    assert mirrored.exists() and not (out / "data" / "skip-me").exists()
    with gzip.open(mirrored, "rt") as handle:
        payload = json.loads(handle.read())
    assert "events" not in payload["samples"][0]
    assert payload["results"] == _log()["results"]

    on_disk = json.loads((out / "manifest.json").read_text())
    assert on_disk == manifest
    assert manifest["counts"]["files"] == 1
    entry = manifest["files"][0]
    assert entry["path"] == "keep-me/logs/m/b/s/a.json"
    assert entry["sha256"] == export.sha256_file(mirrored)
    assert entry["raw_bytes"] == (root / "keep-me" / "logs" / "m" / "b" / "s" / "a.json").stat().st_size
    assert export.verify_export(out) == []


def test_verify_reports_a_corrupted_file(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "c", "m/b/s/a.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    target = out / "data" / "c" / "logs" / "m" / "b" / "s" / "a.json.gz"
    target.write_bytes(b"not the file")
    assert export.verify_export(out) == [f"corrupt: {target.relative_to(out)}"]


class FakeHub:
    """Records the calls the upload/download layer makes; no network."""

    def __init__(self, snapshot=None, remote_manifest=None):
        self.snapshot = snapshot
        self.remote_manifest = remote_manifest
        self.calls = []

    def create_repo(self, repo_id, **kwargs):
        self.calls.append(("create_repo", repo_id, kwargs))

    def hf_hub_download(self, repo_id, filename, **kwargs):
        if self.remote_manifest is None:
            raise FileNotFoundError(filename)
        self.calls.append(("hf_hub_download", filename, kwargs))
        return str(self.remote_manifest)

    def upload_file(self, path_or_fileobj, path_in_repo, **kwargs):
        content = Path(path_or_fileobj).read_text()
        self.calls.append(("upload_file", path_in_repo, kwargs, content))

    def upload_folder(self, folder_path, path_in_repo, **kwargs):
        self.calls.append(("upload_folder", path_in_repo, kwargs))

    def snapshot_download(self, repo_id, **kwargs):
        self.calls.append(("snapshot_download", repo_id, kwargs))
        return str(self.snapshot)


def test_upload_creates_the_dataset_and_commits_once_per_campaign(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "a", "m/b/s/one.json", _log())
    _write_log(root, "b", "m/b/s/two.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    hub = FakeHub()

    export.upload_export(out, "user/name", token="hf_x", hub=hub)

    assert (
        "create_repo",
        "user/name",
        {"repo_type": "dataset", "exist_ok": True, "token": "hf_x", "private": False},
    ) in hub.calls
    uploaded = [call[1] for call in hub.calls if call[0] != "create_repo"]
    assert "data/a" in uploaded and "data/b" in uploaded
    assert "manifest.json" in uploaded and "README.md" in uploaded
    assert max(uploaded.index("data/a"), uploaded.index("data/b")) < uploaded.index("manifest.json")
    assert uploaded.index("README.md") < uploaded.index("manifest.json")


def test_download_extracts_the_mirror_and_verifies_it(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "c", "m/b/s/a.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    hub = FakeHub(snapshot=out)

    dest = tmp_path / "dest"
    export.download_export("user/name", dest, token="hf_x", hub=hub)

    restored = dest / "runs" / "c" / "logs" / "m" / "b" / "s" / "a.json"
    assert json.loads(restored.read_text())["results"] == _log()["results"]
    assert (dest / "manifest.json").exists()


def test_download_skips_identical_logs_and_rewrites_changed_ones(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "c", "m/b/s/a.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    hub = FakeHub(snapshot=out)
    dest = tmp_path / "dest"

    first: dict = {}
    export.download_export("user/name", dest, token="hf_x", hub=hub, stats=first)
    assert first == {"restored": 1, "reused": 0, "missing": 0}
    target = dest / "runs" / "c" / "logs" / "m" / "b" / "s" / "a.json"
    stamp = target.stat().st_mtime_ns

    second: dict = {}
    export.download_export("user/name", dest, token="hf_x", hub=hub, stats=second)
    assert second == {"restored": 0, "reused": 1, "missing": 0}
    assert target.stat().st_mtime_ns == stamp

    # same-size local edit: the size check passes, the content check must not
    text = target.read_text()
    target.write_text(text.replace("0.1", "0.5", 1))
    assert target.stat().st_size == len(text)

    third: dict = {}
    export.download_export("user/name", dest, token="hf_x", hub=hub, stats=third)
    assert third == {"restored": 1, "reused": 0, "missing": 0}
    assert json.loads(target.read_text())["results"] == _log()["results"]

    # a missing log is restored again
    target.unlink()
    fourth: dict = {}
    export.download_export("user/name", dest, token="hf_x", hub=hub, stats=fourth)
    assert fourth == {"restored": 1, "reused": 0, "missing": 0}
    assert target.exists()


def test_download_skips_manifest_entries_missing_from_the_dataset(tmp_path, capsys):
    root = tmp_path / "runs"
    _write_log(root, "c", "m/b/s/a.json", _log())
    _write_log(root, "c", "m/b/s/gone.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    missing = out / "data" / "c" / "logs" / "m" / "b" / "s" / "gone.json.gz"
    missing.unlink()
    hub = FakeHub(snapshot=out)
    dest = tmp_path / "dest"
    stats: dict = {}

    export.download_export("user/name", dest, token="hf_x", hub=hub, stats=stats)

    assert stats == {"restored": 1, "reused": 0, "missing": 1}
    assert (dest / "runs" / "c" / "logs" / "m" / "b" / "s" / "a.json").exists()
    assert not (dest / "runs" / "c" / "logs" / "m" / "b" / "s" / "gone.json").exists()
    assert "warning" in capsys.readouterr().err.lower()


def test_download_still_rejects_corrupt_files(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "c", "m/b/s/a.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    target = out / "data" / "c" / "logs" / "m" / "b" / "s" / "a.json.gz"
    target.write_bytes(b"not the file")
    hub = FakeHub(snapshot=out)

    with pytest.raises(SystemExit, match="corrupt"):
        export.download_export("user/name", tmp_path / "dest", token="hf_x", hub=hub)


def test_symlinked_campaigns_are_skipped_unless_asked_for(tmp_path):
    root = tmp_path / "runs"
    own = tmp_path / "elsewhere" / "borrowed"
    _write_log(own.parent, "borrowed", "m/b/s/a.json", _log())
    root.mkdir()
    (root / "borrowed").symlink_to(own)
    _write_log(root, "mine", "m/b/s/a.json", _log())

    out = tmp_path / "out"
    manifest = export.export_tree(root, out, include=["*"], jobs=1)
    assert [entry["path"] for entry in manifest["files"]] == ["mine/logs/m/b/s/a.json"]
    assert manifest["skipped_links"] == ["borrowed"]

    followed = export.export_tree(root, tmp_path / "out2", include=["*"], jobs=1, follow_links=True)
    assert {entry["path"].split("/", 1)[0] for entry in followed["files"]} == {"mine", "borrowed"}


def test_re_export_drops_mirrors_of_deleted_logs(tmp_path):
    root = tmp_path / "runs"
    keep = _write_log(root, "c", "m/b/s/keep.json", _log())
    gone = _write_log(root, "c", "m/b/s/gone.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    stale = out / "data" / "c" / "logs" / "m" / "b" / "s" / "gone.json.gz"
    assert stale.exists()
    gone.unlink()
    manifest = export.export_tree(root, out, include=["*"], jobs=1)
    assert not stale.exists()
    assert [entry["path"] for entry in manifest["files"]] == ["c/logs/m/b/s/keep.json"]
    assert keep.exists()


def test_ignored_path_patterns_are_applied_inside_campaigns(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "c", "m/b/s/keep.json", _log())
    packed = root / "c" / "packs" / "make-pack.json"
    packed.parent.mkdir(parents=True)
    packed.write_text(json.dumps({"not": "a log"}))
    out = tmp_path / "out"
    manifest = export.export_tree(root, out, include=["*"], ignore=["**/packs/**"], jobs=1)
    assert [entry["path"] for entry in manifest["files"]] == ["c/logs/m/b/s/keep.json"]


def _remote_manifest(tmp_path, root, entries):
    path = tmp_path / "remote-manifest.json"
    files = [
        {"path": rel, "gz": f"data/{rel}.gz", "sha256": "x" * 64, "bytes": 10, "raw_bytes": 100} for rel in entries
    ]
    path.write_text(
        json.dumps(
            {
                "format": 1,
                "created": "2026-12-01T00:00:00Z",
                "root": str(root),
                "include": ["*"],
                "dropped_sample_keys": list(export.DROP_SAMPLE_KEYS),
                "error_chars": 2000,
                "files": files,
                "counts": {"files": len(files), "bytes": 10 * len(files), "raw_bytes": 100 * len(files)},
            }
        )
    )
    return path


def test_upload_merges_the_remote_manifest_instead_of_replacing_it(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "new", "m/b/s/a.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    remote = _remote_manifest(tmp_path, root, ["old/logs/m/b/s/old.json"])
    hub = FakeHub(remote_manifest=remote)

    export.upload_export(out, "user/name", token="hf_x", hub=hub)

    uploaded = next(call for call in hub.calls if call[0] == "upload_file" and call[1] == "manifest.json")
    manifest = json.loads(uploaded[3])
    assert [entry["path"] for entry in manifest["files"]] == [
        "new/logs/m/b/s/a.json",
        "old/logs/m/b/s/old.json",
    ]
    assert manifest["counts"]["files"] == 2
    card = next(call for call in hub.calls if call[0] == "upload_file" and call[1] == "README.md")[3]
    assert "files: 2" in card
    assert not (out / ".manifest-upload.json").exists()


def test_upload_refuses_to_merge_a_different_source_root(tmp_path):
    root = tmp_path / "runs"
    _write_log(root, "c", "m/b/s/a.json", _log())
    out = tmp_path / "out"
    export.export_tree(root, out, include=["*"], jobs=1)
    remote = _remote_manifest(tmp_path, tmp_path / "elsewhere", ["c/logs/m/b/s/a.json"])
    hub = FakeHub(remote_manifest=remote)

    with pytest.raises(SystemExit, match="replace-manifest"):
        export.upload_export(out, "user/name", token="hf_x", hub=hub)

    export.upload_export(out, "user/name", token="hf_x", hub=hub, replace_manifest=True)
    uploaded = next(call for call in hub.calls if call[0] == "upload_file" and call[1] == "manifest.json")
    assert [entry["path"] for entry in json.loads(uploaded[3])["files"]] == ["c/logs/m/b/s/a.json"]


def _manifest(root, entries, *, created="2026-12-01T00:00:00Z"):
    files = [
        {"path": rel, "gz": f"data/{rel}.gz", "sha256": "x" * 64, "bytes": 10, "raw_bytes": 100} for rel in entries
    ]
    return {
        "format": 1,
        "created": created,
        "root": str(root),
        "include": ["*"],
        "dropped_sample_keys": list(export.DROP_SAMPLE_KEYS),
        "error_chars": 2000,
        "files": files,
        "counts": {"files": len(files), "bytes": 10 * len(files), "raw_bytes": 100 * len(files)},
    }


def test_merge_accepts_roots_that_restore_to_the_same_tree(tmp_path):
    remote = _manifest(tmp_path / "giuseppe" / "eval-runs", ["old/logs/m/b/s/o.json"])
    local = _manifest(tmp_path / "sonal" / "eval-runs", ["new/logs/m/b/s/a.json"])

    merged = export.merge_manifests(remote, local)

    assert [e["path"] for e in merged["files"]] == [
        "new/logs/m/b/s/a.json",
        "old/logs/m/b/s/o.json",
    ]
    assert merged["counts"] == {"files": 2, "bytes": 20, "raw_bytes": 200}
    assert merged["roots"] == sorted({remote["root"], local["root"]})


def test_merge_warns_when_a_campaign_exists_in_both_roots(tmp_path, capsys):
    remote = _manifest(tmp_path / "a" / "eval-runs", ["c/logs/m/b/s/old.json"])
    local = _manifest(tmp_path / "b" / "eval-runs", ["c/logs/m/b/s/new.json"])

    merged = export.merge_manifests(remote, local)

    # union by path: distinct logs from both trees survive, identical paths take the newer
    assert [e["path"] for e in merged["files"]] == [
        "c/logs/m/b/s/new.json",
        "c/logs/m/b/s/old.json",
    ]
    assert "exist in both roots" in capsys.readouterr().err


def test_restore_base_refuses_a_manifest_spanning_several_trees(tmp_path):
    assert export.restore_base({"root": "/x/eval-runs"}, tmp_path) == tmp_path / "eval-runs"
    with pytest.raises(SystemExit, match="several restore trees"):
        export.restore_base({"root": "/x/eval-runs", "roots": ["/x/eval-runs", "/y/other"]}, tmp_path)


def test_mirror_dir_refuses_roots_that_share_a_basename(tmp_path):
    a = tmp_path / "a" / "eval-runs"
    b = tmp_path / "b" / "eval-runs"
    out = tmp_path / "out"
    assert export.mirror_dir(out, a, [a]) == out
    assert export.mirror_dir(out, a, [a, tmp_path / "b" / "other"]) == out / "eval-runs"
    with pytest.raises(ValueError, match="share a basename"):
        export.mirror_dir(out, a, [a, b])


def test_upload_merges_a_second_root_that_restores_to_the_same_name(tmp_path):
    local_root = tmp_path / "sonal" / "eval-runs"
    _write_log(local_root, "new", "m/b/s/a.json", _log())
    out = tmp_path / "out"
    export.export_tree(local_root, out, include=["*"], jobs=1)
    remote_root = tmp_path / "giuseppe" / "eval-runs"
    remote = _remote_manifest(tmp_path, remote_root, ["old/logs/m/b/s/old.json"])
    hub = FakeHub(remote_manifest=remote)

    export.upload_export(out, "user/name", token="hf_x", hub=hub)

    uploaded = next(c for c in hub.calls if c[0] == "upload_file" and c[1] == "manifest.json")
    manifest = json.loads(uploaded[3])
    assert manifest["counts"]["files"] == 2
    assert manifest["roots"] == sorted({str(remote_root), str(local_root)})
    card = next(c for c in hub.calls if c[0] == "upload_file" and c[1] == "README.md")[3]
    assert str(remote_root) in card and str(local_root) in card
