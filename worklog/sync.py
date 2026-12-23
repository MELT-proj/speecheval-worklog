"""Incremental scan: parse only logs whose stat changed since the last pass."""

from __future__ import annotations

from dataclasses import dataclass, replace

from .config import Config
from .scanner import SCAN_VERSION, ScannedRun, UnreadableLog, campaign_folder, iter_log_paths, scan_run
from .store import Store


@dataclass(frozen=True)
class SyncResult:
    """What one pass did: how many logs it parsed, and how many were unreadable."""

    parsed: int
    warnings: int


def sync_store(config: Config, store: Store) -> SyncResult:
    """Bring *store* in line with the logs on disk; return how many were parsed.

    Unchanged files are recognised by ``(path, mtime_ns, size)`` and reused from
    the cache, so a periodic rescan costs a stat per log, not a JSON parse.
    Deleted logs disappear from the store because the incoming set is built only
    from paths that still exist.
    """
    # A scanner or campaign-rule change can alter the rows for unchanged files;
    # never trust cached stats from a previous extraction version, and rewrite
    # every row (skip only the parse, not the upsert) when this pass is a rebuild.
    version_key = f"{SCAN_VERSION}:{config.campaign_fingerprint()}"
    rebuild = store.get_meta("scan_version") != version_key
    known = {} if rebuild else store.stats()
    incoming: list[ScannedRun] = []
    seen: set[str] = set()
    parsed = 0
    warnings = 0
    for path in iter_log_paths(config):
        resolved = str(path.resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            stat = path.stat()
        except OSError:
            if "logs" in path.parts:
                warnings += 1
            continue
        if known.get(resolved) == (stat.st_mtime_ns, stat.st_size):
            continue
        parsed += 1
        try:
            row = scan_run(path)
        except UnreadableLog:
            if "logs" in path.parts:
                warnings += 1
            continue
        if row is not None:
            rule = config.campaign_rule(campaign_folder(path))
            campaign = rule.campaign if rule and rule.campaign else row.campaign
            split = rule.split if rule and rule.split else (
                "test" if row.benchmark in config.test_benchmarks else "validation"
            )
            incoming.append(replace(row, campaign=campaign, split=split))
    incoming.extend(row for row in store.all() if row.path in seen and row.path not in {r.path for r in incoming})
    store.sync(incoming, force=rebuild, salt=version_key)
    store.set_meta("scan_version", version_key)
    return SyncResult(parsed=parsed, warnings=warnings)
