"""Persistent stores for memories.

:class:`Store` is the interface the rest of engram depends on; :class:`MarkdownStore`
is the default, keeping everything as plain Markdown + YAML the user owns:

* ``memory.md`` - the ``memory.v1`` registry (YAML frontmatter) plus a generated
  human-readable body.
* ``memory-log.md`` - append-only, newest-first log of low-risk auto-captures.
* ``queue/`` - one JSON envelope per memory awaiting human review.
"""

from __future__ import annotations

import abc
import datetime as dt
import json
import os
import re
from collections.abc import Callable
from pathlib import Path

import yaml
from pydantic import ValidationError

from engram.core import atomic, dedup
from engram.core.freshness import is_stale, parse_decay
from engram.core.locking import store_lock
from engram.core.schema import (
    DEFAULT_DECAY,
    LEGACY_DEFAULT_DECAY,
    SCHEMA_VERSION,
    Memory,
    Status,
)
from engram.core.text import render_safe

_FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)
_LOG_HEADER = "# Memory log\n\nNewest first. Auto-captured, low-risk facts.\n\n"
_MEM_ID_RE = re.compile(r"^mem-\d+$")


_SUPERSEDE_REASON = re.compile(r"^superseded by (mem-\d+): (.+)$", re.DOTALL)

Contested = Callable[[Memory, list[Memory]], bool]


def _valid_id(memory_id: str) -> bool:
    """Only generated ``mem-<digits>`` ids may build a queue path - no traversal."""
    return bool(_MEM_ID_RE.match(memory_id))


def envelope_is_current(envelope: dict, memory: Memory | None) -> bool:
    """Whether an envelope still describes the fact the registry holds.

    An envelope freezes the fact as it stood when it was filed, its reason
    included, and the registry is the truth. Once the two disagree about status
    the reason describes nothing: a restored fact would keep re-listing as
    retired, and a rejected one would keep asking to be reviewed.

    A missing fact is the orphan case, kept on purpose - nothing else would ever
    surface an envelope whose fact has left the registry.
    """
    if memory is None:
        return True
    snapshot = envelope.get("memory")
    if not isinstance(snapshot, dict):
        return True
    return snapshot.get("status") == memory.status.value


class StoreFormatError(RuntimeError):
    """The registry exists but is unreadable; engram refuses to read or overwrite it."""


class Store(abc.ABC):
    @abc.abstractmethod
    def add(self, memory: Memory) -> Memory: ...

    @abc.abstractmethod
    def get(self, memory_id: str) -> Memory | None: ...

    @abc.abstractmethod
    def list(self, *, status: Status | None = None) -> list[Memory]: ...

    @abc.abstractmethod
    def update(self, memory: Memory) -> Memory: ...

    @abc.abstractmethod
    def append_log(self, memory: Memory) -> dict: ...

    @abc.abstractmethod
    def enqueue(
        self, memory: Memory, *, dest: str | None = None, diff: str = "", reason: str = ""
    ) -> dict: ...

    @abc.abstractmethod
    def queue_list(self) -> list[dict]: ...

    @abc.abstractmethod
    def queue_get(self, memory_id: str) -> dict | None: ...

    @abc.abstractmethod
    def resolve_queue(self, memory_id: str) -> None: ...


