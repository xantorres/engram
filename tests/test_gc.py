import os
import time

import pytest

from engram.config import GcConfig
from engram.core.gc import GarbageCollector, GcOptions
from engram.core.store import MarkdownStore


def _backdate(path, days):
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


def _seed_archives(root):
    """Two archives past a 14-day keep window, one inside it, plus the live file."""
    (root / "audit.jsonl").write_text('{"ts": "now"}\n', encoding="utf-8")
    old1 = root / "audit.jsonl.20250101T000000"
    old2 = root / "audit.jsonl.20250101T000000.1"
    recent = root / "audit.jsonl.20260801T000000"
    for path in (old1, old2, recent):
        path.write_text("x", encoding="utf-8")
    _backdate(old1, 100)
    _backdate(old2, 100)
    _backdate(recent, 5)
    return old1, old2, recent


def test_gc_audit_prunes_old_archives(tmp_path):
    store = MarkdownStore(tmp_path)
    old1, old2, recent = _seed_archives(store.root)

    gc = GarbageCollector(store, GcConfig(audit_archive_keep_days=14))
    report = gc.run(GcOptions(audit=True), apply=True)

    assert not old1.exists()
    assert not old2.exists()
    assert recent.exists()
    assert (store.root / "audit.jsonl").exists()
    assert report["audit"]["archives_pruned"] == 2


def test_gc_audit_dry_run_counts_without_deleting(tmp_path):
    store = MarkdownStore(tmp_path)
    old1, old2, recent = _seed_archives(store.root)

    gc = GarbageCollector(store, GcConfig(audit_archive_keep_days=14))
    report = gc.run(GcOptions(audit=True), apply=False)

    assert report["audit"]["archives_pruned"] == 2
    assert old1.exists()
    assert old2.exists()
    assert recent.exists()


def test_gc_audit_never_touches_live_audit_file(tmp_path):
    store = MarkdownStore(tmp_path)
    audit = store.root / "audit.jsonl"
    audit.write_text('{"ts": "now"}\n', encoding="utf-8")
    _backdate(audit, 100)

    gc = GarbageCollector(store, GcConfig(audit_archive_keep_days=14))
    report = gc.run(GcOptions(audit=True), apply=True)

    assert report["audit"]["archives_pruned"] == 0
    assert audit.exists()


def test_gc_audit_same_pass_rotation_survives_prune(tmp_path):
    """A rotation triggered in this same sweep must not be pruned right after.

    audit.jsonl's mtime reflects its last append, which can be older than the
    retention window on a quiet store. Rotating it must not hand the fresh
    archive a stale mtime that the very same prune step then deletes.
    """
    store = MarkdownStore(tmp_path)
    audit = store.root / "audit.jsonl"
    original_content = '{"ts": "now"}\n' * 5
    audit.write_text(original_content, encoding="utf-8")
    _backdate(audit, 100)

    gc = GarbageCollector(store, GcConfig(audit_max_bytes=50, audit_archive_keep_days=14))
    report = gc.run(GcOptions(audit=True), apply=True)

    archives = list(store.root.glob("audit.jsonl.*"))
    assert len(archives) == 1
    assert archives[0].read_text(encoding="utf-8") == original_content
    assert report["audit"]["rotated"] is True
    assert report["audit"]["archives_pruned"] == 0


def test_gc_audit_keep_days_zero_discards_same_pass_rotation(tmp_path):
    """keep_days=0 means rotate-then-discard immediately, including this pass's own archive.

    Mirrors _prune_bak's "keep_days=0 keeps nothing" for .bak snapshots: a zero
    retention window has no grace period, not even for the rotation this same
    sweep just performed.
    """
    store = MarkdownStore(tmp_path)
    audit = store.root / "audit.jsonl"
    audit.write_text('{"ts": "now"}\n' * 20, encoding="utf-8")

    gc = GarbageCollector(store, GcConfig(audit_max_bytes=50, audit_archive_keep_days=0))
    report = gc.run(GcOptions(audit=True), apply=True)

    assert report["audit"]["rotated"] is True
    assert list(store.root.glob("audit.jsonl.*")) == []
    # _rotate_audit only renames the live file aside; nothing in this sweep
    # recreates it, so it stays absent until the next atomic_write.
    assert not audit.exists()


