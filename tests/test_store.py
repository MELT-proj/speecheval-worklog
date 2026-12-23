from worklog.store import Store

from .helpers import run


def test_sync_and_version_stable(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    v1 = s.sync([run("a.json", created="2026-11-12T10:00:00", status="success")])
    assert s.sync([run("a.json", created="2026-11-12T10:00:00", status="success")]) == v1
    v2 = s.sync([run("a.json", created="2026-11-12T10:00:00", status="success", mtime_ns=2)])
    assert v2 != v1


def test_newest_success_wins_and_error_never_shadows(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync(
        [
            run("old.json", created="2026-11-12T09:00:00", status="success", metrics={"corpus_bleu": 20.0}),
            run("new.json", created="2026-11-12T10:00:00", status="success", metrics={"corpus_bleu": 24.0}),
            run("err.json", created="2026-11-12T11:00:00", status="error", metrics={}),
        ]
    )
    win = s.winning()
    assert len(win) == 1 and win[0].metrics["corpus_bleu"] == 24.0
    assert [r.status for r in s.history(limit=10)] == ["error", "success", "success"]


def test_deleted_log_is_removed(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync([run("a.json"), run("b.json", slice="asr-en", task="asr")])
    s.sync([run("a.json")])
    assert [r.path for r in s.all()] == ["a.json"]


def test_count_by_status(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync([run("a.json"), run("b.json", status="error"), run("c.json", status="error")])
    assert s.count(status="error") == 2
    assert s.count() == 3


def test_same_slice_in_two_campaigns_is_campaign_scoped(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync([
        run("a.json", campaign="campaign-a", created="2026-11-12T09:00:00", metrics={"corpus_bleu": 20.0}),
        run("b.json", campaign="campaign-b", created="2026-11-12T10:00:00", metrics={"corpus_bleu": 24.0}),
    ])
    assert s.campaigns() == ["campaign-a", "campaign-b"]
    old = s.winning(campaign="campaign-a")
    assert len(old) == 1 and old[0].campaign == "campaign-a"
    assert old[0].metrics["corpus_bleu"] == 20.0
    new = s.winning(campaign="campaign-b")
    assert len(new) == 1 and new[0].campaign == "campaign-b"
    assert new[0].metrics["corpus_bleu"] == 24.0
    # The unscoped "All" view keeps one copy: the newest success per model/slice.
    win = s.winning()
    assert len(win) == 1 and win[0].campaign == "campaign-b"
    assert win[0].metrics["corpus_bleu"] == 24.0


def test_campaign_winners_dedupe_within_campaign_and_ignore_errors(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync([
        run("old.json", campaign="campaign-a", created="2026-11-12T09:00:00",
            metrics={"corpus_bleu": 20.0}),
        run("new.json", campaign="campaign-a", created="2026-11-12T10:00:00",
            metrics={"corpus_bleu": 24.0}),
        run("err.json", campaign="campaign-a", created="2026-11-12T11:00:00",
            status="error", metrics={}),
    ])  # fmt: skip
    win = s.winning(campaign="campaign-a")
    assert len(win) == 1 and win[0].path == "new.json"
    assert win[0].metrics["corpus_bleu"] == 24.0
    assert [r.status for r in s.history(campaign="campaign-a", limit=10)] == [
        "error", "success", "success",
    ]


def test_campaigns_can_be_scoped_by_benchmark_set(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync([
        run("v.json", campaign="campaign-val", benchmark="a"),
        run("t.json", campaign="campaign-test", benchmark="b"),
    ])
    assert s.campaigns(benchmarks={"a"}) == ["campaign-val"]
    assert s.campaigns(exclude_benchmarks={"a"}) == ["campaign-test"]
    assert s.campaigns(benchmarks=set()) == []


def test_newest_breaks_created_ties_on_mtime(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync([
        run("a.json", mtime_ns=1, created="2026-11-12T10:00:00", metrics={"corpus_bleu": 20.0}),
        run("b.json", mtime_ns=2, created="2026-11-12T10:00:00", metrics={"corpus_bleu": 24.0}),
    ])
    assert s.winning()[0].metrics["corpus_bleu"] == 24.0


def test_open_store_migrates_split_column_without_dropping_rows(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT UNIQUE NOT NULL,
                mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL,
                campaign TEXT, model TEXT, benchmark TEXT, slice TEXT, task TEXT,
                src TEXT, tgt TEXT, status TEXT,
                total_samples INTEGER, completed_samples INTEGER,
                created TEXT, finished TEXT, log_id TEXT, provider TEXT, lang TEXT
            );
            CREATE TABLE metrics (
                run_id INTEGER NOT NULL, metric TEXT NOT NULL, value REAL,
                is_pending INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (run_id, metric, is_pending)
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO runs (path, mtime_ns, size, campaign, model, benchmark, slice, task,
                              status, total_samples, completed_samples, created, finished,
                              log_id, provider, lang)
            VALUES ('a.json', 1, 1, 'c', 'm', 'b', 's', 'st', 'success', 1, 1,
                    '2026-11-12T10:00:00', '2026-11-12T10:01:00', 'x', 'melt/x', NULL);
            INSERT INTO metrics (run_id, metric, value, is_pending) VALUES (1, 'corpus_bleu', 20.0, 0);
            """
        )
    store = Store(path)
    rows = store.all()
    assert len(rows) == 1
    assert rows[0].metrics == {"corpus_bleu": 20.0}
    assert rows[0].split is None


def test_open_store_falls_back_when_path_is_unwritable(tmp_path):
    from worklog.store import open_store

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    store = open_store(blocker / "w.sqlite", fallback_dir=tmp_path / "fallback")
    assert store.path == tmp_path / "fallback" / "worklog.sqlite"
    assert store.all() == []


def test_history_filters_by_benchmark_set(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync([run("a.json", benchmark="a"), run("b.json", benchmark="b"), run("c.json", benchmark="c")])
    assert {r.benchmark for r in s.history(limit=10)} == {"a", "b", "c"}
    assert {r.benchmark for r in s.history(limit=10, benchmarks={"a", "b"})} == {"a", "b"}
    assert {r.benchmark for r in s.history(limit=10, exclude_benchmarks={"a"})} == {"b", "c"}
    assert s.history(limit=10, benchmarks=set()) == []
    assert {r.benchmark for r in s.history(limit=10, exclude_benchmarks=set())} == {"a", "b", "c"}


def test_store_scopes_by_resolved_split(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync([
        run("dev.json", campaign="c-dev", benchmark="a", split="validation"),
        run("test.json", campaign="c-test", benchmark="b", split="test"),
        run("legacy.json", campaign="c-legacy", benchmark="test-b", split=None),
    ])
    assert [r.path for r in s.winning(split="test")] == ["test.json"]
    assert [r.path for r in s.winning(split="validation")] == ["dev.json"]
    assert s.campaigns(split="test") == ["c-test"]
    assert s.campaigns(split="test", benchmarks={"test-b"}) == ["c-legacy", "c-test"]
    assert [r.path for r in s.history(split="test", limit=10)] == ["test.json"]
    assert s.count(split="test") == 1
    # Rows without a stored split fall back to the benchmark-id split sets.
    assert [r.path for r in s.winning(split="test", benchmarks={"test-b"})] == [
        "test.json", "legacy.json"
    ]
    assert [r.path for r in s.history(split="test", benchmarks={"test-b"}, limit=10)] == [
        "legacy.json", "test.json"
    ]
    assert s.count(split="test", benchmarks={"test-b"}) == 2
    assert [r.path for r in s.winning(split="validation", exclude_benchmarks={"test-b"})] == [
        "dev.json"
    ]


def test_count_filters_by_benchmark_set(tmp_path):
    s = Store(tmp_path / "w.sqlite")
    s.sync(
        [
            run("a.json", benchmark="a", status="error"),
            run("b.json", benchmark="b", status="error"),
            run("c.json", benchmark="c", status="success"),
        ]
    )
    assert s.count(status="error") == 2
    assert s.count(status="error", benchmarks={"a"}) == 1
    assert s.count(status="error", exclude_benchmarks={"a"}) == 1