class MarkdownStore(Store):
    def __init__(
        self,
        root: str | Path,
        *,
        bak_keep_days: int | None = None,
        audit_max_bytes: int | None = None,
    ):
        self.root = Path(root)
        atomic.secure_dir(self.root)
        self.registry = self.root / "memory.md"
        self.archive = self.root / "archive.md"
        self.log = self.root / "memory-log.md"
        self.queue_dir = self.root / "queue"
        self._retention = atomic.RetentionPolicy(
            bak_keep_days=bak_keep_days, audit_max_bytes=audit_max_bytes
        )
        self._chmod_existing()

    def _chmod_existing(self) -> None:
        """Tighten any pre-existing store artifacts to 0700 dirs / 0600 files.

        Idempotent and cheap; runs on every init so a store created before this
        hardening (or touched by another tool) is migrated in place.
        """
        for dirpath, _dirs, filenames in os.walk(self.root):
            os.chmod(dirpath, atomic.DIR_MODE)
            for name in filenames:
                try:
                    os.chmod(Path(dirpath) / name, atomic.FILE_MODE)
                except OSError:
                    pass

    def _load_registry(self, path: Path) -> list[Memory]:
        if not path.exists():
            return []
        match = _FRONTMATTER.match(path.read_text(encoding="utf-8"))
        if not match:
            raise StoreFormatError(f"{path} is missing YAML frontmatter")
        try:
            data = yaml.safe_load(match.group(1)) or {}
            if not isinstance(data, dict):
                raise StoreFormatError(f"{path} frontmatter is not a mapping")
            return [Memory.from_item(item) for item in (data.get("items") or [])]
        except (yaml.YAMLError, ValidationError) as e:
            raise StoreFormatError(f"{path} is malformed: {e}") from e

    def _save_registry(
        self, path: Path, memories: list[Memory], *, endpoint: str, body: str
    ) -> dict:
        front = {
            "schema": SCHEMA_VERSION,
            "generated": dt.date.today().isoformat(),
            "items": [m.as_item() for m in memories],
        }
        content = (
            "---\n"
            + yaml.safe_dump(front, sort_keys=False, allow_unicode=True)
            + "---\n\n"
            + body
        )
        return atomic.atomic_write(
            path, content, root=self.root, endpoint=endpoint, retention=self._retention
        )

    def _load(self) -> list[Memory]:
        return self._load_registry(self.registry)

    def _save(self, memories: list[Memory]) -> dict:
        return self._save_registry(
            self.registry, memories, endpoint="store/save", body=_render_body(memories)
        )

    def list_archived(self) -> list[Memory]:
        return self._load_registry(self.archive)

    @staticmethod
    def _next_id(memories: list[Memory]) -> str:
        nums = [
            int(m.id.split("-")[1])
            for m in memories
            if m.id.startswith("mem-") and m.id.split("-")[1].isdigit()
        ]
        return f"mem-{(max(nums) + 1) if nums else 1:04d}"

    def add(self, memory: Memory) -> Memory:
        with store_lock(self.root):
            memories = self._load()
            if not memory.id:
                memory = memory.model_copy(update={"id": self._next_id(memories)})
            elif not _valid_id(memory.id):
                raise ValueError(f"refusing to persist non-generated memory id: {memory.id!r}")
            memories.append(memory)
            self._save(memories)
            return memory

    def get(self, memory_id: str) -> Memory | None:
        return next((m for m in self._load() if m.id == memory_id), None)

    def list(self, *, status: Status | None = None) -> list[Memory]:
        memories = self._load()
        if status is not None:
            memories = [m for m in memories if m.status == status]
        return memories

    def update(self, memory: Memory) -> Memory:
        with store_lock(self.root):
            memories = self._load()
            for i, existing in enumerate(memories):
                if existing.id == memory.id:
                    memories[i] = memory
                    self._save(memories)
                    return memory
            raise KeyError(f"unknown memory id: {memory.id}")

    def update_with_token(self, memory: Memory) -> tuple[Memory, dict]:
        """Update a memory and return (memory, atomic_write_result).

        The atomic_write_result dict contains the undo_token for the memory.md
        write — callers that need to surface undo capability use this instead of
        update() so they receive the token from the actual file mutation.
        """
        with store_lock(self.root):
            memories = self._load()
            for i, existing in enumerate(memories):
                if existing.id == memory.id:
                    memories[i] = memory
                    write_result = self._save(memories)
                    return memory, write_result
            raise KeyError(f"unknown memory id: {memory.id}")

    def append_log(self, memory: Memory) -> dict:
        with store_lock(self.root):
            stamp = f"{dt.datetime.now(dt.UTC):%Y-%m-%dT%H:%M:%SZ}"
            line = (
                f"- {stamp} · [{memory.kind.value}] {render_safe(memory.fact)} "
                f"(conf {memory.confidence:.2f}, src {memory.source}, id {memory.id})\n"
            )
            entries = ""
            if self.log.exists():
                text = self.log.read_text(encoding="utf-8")
                entries = text[len(_LOG_HEADER) :] if text.startswith(_LOG_HEADER) else text
            return atomic.atomic_write(
                self.log,
                _LOG_HEADER + line + entries,
                root=self.root,
                endpoint="memory/append",
                entity_id=memory.id,
                retention=self._retention,
            )

    def enqueue(
        self, memory: Memory, *, dest: str | None = None, diff: str = "", reason: str = ""
    ) -> dict:
        with store_lock(self.root):
            if not _valid_id(memory.id):
                raise ValueError(f"refusing to enqueue invalid memory id: {memory.id!r}")
            atomic.secure_dir(self.queue_dir)
            payload = {"memory": memory.as_item(), "dest": dest, "diff": diff, "reason": reason}
            return atomic.atomic_write(
                self.queue_dir / f"{memory.id}.json",
                json.dumps(payload, indent=2),
                root=self.root,
                endpoint="queue/enqueue",
                entity_id=memory.id,
                retention=self._retention,
            )

    def queue_list(self) -> list[dict]:
        if not self.queue_dir.exists():
            return []
        items: list[dict] = []
        for path in sorted(self.queue_dir.glob("*.json")):
            try:
                items.append(json.loads(path.read_text(encoding="utf-8")))
            except json.JSONDecodeError as e:
                raise StoreFormatError(f"{path} is malformed: {e}") from e
        return items

    def queue_get(self, memory_id: str) -> dict | None:
        if not _valid_id(memory_id):
            return None
        path = self.queue_dir / f"{memory_id}.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise StoreFormatError(f"{path} is malformed: {e}") from e

    def resolve_queue(self, memory_id: str) -> None:
        with store_lock(self.root):
            if not _valid_id(memory_id):
                return
            src = self.queue_dir / f"{memory_id}.json"
            if not src.exists():
                return
            done = atomic.secure_dir(self.queue_dir / "_done")
            src.rename(done / src.name)

    def _move_to_archive(self, keep: list[Memory], move: list[Memory]) -> None:
        """Append ``move`` to archive.md, then rewrite the registry as ``keep``.

        Archive first so the facts always survive; if the registry rewrite fails,
        roll the archive append back so a fact can't end up in both files.
        """
        archived = self._load_registry(self.archive)
        arch_result = self._save_registry(
            self.archive,
            archived + move,
            endpoint="store/archive",
            body=_render_archive_body(archived + move),
        )
        try:
            self._save(keep)
        except Exception:
            atomic.restore_from_bak(arch_result["undo_token"], root=self.root)
            raise
        # A memory that leaves the live registry must not leave its queue
        # envelope behind - an orphaned envelope keeps resurfacing an archived
        # fact's stale pre-archive snapshot in review, forever.
        for memory in move:
            self.resolve_queue(memory.id)

    def archive_rejected(self, *, dry_run: bool = False) -> dict:
        """Move ``rejected`` facts out of the live registry into archive.md."""
        with store_lock(self.root):
            memories = self._load()
            rejected = [m for m in memories if m.status == Status.rejected]
            if rejected and not dry_run:
                kept = [m for m in memories if m.status != Status.rejected]
                self._move_to_archive(kept, rejected)
            return {"archived": [m.id for m in rejected], "count": len(rejected)}

    def mark_and_archive_stale(
        self,
        *,
        today: dt.date | None = None,
        grace_days: int,
        dry_run: bool = False,
        after_horizon: bool = False,
        contested: Contested | None = None,
    ) -> dict:
        """Write ``stale`` status to promoted facts past decay, then archive the long-dead.

        A fact stale beyond its decay horizon plus ``grace_days`` is moved to the
        archive; one that just turned stale only gets its status written so it
        drops out of recall but stays recoverable in the live registry.
        ``after_horizon`` lets a dry run judge facts as the horizon step leaves them.
        """
        today = today or dt.date.today()
        with store_lock(self.root):
            memories = self._load()
            if after_horizon:
                memories, _ = self._off_legacy_defaults(memories, today, contested)
            marked_stale: list[str] = []
            keep: list[Memory] = []
            move: list[Memory] = []
            for memory in memories:
                fresh_stale = memory.status == Status.promoted and is_stale(memory, today=today)
                if fresh_stale:
                    memory = memory.model_copy(update={"status": Status.stale})
                    marked_stale.append(memory.id)
                if memory.status != Status.stale:
                    keep.append(memory)
                    continue
                base = memory.last_verified or memory.learned_at
                horizon = parse_decay(memory.decay) + dt.timedelta(days=grace_days)
                if (today - base) > horizon:
                    move.append(memory)
                else:
                    keep.append(memory)
            archived = [m.id for m in move]
            if (marked_stale or move) and not dry_run:
                self._move_to_archive(keep, move)
            return {"marked_stale": marked_stale, "archived": archived, "count": len(archived)}

    def dedup_promoted(self, *, dry_run: bool = False) -> dict:
        """Archive near-duplicate promoted facts, keeping the strongest of each pair.

        Compares only within the same project (cross-project lexical matches are not
        real duplicates) and keeps the higher-confidence — then more-recently-verified
        — fact, moving the other to the archive via the same recoverable path.
        """
        with store_lock(self.root):
            memories = self._load()
            promoted = [m for m in memories if m.status == Status.promoted]
            archived_ids: set[str] = set()
            for i, first in enumerate(promoted):
                if first.id in archived_ids:
                    continue
                for second in promoted[i + 1 :]:
                    if second.id in archived_ids or first.project != second.project:
                        continue
                    if dedup.compare(first.fact, second.fact) != "duplicate":
                        continue
                    if _outranks(first, second):
                        archived_ids.add(second.id)
                    else:
                        archived_ids.add(first.id)
                        break
            if archived_ids and not dry_run:
                keep = [m for m in memories if m.id not in archived_ids]
                move = [m for m in memories if m.id in archived_ids]
                self._move_to_archive(keep, move)
            return {"archived": sorted(archived_ids), "count": len(archived_ids)}

    def backfill_projects(self, *, dry_run: bool = False) -> dict:
        """Populate the ``project`` field from the ``source`` string where empty.

        Idempotent: only facts with no project and a parseable ``harness:tool:project``
        source are touched, so repeated runs converge. Archives nothing.
        """
        with store_lock(self.root):
            memories = self._load()
            updated: list[str] = []
            new: list[Memory] = []
            for memory in memories:
                if not memory.project:
                    project = _project_from_source(memory.source)
                    if project:
                        memory = memory.model_copy(update={"project": project})
                        updated.append(memory.id)
                new.append(memory)
            if updated and not dry_run:
                self._save(new)
            return {"updated": updated, "count": len(updated)}

    def extend_legacy_decay(
        self,
        *,
        today: dt.date | None = None,
        dry_run: bool = False,
        contested: Contested | None = None,
    ) -> dict:
        """Move facts on the old default horizon to the current one.

        A fact only the old default had hidden returns to recall. One that was
        filed as superseded, or that ``contested`` finds in dispute with a promoted
        fact or another one coming back, is held instead: left as it was, so a later
        stale sweep still archives it past the grace period. A horizon set by hand
        to the old default's value moves too, so this is a one-off and no sweep runs
        it. Archives nothing.
        """
        today = today or dt.date.today()
        with store_lock(self.root):
            memories = self._load()
            moved, held = self._off_legacy_defaults(memories, today, contested)
            pairs = list(zip(memories, moved, strict=True))
            updated = [old.id for old, new in pairs if old.decay != new.decay]
            restored = [old.id for old, new in pairs if _back_in_recall(old, new, today)]
            if updated and not dry_run:
                self._save(moved)
            return {"updated": updated, "restored": restored, "held": held, "count": len(updated)}

    def _off_legacy_defaults(
        self, memories: list[Memory], today: dt.date, contested: Contested | None
    ) -> tuple[list[Memory], list[str]]:
        """Every fact as the horizon step leaves it, and the ids it holds back."""
        steps = [(m, _off_legacy_default(m, today)) for m in memories]
        returning = [old for old, new in steps if _back_in_recall(old, new, today)]
        cleared = {m.id for m in returning if not self._filed_as_superseded(m)}
        peers = [m for m in memories if m.status == Status.promoted or m.id in cleared]
        after: list[Memory] = []
        held: list[str] = []
        for old, new in steps:
            if _back_in_recall(old, new, today) and (
                old.id not in cleared
                or (contested is not None and contested(old, peers))
            ):
                held.append(old.id)
                new = old
            after.append(new)
        return after, held

    def _filed_as_superseded(self, memory: Memory) -> bool:
        if memory.superseded_by:
            return True
        reason = (self.queue_get(memory.id) or {}).get("reason", "")
        return _SUPERSEDE_REASON.match(reason) is not None

    def reconcile_queue(self, *, dry_run: bool = False) -> dict:
        """Resolve every envelope the registry has moved past.

        The queue is derived from the registry, never the other way round. An
        envelope left behind by a restored, rejected or re-promoted fact keeps
        re-listing it with a reason that stopped being true.
        """
        with store_lock(self.root):
            registry = {m.id: m for m in self._load()}
            stale = sorted(
                snapshot["id"]
                for item in self.queue_list()
                if isinstance(snapshot := item.get("memory"), dict)
                and "id" in snapshot
                and not envelope_is_current(item, registry.get(snapshot["id"]))
            )
            if not dry_run:
                for memory_id in stale:
                    self.resolve_queue(memory_id)
            return {"resolved": stale, "count": len(stale)}

    def backfill_supersede_links(self, *, dry_run: bool = False) -> dict:
        """Recover who retired a fact, and why, from its queue envelope.

        Facts retired before the registry recorded any of that carry it only in
        the envelope, where nothing can act on it: ``restore --by`` and the
        doctor's mass-retirement check both read the registry. Idempotent - only
        superseded records still missing the link are touched.
        """
        with store_lock(self.root):
            memories = self._load()
            updated: list[str] = []
            recovered: list[Memory] = []
            for memory in memories:
                if memory.status == Status.superseded and not memory.superseded_by:
                    memory = self._link_from_envelope(memory) or memory
                    if memory.superseded_by:
                        updated.append(memory.id)
                recovered.append(memory)
            if updated and not dry_run:
                self._save(recovered)
            return {"updated": updated, "count": len(updated)}

    def _link_from_envelope(self, memory: Memory) -> Memory | None:
        envelope = self.queue_get(memory.id)
        match = _SUPERSEDE_REASON.match((envelope or {}).get("reason", ""))
        if match is None:
            return None
        # The envelope was written in the same breath as the retirement, so when
        # it happened is what its file says.
        filed = self.queue_dir / f"{memory.id}.json"
        return memory.model_copy(
            update={
                "superseded_by": match.group(1),
                "superseded_reason": match.group(2),
                "superseded_at": dt.date.fromtimestamp(filed.stat().st_mtime),
            }
        )

    def purge_queue_done(self, keep_days: int, *, dry_run: bool = False) -> dict:
        """Hard-delete resolved queue envelopes older than ``keep_days`` (pure cruft)."""
        with store_lock(self.root):
            done = self.queue_dir / "_done"
            if not done.exists():
                return {"purged": [], "count": 0}
            cutoff = dt.datetime.now(dt.UTC).timestamp() - keep_days * 86400
            purged: list[str] = []
            for path in sorted(done.glob("*.json")):
                try:
                    if path.stat().st_mtime < cutoff:
                        if not dry_run:
                            path.unlink()
                        purged.append(path.name)
                except OSError:
                    pass
            return {"purged": purged, "count": len(purged)}


