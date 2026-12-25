"""Garbage collection orchestration.

A thin coordinator over the store's own compaction and the atomic layer's cruft
retention — it decides *which* hygiene steps to run and reports counts, but holds
no policy of its own. Dry-run by default, like the promotion bridge.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from engram.config import GcConfig
from engram.core import atomic, supersede
from engram.core.locking import store_lock
from engram.core.store import MarkdownStore


class IncompatibleSteps(ValueError):
    """The selected steps cannot share one run."""


@dataclass
class GcOptions:
    bak: bool = False
    audit: bool = False
    rejected: bool = False
    stale: bool = False
    dedup: bool = False
    queue: bool = False
    migrate: bool = False
    # One-off, never part of a full sweep: it would rewrite a horizon set by hand.
    horizon: bool = False

    def check(self) -> None:
        # A later step reads what the horizon step wrote, which a dry run never writes.
        if self.horizon and self != GcOptions(horizon=True):
            raise IncompatibleSteps(
                "--horizon runs alone: apply it, read what it held, then run the other steps"
            )

    def any(self) -> bool:
        return any(
            (
                self.bak,
                self.audit,
                self.rejected,
                self.stale,
                self.dedup,
                self.queue,
                self.migrate,
                self.horizon,
            )
        )

    def resolved(self) -> GcOptions:
        """No explicit step selected means a full sweep."""
        if self.any():
            return self
        return GcOptions(
            bak=True, audit=True, rejected=True, stale=True, dedup=True, queue=True, migrate=True
        )


class GarbageCollector:
    def __init__(self, store: MarkdownStore, config: GcConfig):
        self.store = store
        self.config = config

    def run(self, options: GcOptions, *, apply: bool) -> dict:
        """Run the selected steps; ``apply=False`` reports counts without mutating.

        The whole sweep runs under one ``store_lock`` so it is serialized against a
        concurrent harvest; the reentrant lock lets the inner store methods re-enter.
        """
        options.check()
        dry = not apply
        report: dict[str, dict] = {}
        with store_lock(self.store.root):
            # Backfill first so project scoping informs dedup and conflict checks.
            if options.migrate:
                report["migrate"] = self.store.backfill_projects(dry_run=dry)
                report["supersede_links"] = self.store.backfill_supersede_links(dry_run=dry)
            if options.horizon:
                report["decay"] = self.store.extend_legacy_decay(
                    dry_run=dry, contested=supersede.contested
                )
            if options.rejected:
                report["rejected"] = self.store.archive_rejected(dry_run=dry)
            if options.stale:
                report["stale"] = self.store.mark_and_archive_stale(
                    grace_days=self.config.stale_grace_days, dry_run=dry
                )
            if options.dedup:
                report["dedup"] = self.store.dedup_promoted(dry_run=dry)
            if options.queue:
                # Reconcile before purging: an envelope the registry has moved
                # past is cruft in the same sense as a resolved one, and leaving
                # it re-lists a decided fact forever.
                resolved = self.store.reconcile_queue(dry_run=dry)
                report["queue"] = {
                    **self.store.purge_queue_done(self.config.queue_done_keep_days, dry_run=dry),
                    "resolved": resolved["resolved"],
                }
            if options.bak:
                report["bak"] = self._bak(apply)
            if options.audit:
                report["audit"] = self._audit(apply)
        return report

    def _bak(self, apply: bool) -> dict:
        if apply:
            return {"pruned": atomic._prune_bak(self.store.root, self.config.bak_keep_days)}
        bak_dir = self.store.root / ".bak"
        if not bak_dir.exists():
            return {"pruned": 0}
        cutoff = dt.datetime.now(dt.UTC).timestamp() - self.config.bak_keep_days * 86400
        count = 0
        for p in bak_dir.glob("*.bak"):
            try:
                if p.stat().st_mtime < cutoff:
                    count += 1
            except OSError:
                continue
        return {"pruned": count}

    def _audit(self, apply: bool) -> dict:
        """Rotate audit.jsonl past its size cap, then prune archives past their age cap.

        Rotation alone never deletes anything - each cycle would leak forever
        without this second step.
        """
        audit = self.store.root / "audit.jsonl"
        over = audit.exists() and audit.stat().st_size > self.config.audit_max_bytes
        if apply and over:
            atomic._rotate_audit(self.store.root, self.config.audit_max_bytes)
        cutoff = dt.datetime.now(dt.UTC).timestamp() - self.config.audit_archive_keep_days * 86400
        expired = self._expired_archives(cutoff)
        pruned = 0
        if apply:
            for archive in expired:
                try:
                    archive.unlink()
                    pruned += 1
                except OSError:
                    pass
        else:
            pruned = len(expired)
        return {"rotated": over, "archives_pruned": pruned}

    def _expired_archives(self, cutoff: float) -> list[Path]:
        """Rotated archives past ``cutoff``; both branches count the same set.

        An archive that cannot be stat'd - a dangling symlink, an offloaded file,
        one unlinked between the glob and the stat - is skipped rather than fatal.
        """
        expired = []
        for archive in self.store.root.glob("audit.jsonl.*"):
            try:
                if archive.stat().st_mtime < cutoff:
                    expired.append(archive)
            except OSError:
                continue
        return expired


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def collect_stats(store: MarkdownStore) -> dict:
    """Read-only snapshot of store health: counts, sizes, and fact age range."""
    memories = store.list()
    dates = [m.learned_at for m in memories]
    root = store.root
    audit = root / "audit.jsonl"
    return {
        "total": len(memories),
        "archived": len(store.list_archived()),
        "by_status": dict(Counter(m.status.value for m in memories)),
        "by_kind": dict(Counter(m.kind.value for m in memories)),
        "by_project": dict(Counter(m.project or "—" for m in memories)),
        "store_bytes": _dir_size(root),
        "bak_bytes": _dir_size(root / ".bak"),
        "audit_bytes": audit.stat().st_size if audit.exists() else 0,
        "oldest": min(dates).isoformat() if dates else None,
        "newest": max(dates).isoformat() if dates else None,
    }
