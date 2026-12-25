import datetime as dt
import os
import stat
import subprocess
import sys

from click import unstyle
from typer.testing import CliRunner

from engram.cli.main import app
from engram.core.schema import Kind, Memory, Status
from engram.core.store import MarkdownStore

runner = CliRunner()


def _seed_promoted(store_dir):
    store = MarkdownStore(store_dir)
    store.add(Memory(fact="prefers pnpm", kind=Kind.tooling, status=Status.promoted))


def test_gen_context_write_leaves_original_intact_on_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_STORE", str(tmp_path / "store"))
    _seed_promoted(tmp_path / "store")
    target = tmp_path / "AGENTS.md"
    original = "# Project\noriginal content\n"
    target.write_text(original, encoding="utf-8")

    def boom(*_a, **_k):
        raise OSError("simulated interrupt")

    monkeypatch.setattr(os, "replace", boom)
    result = runner.invoke(app, ["gen-context", "--write", str(target)])
    assert result.exit_code != 0
    # Atomic write: a failed swap leaves the user's file exactly as it was.
    assert target.read_text(encoding="utf-8") == original


def test_gen_context_write_preserves_mode_without_store_artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_STORE", str(tmp_path / "store"))
    _seed_promoted(tmp_path / "store")
    target = tmp_path / "AGENTS.md"
    target.write_text("# Project\n", encoding="utf-8")
    os.chmod(target, 0o644)

    result = runner.invoke(app, ["gen-context", "--write", str(target)])
    assert result.exit_code == 0
    text = target.read_text(encoding="utf-8")
    assert "# Project" in text and "prefers pnpm" in text
    # The user's own file keeps its mode - not tightened to 0600.
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    # No store machinery littered beside the user's file.
    assert not (tmp_path / ".bak").exists()
    assert not (tmp_path / "audit.jsonl").exists()


def test_cli_reports_store_format_error_cleanly(tmp_path):
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    (store_dir / "memory.md").write_text("garbage without frontmatter", encoding="utf-8")
    env = {**os.environ, "ENGRAM_STORE": str(store_dir)}
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.argv = ['engram', 'list']; "
            "from engram.cli.main import main; main()",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    assert "frontmatter" in proc.stderr.lower()