def test_gc_audit_dry_run_survives_an_unstattable_archive(tmp_path):
    """The read-only path must be at least as forgiving as the one that deletes."""
    store = MarkdownStore(tmp_path)
    (store.root / "audit.jsonl").write_text('{"ts": "now"}\n', encoding="utf-8")
    (store.root / "audit.jsonl.20250101T000000").symlink_to(store.root / "gone")

    report = GarbageCollector(store, GcConfig(audit_archive_keep_days=14)).run(
        GcOptions(audit=True), apply=False
    )
    assert report["audit"]["archives_pruned"] == 0


def test_gc_bak_dry_run_survives_an_unstattable_snapshot(tmp_path):
    """Same forgiveness on the .bak side: a dangling symlink must not crash the preview."""
    store = MarkdownStore(tmp_path)
    bak_dir = store.root / ".bak"
    bak_dir.mkdir(parents=True, exist_ok=True)
    (bak_dir / "aaaaaaaaaaaa.bak").symlink_to(bak_dir / "gone")

    report = GarbageCollector(store, GcConfig(bak_keep_days=14)).run(
        GcOptions(bak=True), apply=False
    )
    assert report["bak"]["pruned"] == 0


# ---------------------------------------------------------------------------
# The queue is derived from the registry
# ---------------------------------------------------------------------------


def test_gc_resolves_an_envelope_the_registry_has_moved_past(tmp_path):
    """A restored fact must not keep re-listing with the reason that retired it."""
    from engram.core.schema import Memory, Status

    store = MarkdownStore(tmp_path)
    mem = store.add(Memory(fact="prefers pnpm", status=Status.superseded))
    store.enqueue(mem, dest="memory.md", reason="superseded by mem-9999: reported gone")
    store.update(mem.model_copy(update={"status": Status.promoted}))

    report = GarbageCollector(store, GcConfig()).run(GcOptions(queue=True), apply=True)

    assert report["queue"]["resolved"] == [mem.id]
    assert store.queue_get(mem.id) is None


def test_gc_keeps_an_envelope_that_still_matches_the_registry(tmp_path):
    from engram.core.schema import Memory, Status

    store = MarkdownStore(tmp_path)
    mem = store.add(Memory(fact="prefers pnpm", status=Status.pending))
    store.enqueue(mem, dest="memory.md", reason="preference needs review")

    GarbageCollector(store, GcConfig()).run(GcOptions(queue=True), apply=True)

    assert store.queue_get(mem.id) is not None


def test_gc_recovers_a_supersede_link_from_its_envelope(tmp_path):
    """Facts retired before the registry recorded a superseder are still undoable."""
    from engram.core.schema import Memory, Status

    store = MarkdownStore(tmp_path)
    mem = store.add(Memory(fact="uses codegraph", status=Status.superseded))
    store.enqueue(mem, dest="memory.md", reason="superseded by mem-9999: reported gone")

    report = GarbageCollector(store, GcConfig()).run(GcOptions(migrate=True), apply=True)

    assert report["supersede_links"]["updated"] == [mem.id]
    recovered = store.get(mem.id)
    assert recovered.superseded_by == "mem-9999"
    assert recovered.superseded_reason == "reported gone"
    assert recovered.superseded_at is not None


def _aged(fact, days, **fields):
    import datetime as dt

    from engram.core.schema import Memory

    return Memory(fact=fact, learned_at=dt.date.today() - dt.timedelta(days=days), **fields)