def _off_legacy_default(memory: Memory, today: dt.date) -> Memory:
    """The fact as the horizon step leaves it."""
    if memory.decay != LEGACY_DEFAULT_DECAY:
        return memory
    moved = memory.model_copy(update={"decay": DEFAULT_DECAY})
    if moved.status == Status.stale and not is_stale(moved, today=today):
        return moved.model_copy(update={"status": Status.promoted})
    return moved


def _back_in_recall(old: Memory, new: Memory, today: dt.date) -> bool:
    """Whether the horizon step brings a fact recall was hiding back into it."""
    if new.decay == old.decay:
        return False
    hidden = old.status == Status.stale or (
        old.status == Status.promoted and is_stale(old, today=today)
    )
    return hidden and new.status == Status.promoted and not is_stale(new, today=today)


def _outranks(a: Memory, b: Memory) -> bool:
    """True when ``a`` should be kept over duplicate ``b``: higher confidence, then
    more recently verified (an unverified fact sorts oldest)."""
    floor = dt.date.min
    return (a.confidence, a.last_verified or floor) >= (b.confidence, b.last_verified or floor)


def _project_from_source(source: str) -> str | None:
    """Recover the project slug from a ``harness:<tool>:<project>`` capture source."""
    parts = source.split(":")
    if len(parts) >= 3 and parts[0] == "harness":
        return ":".join(parts[2:]) or None
    return None


def _render_archive_body(memories: list[Memory]) -> str:
    """Human-readable listing of archived facts; the recoverable data is the frontmatter."""
    if not memories:
        return "# Archive\n\n_Empty._\n"
    by_status: dict[str, list[Memory]] = {}
    for m in memories:
        by_status.setdefault(m.status.value, []).append(m)
    lines = ["# Archive", "", "Compacted out of the live registry. Recoverable from frontmatter."]
    for status in sorted(by_status):
        lines.append(f"\n## {status}\n")
        lines.extend(f"- {render_safe(m.fact)} ({m.id})" for m in by_status[status])
    return "\n".join(lines) + "\n"


def _render_body(memories: list[Memory]) -> str:
    promoted = [m for m in memories if m.status == Status.promoted]
    if not promoted:
        return "# Memory\n\n_No promoted memories yet._\n"
    by_kind: dict[str, list[Memory]] = {}
    for m in promoted:
        by_kind.setdefault(m.kind.value, []).append(m)
    lines = ["# Memory"]
    for kind in sorted(by_kind):
        lines.append(f"\n## {kind}\n")
        lines.extend(f"- {render_safe(m.fact)}" for m in by_kind[kind])
    return "\n".join(lines) + "\n"