def test_migrate_projects_backfills_from_source(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    store = MarkdownStore(store_dir)
    mem = store.add(
        Memory(
            fact="uses uv for dependency management",
            kind=Kind.tooling,
            source="harness:claude-code:-Users-alice-engram",
        )
    )

    dry = runner.invoke(app, ["migrate-projects"])
    assert dry.exit_code == 0
    assert MarkdownStore(store_dir).get(mem.id).project is None

    applied = runner.invoke(app, ["migrate-projects", "--apply"])
    assert applied.exit_code == 0
    assert MarkdownStore(store_dir).get(mem.id).project == "-Users-alice-engram"

    again = runner.invoke(app, ["migrate-projects", "--apply"])
    assert "0 fact" in again.stdout


def _enable_auto_refresh(monkeypatch, store_dir, target):
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    monkeypatch.setenv("ENGRAM_RECALL_AUTO_REFRESH", "true")
    monkeypatch.setenv("ENGRAM_RECALL_REFRESH_TARGETS", str(target))
    target.write_text("<!-- engram:begin -->\nold\n<!-- engram:end -->\n", encoding="utf-8")
    os.chmod(target, 0o644)


def test_auto_refresh_on_promote(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    target = tmp_path / "AGENTS.md"
    _enable_auto_refresh(monkeypatch, store_dir, target)
    store = MarkdownStore(store_dir)
    mem = store.add(Memory(fact="prefers ripgrep for searching code", kind=Kind.tooling))
    store.enqueue(mem, dest="memory.md")

    result = runner.invoke(app, ["promote", mem.id, "--confirm"])
    assert result.exit_code == 0

    text = target.read_text(encoding="utf-8")
    assert "ripgrep" in text and "old" not in text
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    # Refresh uses the user-file path, not store machinery: nothing littered beside it.
    assert not (tmp_path / ".bak").exists()
    assert not (tmp_path / "audit.jsonl").exists()


def test_auto_refresh_on_forget(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    target = tmp_path / "CLAUDE.md"
    _enable_auto_refresh(monkeypatch, store_dir, target)
    store = MarkdownStore(store_dir)
    mem = store.add(Memory(fact="prefers ripgrep for searching code", status=Status.promoted))
    # Seed the block with the fact so we can prove forget removes it.
    runner.invoke(app, ["gen-context", "--write", str(target)])
    assert "ripgrep" in target.read_text(encoding="utf-8")

    result = runner.invoke(app, ["forget", mem.id])
    assert result.exit_code == 0
    assert "ripgrep" not in target.read_text(encoding="utf-8")


def test_auto_refresh_on_sync_apply(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    target = tmp_path / "AGENTS.md"
    _enable_auto_refresh(monkeypatch, store_dir, target)
    monkeypatch.setenv("ENGRAM_AUTOPROMOTE", "true")
    store = MarkdownStore(store_dir)
    store.add(Memory(fact="prefers fd over find for file search", kind=Kind.tooling))

    result = runner.invoke(app, ["sync", "--apply"])
    assert result.exit_code == 0
    assert "fd over find" in target.read_text(encoding="utf-8")


def test_no_auto_refresh_when_disabled(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    target = tmp_path / "AGENTS.md"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    monkeypatch.delenv("ENGRAM_RECALL_AUTO_REFRESH", raising=False)
    monkeypatch.setenv("ENGRAM_RECALL_REFRESH_TARGETS", str(target))
    original = "<!-- engram:begin -->\nold\n<!-- engram:end -->\n"
    target.write_text(original, encoding="utf-8")
    store = MarkdownStore(store_dir)
    mem = store.add(Memory(fact="prefers ripgrep for searching code", status=Status.promoted))

    runner.invoke(app, ["forget", mem.id])
    assert target.read_text(encoding="utf-8") == original


def test_gc_dry_run_reports_without_mutating(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    store = MarkdownStore(store_dir)
    store.add(Memory(fact="a rejected fact here", status=Status.rejected))

    result = runner.invoke(app, ["gc", "--rejected"])
    assert result.exit_code == 0
    assert "dry-run" in result.stdout and "rejected" in result.stdout
    # Nothing moved on a dry run.
    assert any(m.status == Status.rejected for m in MarkdownStore(store_dir).list())
    assert not (store_dir / "archive.md").exists()


def test_gc_apply_archives_rejected(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    store = MarkdownStore(store_dir)
    drop = store.add(Memory(fact="a rejected fact here", status=Status.rejected))

    result = runner.invoke(app, ["gc", "--apply", "--rejected"])
    assert result.exit_code == 0
    reloaded = MarkdownStore(store_dir)
    assert drop.id not in [m.id for m in reloaded.list()]
    assert drop.id in [m.id for m in reloaded.list_archived()]


def test_gc_apply_migrate_backfills(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    store = MarkdownStore(store_dir)
    mem = store.add(
        Memory(fact="uses uv here", source="harness:claude-code:-Users-bob-app")
    )

    result = runner.invoke(app, ["gc", "--apply", "--migrate"])
    assert result.exit_code == 0
    assert MarkdownStore(store_dir).get(mem.id).project == "-Users-bob-app"


def test_gc_horizon_flag_moves_the_old_default(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    mem = MarkdownStore(store_dir).add(Memory(fact="uses uv here", decay="180d"))

    swept = runner.invoke(app, ["gc", "--apply"])
    assert swept.exit_code == 0
    assert MarkdownStore(store_dir).get(mem.id).decay == "180d"

    result = runner.invoke(app, ["gc", "--apply", "--horizon"])
    assert result.exit_code == 0
    assert MarkdownStore(store_dir).get(mem.id).decay == "2y"


def test_gc_horizon_flag_beside_another_step_is_refused_before_anything_is_written(
    tmp_path, monkeypatch
):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    mem = MarkdownStore(store_dir).add(Memory(fact="uses uv here", decay="180d"))

    result = runner.invoke(app, ["gc", "--apply", "--horizon", "--stale"])

    assert result.exit_code != 0
    assert "--horizon" in unstyle(result.output)
    assert MarkdownStore(store_dir).get(mem.id).decay == "180d"


def test_doctor_fix_archives_long_dead_stale(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    monkeypatch.setenv("ENGRAM_GC_STALE_GRACE_DAYS", "30")
    store = MarkdownStore(store_dir)
    dead = store.add(
        Memory(
            fact="long dead stale fact here",
            status=Status.promoted,
            decay="30d",
            learned_at=dt.date(2020, 1, 1),
        )
    )

    result = runner.invoke(app, ["doctor", "--fix"])
    assert result.exit_code == 0
    assert "fixed:" in result.stdout
    assert dead.id in [m.id for m in MarkdownStore(store_dir).list_archived()]


def test_stats_reports_shape(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    store = MarkdownStore(store_dir)
    store.add(Memory(fact="prefers pnpm", kind=Kind.tooling, status=Status.promoted))

    result = runner.invoke(app, ["stats"])
    assert result.exit_code == 0
    assert "total: 1" in result.stdout
    assert "by_status:" in result.stdout
    assert "store_bytes:" in result.stdout


def test_forget_reports_truthful_wording(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    store = MarkdownStore(store_dir)
    mem = store.add(Memory(fact="prefers pnpm", kind=Kind.tooling, status=Status.promoted))

    result = runner.invoke(app, ["forget", mem.id])
    assert result.exit_code == 0
    assert "removed" in result.stdout
    assert "may retain" in result.stdout
    assert "forgotten" not in result.stdout


def test_queue_lists_unenveloped_pending_with_marker(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    store = MarkdownStore(store_dir)
    store.add(Memory(fact="prefers pnpm", kind=Kind.tooling))
    store.add(Memory(fact="prefers uv", kind=Kind.tooling))
    enqueued = store.add(Memory(fact="VAT is 12345678X", kind=Kind.fiscal))
    store.enqueue(enqueued, dest="memory.md", reason="needs review")

    result = runner.invoke(app, ["queue"])

    assert result.exit_code == 0
    data_rows = [line for line in result.stdout.splitlines() if line.startswith("mem-")]
    assert len(data_rows) == 3
    assert result.stdout.count("[envelope]") == 1
    assert "3 awaiting review (1 with envelope)" in result.stdout


def test_queue_shows_dispute_envelope_on_a_promoted_fact(tmp_path, monkeypatch):
    """A promoted fact under live dispute must render with the [envelope]
    marker, not just be visible to pending_reviews() itself."""
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    store = MarkdownStore(store_dir)
    disputed = store.add(
        Memory(
            fact="The user prefers TypeScript for all new backend services.",
            status=Status.promoted,
            last_verified=dt.date.today(),
        )
    )
    store.enqueue(disputed, dest="memory.md", reason="disputed by mem-9999: reported gone")

    result = runner.invoke(app, ["queue"])

    assert result.exit_code == 0
    assert "[envelope]" in result.stdout


def test_queue_is_silent_when_nothing_is_awaiting_review(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_STORE", str(store_dir))
    MarkdownStore(store_dir)

    result = runner.invoke(app, ["queue"])

    assert result.exit_code == 0
    assert result.stdout == ""