def test_gc_horizon_moves_the_old_default_horizon_to_the_current_one(tmp_path):
    from engram.core.schema import Memory, Status

    store = MarkdownStore(tmp_path)
    legacy = store.add(Memory(fact="prefers pnpm", status=Status.promoted, decay="180d"))
    chosen = store.add(Memory(fact="visa expires soon", status=Status.promoted, decay="30d"))
    collector = GarbageCollector(store, GcConfig())

    preview = collector.run(GcOptions(horizon=True), apply=False)
    assert preview["decay"]["updated"] == [legacy.id]
    assert store.get(legacy.id).decay == "180d"

    report = collector.run(GcOptions(horizon=True), apply=True)
    assert report["decay"]["updated"] == [legacy.id]
    assert store.get(legacy.id).decay == "2y"
    assert store.get(chosen.id).decay == "30d"
    assert collector.run(GcOptions(horizon=True), apply=True)["decay"]["count"] == 0


def test_a_full_sweep_leaves_a_horizon_set_by_hand_alone(tmp_path):
    from engram.core.schema import Memory, Status

    store = MarkdownStore(tmp_path)
    chosen = store.add(Memory(fact="lease runs half a year", status=Status.promoted, decay="180d"))

    report = GarbageCollector(store, GcConfig()).run(GcOptions().resolved(), apply=True)

    assert "decay" not in report
    assert store.get(chosen.id).decay == "180d"


def test_gc_horizon_returns_facts_only_the_old_default_had_hidden(tmp_path):
    from engram.core.schema import Status

    store = MarkdownStore(tmp_path)
    hidden = store.add(_aged("prefers pnpm", 300, status=Status.stale, decay="180d"))
    expired = store.add(_aged("used an old laptop", 900, status=Status.stale, decay="180d"))
    chosen = store.add(_aged("visa expires soon", 300, status=Status.stale, decay="30d"))
    retired = store.add(_aged("lived abroad", 300, status=Status.rejected, decay="180d"))
    collector = GarbageCollector(store, GcConfig())

    preview = collector.run(GcOptions(horizon=True), apply=False)
    assert preview["decay"]["restored"] == [hidden.id]
    assert store.get(hidden.id).status == Status.stale

    report = collector.run(GcOptions(horizon=True), apply=True)

    assert report["decay"]["restored"] == [hidden.id]
    assert sorted(report["decay"]["updated"]) == sorted([hidden.id, expired.id, retired.id])
    assert store.get(hidden.id).status == Status.promoted
    assert store.get(expired.id).status == Status.stale
    assert store.get(chosen.id).status == Status.stale
    assert store.get(chosen.id).decay == "30d"
    assert store.get(retired.id).status == Status.rejected


_OTHER_STEPS = ("stale", "dedup", "queue", "rejected", "migrate", "bak", "audit")


@pytest.mark.parametrize("other", _OTHER_STEPS)
@pytest.mark.parametrize("apply", [False, True])
def test_gc_horizon_refuses_to_run_beside_another_step(tmp_path, other, apply):
    """A later step would read a store the dry run never wrote, so the two diverge."""
    from engram.core.gc import IncompatibleSteps
    from engram.core.schema import Status

    store = MarkdownStore(tmp_path)
    hidden = store.add(_aged("uses a tiling wm", 300, status=Status.stale, decay="180d"))
    options = GcOptions(horizon=True, **{other: True})

    with pytest.raises(IncompatibleSteps):
        GarbageCollector(store, GcConfig()).run(options, apply=apply)

    assert store.get(hidden.id).status == Status.stale
    assert store.get(hidden.id).decay == "180d"


