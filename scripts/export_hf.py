"""Export the worklog's logs as a trimmed, gzipped mirror and move it through HF.

Examples::

    # mirror what the dashboard reads (roots/include from worklog.yaml)
    python scripts/export_hf.py export --out /mnt/scratch-artemis/giuseppe/worklog-hf

    # check the mirror against its manifest
    python scripts/export_hf.py verify --dir /mnt/scratch-artemis/giuseppe/worklog-hf

    # upload to a dataset repo (HF_TOKEN from the environment by default)
    python scripts/export_hf.py upload --out /mnt/scratch-artemis/giuseppe/worklog-hf --repo user/name

    # restore an uncompressed tree on the destination server
    python scripts/export_hf.py download --repo user/name --dest /mnt/scratch-artemis/giuseppe/worklog-hf-local

The token is read from ``--token-env`` (default ``HF_TOKEN``) and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from worklog import export
from worklog.config import load_config


def _token(args: argparse.Namespace) -> str | None:
    value = os.environ.get(args.token_env)
    if not value:
        print(f"note: {args.token_env} is not set; relying on a cached HF login", file=sys.stderr)
    return value


def _export(args: argparse.Namespace) -> int:
    roots = [Path(r) for r in args.root] if args.root else [Path(r) for r in load_config().roots]
    include = args.include or list(load_config().include)
    ignore = args.ignore or list(load_config().ignore)
    total = 0
    for root in roots:
        try:
            out = export.mirror_dir(Path(args.out), root, roots)
        except ValueError as error:
            raise SystemExit(str(error)) from error
        print(f"exporting {root} (include {', '.join(include)}) -> {out}")
        manifest = export.export_tree(
            root,
            out,
            include=include,
            ignore=ignore,
            jobs=args.jobs,
            error_chars=None if args.keep_errors else export.DEFAULT_ERROR_CHARS,
            follow_links=args.follow_links,
        )
        if manifest["skipped_links"]:
            print(
                f"  skipped {len(manifest['skipped_links'])} symlinked campaign(s) "
                f"(pass --follow-links to include them): {', '.join(manifest['skipped_links'][:5])}"
                + (" …" if len(manifest["skipped_links"]) > 5 else "")
            )
        counts = manifest["counts"]
        print(
            f"  {counts['files']:,} logs, {counts['bytes'] / 1e9:.2f} GB gzipped "
            f"from {counts['raw_bytes'] / 1e9:.1f} GB raw"
        )
        total += counts["files"]
    print(f"done: {total:,} logs")
    return 0


def _verify(args: argparse.Namespace) -> int:
    problems = export.verify_export(Path(args.dir))
    if not problems:
        print("manifest verified: every file matches its sha256")
        return 0
    print(f"{len(problems)} problem(s):")
    for problem in problems[:20]:
        print(f"  {problem}")
    return 1


def _upload(args: argparse.Namespace) -> int:
    out = Path(args.out)
    manifest_path = out / "manifest.json"
    if not manifest_path.exists():
        print(f"no manifest at {manifest_path}; run `export` first", file=sys.stderr)
        return 2
    if args.dry_run:
        manifest = json.loads(manifest_path.read_text())
        campaigns = sorted({entry["path"].split("/", 1)[0] for entry in manifest["files"]})
        print(
            f"would upload {manifest['counts']['files']:,} logs "
            f"({manifest['counts']['bytes'] / 1e9:.2f} GB) in {len(campaigns)} campaign commit(s) to {args.repo}"
        )
        for campaign in campaigns:
            print(f"  data/{campaign}")
        return 0
    token = _token(args)
    export.upload_export(
        out, args.repo, token=token, private=args.private, replace_manifest=args.replace_manifest
    )
    print(f"uploaded {args.repo}")
    return 0


def _download(args: argparse.Namespace) -> int:
    token = _token(args)
    stats: dict = {}
    manifest = export.download_export(args.repo, Path(args.dest), token=token, stats=stats)
    root = export.restore_base(manifest, Path(args.dest))
    print(
        f"restored {manifest['counts']['files']:,} logs under {root} "
        f"({stats['restored']:,} written, {stats['reused']:,} unchanged, "
        f"{stats.get('missing', 0):,} missing)"
    )
    print(f"point worklog.yaml roots at: {root}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("export", help="build the trimmed gzipped mirror + manifest")
    p.add_argument("--root", action="append", help="source root (default: worklog.yaml roots)")
    p.add_argument("--out", required=True, help="mirror directory to write")
    p.add_argument("--include", action="append", help="campaign glob(s); default: worklog.yaml include")
    p.add_argument("--ignore", action="append", help="path glob(s) to skip; default: worklog.yaml ignore")
    p.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1), help="worker processes")
    p.add_argument("--keep-errors", action="store_true", help="keep full per-sample error text")
    p.add_argument("--follow-links", action="store_true", help="include campaigns that are symlinks")
    p.set_defaults(func=_export)

    p = sub.add_parser("verify", help="check the mirror against its manifest")
    p.add_argument("--dir", required=True)
    p.set_defaults(func=_verify)

    p = sub.add_parser("upload", help="upload the mirror to an HF dataset repo")
    p.add_argument("--out", required=True)
    p.add_argument("--repo", required=True, help="USER/NAME")
    p.add_argument("--token-env", default="HF_TOKEN")
    p.add_argument("--private", action="store_true")
    p.add_argument(
        "--replace-manifest",
        action="store_true",
        help="overwrite the repo's manifest/card instead of merging them (drops files from restore)",
    )
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=_upload)

    p = sub.add_parser("download", help="download and restore an uncompressed mirror")
    p.add_argument("--repo", required=True, help="USER/NAME")
    p.add_argument("--dest", required=True)
    p.add_argument("--token-env", default="HF_TOKEN")
    p.set_defaults(func=_download)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