def test_a_stale_sweep_after_the_horizon_step_marks_what_the_new_horizon_still_expires(tmp_path):
    from engram.core.schema import Status

    store = MarkdownStore(tmp_path)
    store.add(_aged("prefers pnpm", 300, status=Status.promoted, decay="180d"))
    gone = store.add(_aged("used an old laptop", 900, status=Status.promoted, decay="180d"))
    collector = GarbageCollector(store, GcConfig())
    collector.run(GcOptions(horizon=True), apply=True)

    preview = collector.run(GcOptions(stale=True), apply=False)
    applied = collector.run(GcOptions(stale=True), apply=True)

    assert preview["stale"]["marked_stale"] == [gone.id]
    assert applied["stale"]["marked_stale"] == [gone.id]


_OLD_PRIMARY = "The user currently uses codegraph (colbymchenry) as their primary tool."
_NEW_PRIMARY = (
    "Code-graph tooling: codebase-memory is the sole code-graph layer, "
    "replacing codegraph as of 2026-07-28."
)


def test_gc_horizon_holds_back_a_fact_a_promoted_one_contradicts(tmp_path):
    from engram.core.schema import Kind, Memory, Status

    store = MarkdownStore(tmp_path)
    disputed = store.add(
        _aged(_OLD_PRIMARY, 300, status=Status.stale, decay="180d", kind=Kind.tooling)
    )
    free = store.add(_aged("prefers pnpm", 300, status=Status.stale, decay="180d"))
    store.add(Memory(fact=_NEW_PRIMARY, status=Status.promoted, kind=Kind.tooling))
    collector = GarbageCollector(store, GcConfig())

    preview = collector.run(GcOptions(horizon=True), apply=False)
    report = collector.run(GcOptions(horizon=True), apply=True)

    assert preview["decay"]["held"] == [disputed.id]
    assert report["decay"]["held"] == [disputed.id]
    assert report["decay"]["restored"] == [free.id]
    assert disputed.id not in report["decay"]["updated"]
    assert store.get(disputed.id).status == Status.stale
    assert store.get(disputed.id).decay == "180d"


def test_gc_horizon_holds_back_a_fact_that_would_retire_a_promoted_one(tmp_path):
    from engram.core.schema import Kind, Memory, Status

    store = MarkdownStore(tmp_path)
    disputed = store.add(
        _aged(_NEW_PRIMARY, 300, status=Status.stale, decay="180d", kind=Kind.tooling)
    )
    live = store.add(Memory(fact=_OLD_PRIMARY, status=Status.promoted, kind=Kind.tooling))

    report = GarbageCollector(store, GcConfig()).run(GcOptions(horizon=True), apply=True)

    assert report["decay"]["held"] == [disputed.id]
    assert store.get(disputed.id).status == Status.stale
    assert store.get(live.id).status == Status.promoted


def test_gc_horizon_holds_back_a_fact_filed_as_superseded(tmp_path):
    """Older stores marked a contradicted fact stale; time passing never hid it."""
    from engram.core.schema import Status

    store = MarkdownStore(tmp_path)
    retired = store.add(_aged("uses codegraph", 300, status=Status.stale, decay="180d"))
    store.enqueue(retired, dest="memory.md", reason="superseded by mem-9999: reported gone")

    report = GarbageCollector(store, GcConfig()).run(GcOptions(horizon=True), apply=True)

    assert report["decay"]["held"] == [retired.id]
    assert report["decay"]["restored"] == []
    assert store.get(retired.id).status == Status.stale
    assert store.queue_get(retired.id) is not None


def test_a_stale_sweep_after_the_horizon_step_archives_a_held_fact(tmp_path):
    from engram.core.schema import Kind, Memory, Status

    store = MarkdownStore(tmp_path)
    disputed = store.add(
        _aged(_OLD_PRIMARY, 300, status=Status.stale, decay="180d", kind=Kind.tooling)
    )
    store.add(Memory(fact=_NEW_PRIMARY, status=Status.promoted, kind=Kind.tooling))
    collector = GarbageCollector(store, GcConfig())
    assert collector.run(GcOptions(horizon=True), apply=True)["decay"]["held"] == [disputed.id]

    preview = collector.run(GcOptions(stale=True), apply=False)
    applied = collector.run(GcOptions(stale=True), apply=True)

    assert preview["stale"]["archived"] == [disputed.id]
    assert applied["stale"]["archived"] == [disputed.id]


def test_gc_horizon_holds_back_two_hidden_facts_that_dispute_each_other(tmp_path):
    from engram.core.schema import Kind, Status

    store = MarkdownStore(tmp_path)
    older = store.add(
        _aged(_OLD_PRIMARY, 300, status=Status.stale, decay="180d", kind=Kind.tooling)
    )
    newer = store.add(
        _aged(_NEW_PRIMARY, 250, status=Status.stale, decay="180d", kind=Kind.tooling)
    )

    report = GarbageCollector(store, GcConfig()).run(GcOptions(horizon=True), apply=True)

    assert sorted(report["decay"]["held"]) == sorted([older.id, newer.id])
    assert report["decay"]["restored"] == []
    assert store.get(older.id).status == Status.stale
    assert store.get(newer.id).status == Status.stale


def test_gc_horizon_holds_back_a_disputed_fact_no_sweep_had_marked_yet(tmp_path):
    """Recall hides a promoted fact past its horizon before any sweep writes ``stale``."""
    from engram.core.schema import Kind, Memory, Status

    store = MarkdownStore(tmp_path)
    unmarked = store.add(
        _aged(_OLD_PRIMARY, 300, status=Status.promoted, decay="180d", kind=Kind.tooling)
    )
    store.add(Memory(fact=_NEW_PRIMARY, status=Status.promoted, kind=Kind.tooling))

    report = GarbageCollector(store, GcConfig()).run(GcOptions(horizon=True), apply=True)

    assert report["decay"]["held"] == [unmarked.id]
    assert unmarked.id not in report["decay"]["updated"]
    assert store.get(unmarked.id).decay == "180d"


def test_gc_horizon_lists_a_fact_no_sweep_had_marked_yet_as_restored(tmp_path):
    from engram.core.schema import Status

    store = MarkdownStore(tmp_path)
    unmarked = store.add(_aged("prefers pnpm", 300, status=Status.promoted, decay="180d"))
    fresh = store.add(_aged("uses a tiling wm", 10, status=Status.promoted, decay="180d"))

    report = GarbageCollector(store, GcConfig()).run(GcOptions(horizon=True), apply=True)

    assert report["decay"]["restored"] == [unmarked.id]
    assert sorted(report["decay"]["updated"]) == sorted([unmarked.id, fresh.id])
    assert store.get(unmarked.id).decay == "2y"


def test_gc_horizon_holds_back_a_fact_carrying_a_supersede_link(tmp_path):
    from engram.core.schema import Status

    store = MarkdownStore(tmp_path)
    linked = store.add(
        _aged("uses codegraph", 300, status=Status.stale, decay="180d", superseded_by="mem-9999")
    )

    report = GarbageCollector(store, GcConfig()).run(GcOptions(horizon=True), apply=True)

    assert report["decay"]["held"] == [linked.id]
    assert store.get(linked.id).status == Status.stale


def test_gc_horizon_leaves_unread_the_horizon_of_a_fact_it_does_not_move(tmp_path):
    from engram.core.schema import Status

    store = MarkdownStore(tmp_path)
    odd = store.add(_aged("prefers pnpm", 10, status=Status.promoted, decay="never"))
    hidden = store.add(_aged("uses a tiling wm", 300, status=Status.stale, decay="180d"))
    collector = GarbageCollector(store, GcConfig())

    preview = collector.run(GcOptions(horizon=True), apply=False)
    report = collector.run(GcOptions(horizon=True), apply=True)

    assert preview["decay"]["restored"] == [hidden.id]
    assert report["decay"]["restored"] == [hidden.id]
    assert store.get(odd.id).decay == "never"
    assert store.get(odd.id).status == Status.promoted
