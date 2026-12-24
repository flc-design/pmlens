"""Writes and reads in .pm/ follow no symlink a repository shipped there (PMSERV-277).

git checks symlinks out as links, so a cloned repository can put
``.pm/.locks/.gitignore``, ``.pm/.locks``, ``.pm/daily`` or a ledger file in
place as a link. pmlens used to write through them: a dangling ``.gitignore``
link created git's global excludes file with ``*`` in it, a linked ``.locks``
put lock files elsewhere (filelock truncates a same-named file there), and
``pm_log`` wrote into whatever ``daily`` pointed at. A symlinked ``.pm`` itself
is the user's choice and keeps working.
"""

from __future__ import annotations

import datetime as dt
import os
import stat
import sys
from pathlib import Path

import pytest

import pmlens.server as srv
from pmlens.ledger_errors import LedgerReadError, LedgerWriteRefused
from pmlens.models import DailyLog, DailyLogEntry, LogCategory, Task
from pmlens.storage import (
    _save_tasks,
    _save_yaml,
    add_daily_log,
    add_task,
    init_pm_directory,
    load_daily_log,
    load_decisions,
    load_knowledge,
    load_milestones,
    load_project,
    load_registry,
    load_risks,
    load_tasks,
    load_tracks,
    load_workflows,
)

_NOT_AS_ROOT = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="permission bits do not bind root"
)


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    pm = init_pm_directory(root)
    (pm / "project.yaml").write_text("name: proj\n", encoding="utf-8")
    return pm


def _task(n: int) -> Task:
    return Task(id=f"T-{n:03d}", title=f"t{n}", phase="p")


def _outside(tmp_path: Path) -> Path:
    outside = tmp_path / "outside"
    outside.mkdir()
    return outside


class TestLocks:
    def test_a_dangling_gitignore_link_is_not_written_through(self, tmp_path):
        # The confirmed case: the link pointed at git's global excludes file.
        pm = _project(tmp_path)
        target = _outside(tmp_path) / "git" / "ignore"
        (pm / ".locks").mkdir(exist_ok=True)
        (pm / ".locks" / ".gitignore").symlink_to(target)

        add_task(pm, _task(1))

        assert not target.exists()
        assert (pm / ".locks" / ".gitignore").is_symlink()
        assert [t.id for t in load_tasks(pm)] == ["T-001"]

    def test_a_gitignore_link_to_an_existing_file_is_left_alone(self, tmp_path):
        pm = _project(tmp_path)
        target = _outside(tmp_path) / "notes.txt"
        target.write_text("ORIGINAL", encoding="utf-8")
        (pm / ".locks").mkdir(exist_ok=True)
        (pm / ".locks" / ".gitignore").symlink_to(target)

        add_task(pm, _task(1))

        assert target.read_text(encoding="utf-8") == "ORIGINAL"

    def test_a_symlinked_locks_directory_is_refused(self, tmp_path):
        pm = _project(tmp_path)
        outside = _outside(tmp_path)
        (outside / "tasks.lock").write_text("precious", encoding="utf-8")
        (pm / ".locks").symlink_to(outside, target_is_directory=True)

        with pytest.raises(LedgerWriteRefused, match=r"\.pm/\.locks") as caught:
            add_task(pm, _task(1))

        assert "symlink" in str(caught.value)
        assert sorted(p.name for p in outside.iterdir()) == ["tasks.lock"]
        assert (outside / "tasks.lock").read_text(encoding="utf-8") == "precious"
        assert load_tasks(pm) == []

    def test_a_symlinked_lock_file_is_refused_cleanly(self, tmp_path):
        pm = _project(tmp_path)
        victim = _outside(tmp_path) / "victim"
        victim.write_text("precious", encoding="utf-8")
        (pm / ".locks").mkdir(exist_ok=True)
        (pm / ".locks" / "tasks.lock").symlink_to(victim)

        with pytest.raises(LedgerWriteRefused, match=r"\.pm/\.locks/tasks\.lock"):
            add_task(pm, _task(1))

        assert victim.read_text(encoding="utf-8") == "precious"

    def test_the_gitignore_is_still_seeded(self, tmp_path):
        pm = _project(tmp_path)
        add_task(pm, _task(1))
        assert (pm / ".locks" / ".gitignore").read_text(encoding="utf-8") == "*\n!.gitignore\n"


class TestLedgers:
    def test_a_symlinked_daily_directory_is_refused(self, tmp_path):
        pm = _project(tmp_path)
        outside = _outside(tmp_path)
        (pm / "daily").rmdir()
        (pm / "daily").symlink_to(outside, target_is_directory=True)
        entry = DailyLogEntry(time="10:00", category=LogCategory.NOTE, entry="x")

        with pytest.raises(LedgerReadError, match=r"daily/2026-10-20\.yaml"):  # read first
            add_daily_log(pm, entry, dt.date(2026, 10, 20))
        log = DailyLog(date=dt.date(2026, 10, 20), entries=[entry])
        with pytest.raises(LedgerWriteRefused, match=r"\.pm/daily/"):
            _save_yaml(pm / "daily" / "2026-10-20.yaml", log.model_dump(mode="json"), "x", root=pm)

        assert list(outside.iterdir()) == []

    def test_a_symlinked_ledger_file_is_refused_not_replaced(self, tmp_path):
        # It used to be replaced by a regular file on the first write, silently.
        pm = _project(tmp_path)
        other = _outside(tmp_path) / "tasks.yaml"
        other.write_text("tasks: []\n", encoding="utf-8")
        (pm / "tasks.yaml").symlink_to(other)

        with pytest.raises(LedgerReadError, match=r"tasks\.yaml"):  # read first
            add_task(pm, _task(1))
        with pytest.raises(LedgerWriteRefused, match=r"\.pm/tasks\.yaml"):
            _save_tasks(pm, [_task(1)])

        assert (pm / "tasks.yaml").is_symlink()
        assert other.read_text(encoding="utf-8") == "tasks: []\n"

    def test_a_symlinked_pm_directory_still_works(self, tmp_path):
        real = tmp_path / "synced" / "pm"
        (real / "daily").mkdir(parents=True)
        (real / "project.yaml").write_text("name: proj\n", encoding="utf-8")
        root = tmp_path / "proj"
        root.mkdir()
        (root / ".pm").symlink_to(real, target_is_directory=True)

        add_task(root / ".pm", _task(1))
        entry = DailyLogEntry(time="10:00", category=LogCategory.NOTE, entry="x")
        add_daily_log(root / ".pm", entry, dt.date(2026, 10, 20))

        assert [t.id for t in load_tasks(real)] == ["T-001"]
        assert (real / "daily" / "2026-10-20.yaml").is_file()

    def test_permissions_are_kept_like_before(self, tmp_path):
        pm = _project(tmp_path)
        add_task(pm, _task(1))
        ledger = pm / "tasks.yaml"
        ledger.chmod(0o600)
        add_task(pm, _task(2))
        assert stat.S_IMODE(ledger.stat().st_mode) == 0o600
        ledger.unlink()
        old = os.umask(0o002)
        try:
            add_task(pm, _task(3))
        finally:
            os.umask(old)
        assert stat.S_IMODE(ledger.stat().st_mode) == 0o664


def _pm(tmp_path: Path) -> Path:
    """An empty ``.pm``."""
    pm = tmp_path / "bare" / ".pm"
    pm.mkdir(parents=True)
    return pm


# Text of a file outside the project; it must not reach a response or an error.
_OUTSIDE_TEXT = "outside-the-project"

_READERS = {
    "project.yaml": (load_project, f"name: {_OUTSIDE_TEXT}\n"),
    "tasks.yaml": (
        load_tasks,
        f"tasks:\n- {{id: X-001, title: {_OUTSIDE_TEXT}, phase: p}}\n",
    ),
    "decisions.yaml": (
        load_decisions,
        f"decisions:\n- {{id: ADR-001, title: {_OUTSIDE_TEXT}}}\n",
    ),
    "milestones.yaml": (
        load_milestones,
        f"milestones:\n- {{id: M1, name: {_OUTSIDE_TEXT}}}\n",
    ),
    "risks.yaml": (load_risks, f"risks:\n- {{id: RISK-001, title: {_OUTSIDE_TEXT}}}\n"),
    "knowledge.yaml": (
        load_knowledge,
        f"knowledge:\n- {{id: KR-001, title: {_OUTSIDE_TEXT}}}\n",
    ),
    "workflows.yaml": (load_workflows, f"workflows:\n- {{id: WF-001, name: {_OUTSIDE_TEXT}}}\n"),
    "tracks.yaml": (load_tracks, f"tracks:\n  main: [{_OUTSIDE_TEXT}]\n"),
    "daily/2026-01-02.yaml": (
        lambda pm: load_daily_log(pm, dt.date(2026, 1, 2)),
        f"date: 2026-01-02\nentries:\n- {{time: '09:00', entry: {_OUTSIDE_TEXT}}}\n",
    ),
}


class TestLedgerReads:
    """Reading a ledger follows no link below .pm either (PMSERV-278)."""

    @pytest.mark.parametrize("name", list(_READERS))
    def test_a_linked_ledger_is_refused_without_its_content(self, tmp_path, name):
        reader, text = _READERS[name]
        pm = _pm(tmp_path)
        target = _outside(tmp_path) / "file.yaml"
        target.write_text(text, encoding="utf-8")
        link = pm / name
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(target)

        with pytest.raises(LedgerReadError) as refused:
            reader(pm)

        assert "make .pm itself the symlink" in str(refused.value)
        assert Path(name).name in str(refused.value)
        assert _OUTSIDE_TEXT not in str(refused.value)
        assert str(target) not in str(refused.value)

    def test_a_linked_daily_directory_is_refused(self, tmp_path):
        reader, text = _READERS["daily/2026-01-02.yaml"]
        pm = _pm(tmp_path)
        outside = _outside(tmp_path)
        (outside / "2026-01-02.yaml").write_text(text, encoding="utf-8")
        (pm / "daily").symlink_to(outside, target_is_directory=True)
        with pytest.raises(LedgerReadError, match="symlink"):
            reader(pm)

    def test_a_dangling_link_is_refused_not_read_as_empty(self, tmp_path):
        pm = _pm(tmp_path)
        (pm / "tasks.yaml").symlink_to(tmp_path / "nowhere.yaml")
        with pytest.raises(LedgerReadError, match="symlink"):
            load_tasks(pm)

    def test_the_tools_do_not_return_the_targets_text(self, tmp_path):
        from pmlens.server import pm_dashboard, pm_status, pm_tasks

        pm = _pm(tmp_path)
        (pm / "project.yaml").write_text("name: demo\n", encoding="utf-8")
        target = _outside(tmp_path) / "file.yaml"
        target.write_text(_READERS["tasks.yaml"][1], encoding="utf-8")
        (pm / "tasks.yaml").symlink_to(target)
        for tool in (pm_tasks, pm_status, pm_dashboard):
            with pytest.raises(LedgerReadError) as refused:
                tool(project_path=str(pm.parent))
            assert _OUTSIDE_TEXT not in str(refused.value)

    def test_one_linked_ledger_does_not_hide_the_other_projects(self, tmp_path):
        from pmlens.dashboard import render_portfolio_dashboard
        from pmlens.server import pm_init, pm_list

        roots = [tmp_path / "good", tmp_path / "linked"]
        for root in roots:
            root.mkdir()
            pm_init(project_path=str(root))
        target = _outside(tmp_path) / "file.yaml"
        target.write_text(_READERS["tasks.yaml"][1], encoding="utf-8")
        (roots[1] / ".pm" / "tasks.yaml").unlink(missing_ok=True)
        (roots[1] / ".pm" / "tasks.yaml").symlink_to(target)

        listed = {entry["name"]: entry for entry in pm_list()}
        text = render_portfolio_dashboard(format="text")

        assert listed["good"]["status"] == "development"
        assert listed["linked"]["status"] == "unreadable"
        assert "symlink" in listed["linked"]["error"]
        assert _OUTSIDE_TEXT not in str(listed)
        assert "Good" in text and "unreadable" in text
        assert "linked" in render_portfolio_dashboard(format="html")

    @_NOT_AS_ROOT
    @pytest.mark.parametrize("no_dir_fd", [False, True], ids=["here", "as on Windows"])
    @pytest.mark.parametrize("folder", ["closed/.pm", "closed"])
    def test_a_folder_without_permission_does_not_stop_the_other_projects(
        self, tmp_path, monkeypatch, folder, no_dir_fd
    ):
        from pmlens import utils
        from pmlens.dashboard import render_portfolio_dashboard
        from pmlens.server import pm_cleanup, pm_discover, pm_init, pm_list

        monkeypatch.setattr(utils, "_no_dir_fd", lambda: no_dir_fd)
        for name in ("good", "closed", "bare"):
            (tmp_path / name).mkdir()
            pm_init(project_path=str(tmp_path / name))
        (tmp_path / "bare" / ".pm" / "project.yaml").unlink()
        (tmp_path / folder).chmod(0)
        try:
            listed = {entry["name"]: entry for entry in pm_list()}
            pages = [render_portfolio_dashboard(format=f) for f in ("text", "html")]
            found = pm_discover(scan_path=str(tmp_path))["found"]
            pm_cleanup()
        finally:
            (tmp_path / folder).chmod(0o755)

        assert listed["good"]["status"] == "development"
        assert listed["closed"]["status"] == "unreadable"
        assert "Permission denied" in listed["closed"]["error"]
        assert listed["bare"]["status"] == "missing_data"
        for page in pages:
            assert "closed" in page and "unreadable" in page
        assert found == 1
        # What cannot be looked at stays registered; what is gone does not.
        assert [entry["name"] for entry in pm_list()] == ["good", "closed"]

    def test_a_registry_entry_that_leads_nowhere_does_not_stop_them_either(self, tmp_path):
        from pmlens.dashboard import render_portfolio_dashboard
        from pmlens.models import Registry, RegistryEntry
        from pmlens.server import pm_cleanup, pm_init, pm_list
        from pmlens.storage import _save_registry

        for name in ("good", "loop", "looped"):
            (tmp_path / name).mkdir()
        pm_init(project_path=str(tmp_path / "good"))
        (tmp_path / "loop" / ".pm").symlink_to(".pm")
        (tmp_path / "looped" / ".pm").mkdir()
        (tmp_path / "looped" / ".pm" / "project.yaml").symlink_to("project.yaml")
        names = ["good", "loop", "looped", "gone", "nul\0"]
        entries = [RegistryEntry(path=str(tmp_path / name), name=name) for name in names]
        _save_registry(Registry(projects=entries))

        assert [entry["status"] for entry in pm_list()] == ["development"] + ["missing_data"] * 4
        assert "Good" in render_portfolio_dashboard(format="text")
        assert pm_cleanup()["removed"] == 4
        assert [entry["name"] for entry in pm_list()] == ["good"]

    @_NOT_AS_ROOT
    def test_a_ledger_without_read_permission_is_not_called_a_symlink(self, tmp_path):
        pm = _pm(tmp_path)
        (pm / "tasks.yaml").write_text("tasks: []\n", encoding="utf-8")
        (pm / "tasks.yaml").chmod(0)
        with pytest.raises(LedgerReadError) as refused:
            load_tasks(pm)
        assert str(refused.value) == (
            "tasks.yaml: the file could not be opened (Permission denied)"
        )

    def test_verify_commands_do_not_come_through_a_link(self, tmp_path):
        from pmlens.prompt_pack import read_verify_commands

        pm = _pm(tmp_path)
        target = _outside(tmp_path) / "file.yaml"
        target.write_text(f"verify_commands: [{_OUTSIDE_TEXT}]\n", encoding="utf-8")
        (pm / "project.yaml").symlink_to(target)
        assert read_verify_commands(pm) == []

    def test_what_is_not_a_plain_utf8_file_is_refused(self, tmp_path, monkeypatch):
        pm = _pm(tmp_path)
        ledger = pm / "tasks.yaml"
        os.mkfifo(ledger)  # opening it for reading would wait for a writer
        with pytest.raises(LedgerReadError, match="not a regular file$"):
            load_tasks(pm)
        ledger.unlink()
        ledger.write_bytes(b"tasks: \xff\n")
        with pytest.raises(LedgerReadError, match="UTF-8"):
            load_tasks(pm)
        monkeypatch.setattr("pmlens.storage._LEDGER_MAX_BYTES", 10)
        ledger.write_text("tasks: []\n# more\n", encoding="utf-8")
        with pytest.raises(LedgerReadError, match="larger than 10 bytes$"):
            load_tasks(pm)

    def test_a_symlinked_pm_directory_is_read(self, tmp_path):
        real = _outside(tmp_path)
        (real / "daily").mkdir()
        for name, (_, text) in _READERS.items():
            (real / name).write_text(text, encoding="utf-8")
        root = tmp_path / "linked"
        root.mkdir()
        (root / ".pm").symlink_to(real, target_is_directory=True)
        assert load_project(root / ".pm").name == _OUTSIDE_TEXT
        assert [t.title for t in load_tasks(root / ".pm")] == [_OUTSIDE_TEXT]
        assert load_tracks(root / ".pm") == {"main": [_OUTSIDE_TEXT]}
        assert len(_READERS["daily/2026-01-02.yaml"][0](root / ".pm").entries) == 1

    def test_the_home_registry_may_still_be_a_link(self, tmp_path):
        target = _outside(tmp_path) / "registry.yaml"
        target.write_text("projects:\n- {path: /x, name: x}\n", encoding="utf-8")
        home = tmp_path / "home-pm"
        home.mkdir()
        (home / "registry.yaml").symlink_to(target)
        assert [p.name for p in load_registry(home).projects] == ["x"]

    def test_crlf_ledgers_read_as_before(self, tmp_path):
        pm = _pm(tmp_path)
        (pm / "project.yaml").write_bytes(b"name: demo\r\ndescription: |\r\n  a\r\n  b\r\n")
        assert load_project(pm).description == "a\nb\n"


def test_the_tool_reports_the_refusal_without_raising_raw_os_errors(tmp_path):
    pm = _project(tmp_path)
    (pm / ".locks").symlink_to(_outside(tmp_path), target_is_directory=True)
    with pytest.raises(LedgerWriteRefused) as caught:
        srv.pm_add_task(title="t", phase="p", project_path=str(pm.parent))
    message = str(caught.value)
    assert message.startswith("refusing to write .pm/.locks")
    assert "make .pm itself the symlink" in message


# ─── SQLite stores (memory.db, drafts.db) ────────────


def _sqlite_file(path: Path) -> bytes:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE victim (x TEXT)")
        conn.execute("INSERT INTO victim VALUES ('precious')")
    return path.read_bytes()


class TestSqliteStores:
    def test_a_dangling_memory_db_link_is_refused_and_creates_nothing(self, tmp_path):
        from pmlens.memory import MemoryStore

        pm = _project(tmp_path)
        target = _outside(tmp_path) / "loot.db"
        (pm / "memory.db").symlink_to(target)

        with pytest.raises(LedgerWriteRefused, match=r"\.pm/memory\.db"):
            MemoryStore(pm / "memory.db", global_db_path=None)

        assert not target.exists()
        assert sorted(p.name for p in target.parent.iterdir()) == []

    def test_a_memory_db_link_to_another_database_is_refused(self, tmp_path):
        from pmlens.memory import MemoryStore

        pm = _project(tmp_path)
        other = _outside(tmp_path) / "other.db"
        before = _sqlite_file(other)
        (pm / "memory.db").symlink_to(other)

        with pytest.raises(LedgerWriteRefused):
            MemoryStore(pm / "memory.db", global_db_path=None)
        with pytest.raises(LedgerWriteRefused):
            MemoryStore(pm / "memory.db", global_db_path=None, readonly=True)

        assert other.read_bytes() == before

    def test_a_symlinked_sidecar_is_refused(self, tmp_path):
        from pmlens.memory import MemoryStore

        pm = _project(tmp_path)
        MemoryStore(pm / "memory.db", global_db_path=None).close()
        victim = _outside(tmp_path) / "victim"
        victim.write_text("precious", encoding="utf-8")
        for sidecar in ("memory.db-wal", "memory.db-shm"):
            (pm / sidecar).unlink(missing_ok=True)
        (pm / "memory.db-wal").symlink_to(victim)

        with pytest.raises(LedgerWriteRefused, match="-wal"):
            MemoryStore(pm / "memory.db", global_db_path=None)
        assert victim.read_text(encoding="utf-8") == "precious"

    def test_a_link_swapped_in_after_the_check_is_caught_by_sqlite_itself(
        self, tmp_path, monkeypatch
    ):
        import pmlens.safe_sqlite as safe_sqlite
        from pmlens.utils import FileRefusedError

        pm = _project(tmp_path)
        other = _outside(tmp_path) / "other.db"
        before = _sqlite_file(other)
        (pm / "memory.db").symlink_to(other)
        decoy = os.stat(other)  # what a check before the swap would have seen
        monkeypatch.setattr(
            safe_sqlite, "_lstat_at", lambda name, fd, d: decoy if name == "memory.db" else None
        )

        with pytest.raises(FileRefusedError, match="changed while it was being opened"):
            safe_sqlite.connect_store(pm / "memory.db", schema=safe_sqlite.StoreSchema())
        assert other.read_bytes() == before

    def test_regular_stores_and_a_symlinked_pm_still_work(self, tmp_path):
        from pmlens.memory import MemoryStore
        from pmlens.models import Memory

        real = tmp_path / "synced" / "pm"
        real.mkdir(parents=True)
        root = tmp_path / "proj"
        root.mkdir()
        (root / ".pm").symlink_to(real, target_is_directory=True)
        store = MemoryStore(root / ".pm" / "memory.db", global_db_path=None)
        try:
            store.save(Memory(session_id="s", content="kept", project="p"))
            assert [m.content for m in store.get_recent(limit=5)] == ["kept"]
        finally:
            store.close()
        assert (real / "memory.db").is_file()

    def test_a_dangling_drafts_db_link_is_refused_and_creates_nothing(self, tmp_path):
        from pmlens.draft_store import DraftStore
        from pmlens.models import PmServerError

        pm = _project(tmp_path)
        target = _outside(tmp_path) / "stolen.db"
        (pm / "drafts.db").symlink_to(target)

        with pytest.raises(PmServerError, match=r"\.pm/drafts\.db"):
            DraftStore(pm / "drafts.db")
        assert not target.exists()

    def test_pm_status_reports_linked_stores_without_opening_them(self, tmp_path):
        pm = _project(tmp_path)
        outside = _outside(tmp_path)
        target = outside / "stolen.db"
        (pm / "drafts.db").symlink_to(target)
        (pm / "memory.db").symlink_to(outside / "mem.db")

        status = srv.pm_status(project_path=str(pm.parent))

        codes = {w["code"]: w for w in status["warnings"]}
        assert "draft_store_refused" in codes
        assert "memory.db" in codes["symlinks_in_pm_refused"]["message"]
        assert "drafts.db" in codes["symlinks_in_pm_refused"]["message"]
        assert status["diagnostics"]["x_drafts_pending"] is None
        assert not target.exists()

    def test_the_lens_stamp_does_not_block_on_a_fifo(self, tmp_path):
        import time

        pm = _project(tmp_path)
        os.mkfifo(pm / "memory.db")
        started = time.monotonic()
        assert srv._db_stamp(pm / "memory.db") == (False, 0, 0, 0)
        assert time.monotonic() - started < 2


# ─── rule files (CLAUDE.md / AGENTS.md) ──────────────


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root


class TestRuleFiles:
    def test_a_link_to_a_file_outside_the_project_is_neither_read_nor_written(self, tmp_path):
        from pmlens.rules import ensure_claudemd, get_rules_status, inject_pm_rules

        root = _repo(tmp_path)
        zshrc = _outside(tmp_path) / ".zshrc"
        zshrc.write_text("export PATH=/usr/bin\n", encoding="utf-8")
        (root / "CLAUDE.md").symlink_to(zshrc)
        (root / "AGENTS.md").symlink_to(zshrc)

        message = ensure_claudemd(root)
        summary = inject_pm_rules(root, target="all")
        status = get_rules_status(root)

        assert message.startswith(
            "left CLAUDE.md unchanged: CLAUDE.md is a symlink to a file outside"
        )
        assert {r.status for r in summary.results} == {"failed"}
        assert all("outside the project" in r.message for r in summary.results)
        assert all("refused" in v for v in status.values())
        assert zshrc.read_text(encoding="utf-8") == "export PATH=/usr/bin\n"
        assert sorted(p.name for p in zshrc.parent.iterdir()) == [".zshrc"]  # no backup there

    def test_a_dangling_link_outside_is_not_created(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        target = _outside(tmp_path) / "AGENTS.md"
        (root / "AGENTS.md").symlink_to(target)

        summary = inject_pm_rules(root, target="codex")

        assert summary.results[0].status == "failed"
        assert not target.exists()

    def test_agents_md_linked_to_claude_md_keeps_working(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / "CLAUDE.md").write_text("# Team rules\n", encoding="utf-8")
        (root / "AGENTS.md").symlink_to("CLAUDE.md")

        summary = inject_pm_rules(root, target="all")

        assert summary.overall_status != "failed"
        text = (root / "CLAUDE.md").read_text(encoding="utf-8")
        assert text.startswith("# Team rules\n") and text.count("pm-server:begin") == 1
        assert (root / "AGENTS.md").is_symlink()

    def test_a_dangling_link_inside_the_project_creates_its_target(self, tmp_path):
        from pmlens.rules import ensure_claudemd

        root = _repo(tmp_path)
        (root / "CLAUDE.md").symlink_to("AGENTS.md")

        assert ensure_claudemd(root) == "created CLAUDE.md with PM Lens rules"
        assert (root / "CLAUDE.md").is_symlink()
        assert "pm-server:begin" in (root / "AGENTS.md").read_text(encoding="utf-8")

    @pytest.mark.parametrize("into", [".git", ".pm"])
    def test_links_into_git_or_pm_are_refused(self, tmp_path, into):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / into / "hooks").mkdir(parents=True)
        hook = root / into / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\n", encoding="utf-8")
        (root / "CLAUDE.md").symlink_to(hook)

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert hook.read_text(encoding="utf-8") == "#!/bin/sh\n"

    def test_a_link_through_a_linked_directory_is_refused(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        outside = _outside(tmp_path)
        (outside / "rules.md").write_text("ORIGINAL", encoding="utf-8")
        (root / "docs").symlink_to(outside, target_is_directory=True)
        (root / "CLAUDE.md").symlink_to("docs/rules.md")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert (outside / "rules.md").read_text(encoding="utf-8") == "ORIGINAL"

    def test_a_fifo_rule_file_does_not_hang_status(self, tmp_path):
        import time

        from pmlens.rules import get_rules_status

        root = _repo(tmp_path)
        os.mkfifo(root / "CLAUDE.md")
        started = time.monotonic()
        status = get_rules_status(root)
        assert time.monotonic() - started < 2
        assert "refused" in status["claude_code"]

    def test_a_planted_backup_name_is_not_written_through(self, tmp_path, monkeypatch):
        import datetime as real_dt

        import pmlens.rules as rules
        from pmlens.rules import inject_pm_rules

        class Frozen(real_dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 10, 20, 12, 0, 0)

        monkeypatch.setattr(rules, "datetime", Frozen)
        root = _repo(tmp_path)
        (root / "CLAUDE.md").write_text("# Team rules\n", encoding="utf-8")
        victim = _outside(tmp_path) / "victim"
        victim.write_text("precious", encoding="utf-8")
        (root / "CLAUDE.md.bak.20261020-120000").symlink_to(victim)

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "appended"
        assert victim.read_text(encoding="utf-8") == "precious"
        assert summary.results[0].backup_path.name == "CLAUDE.md.bak.20261020-120000-1"
        assert summary.results[0].backup_path.read_text(encoding="utf-8") == "# Team rules\n"


# ─── review fixes (PMSERV-277 adversarial review) ────


class TestReviewFixes:
    def test_a_case_variant_of_git_is_refused(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / ".git").mkdir()
        config = root / ".git" / "config"
        config.write_text("[core]\n", encoding="utf-8")
        (root / "CLAUDE.md").symlink_to(".GIT/config")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert config.read_text(encoding="utf-8") == "[core]\n"
        assert sorted(p.name for p in (root / ".git").iterdir()) == ["config"]

    def test_a_case_variant_is_refused_by_name_before_git_exists(self, tmp_path):
        # Without a .git to compare identities with, the name check alone holds.
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / "CLAUDE.md").symlink_to(".GIT/hooks/pre-commit")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert not (root / ".GIT").exists()

    def test_a_link_into_a_pm_alias_is_refused(self, tmp_path):
        from pmlens.rules import ensure_claudemd

        root = _repo(tmp_path)
        (root / "data").mkdir()
        (root / "data" / "tasks.yaml").write_text("tasks: []\n", encoding="utf-8")
        (root / ".pm").symlink_to("data", target_is_directory=True)
        (root / "CLAUDE.md").symlink_to("data/tasks.yaml")

        assert ensure_claudemd(root).startswith("left CLAUDE.md unchanged")
        assert (root / "data" / "tasks.yaml").read_text(encoding="utf-8") == "tasks: []\n"

    def test_a_crlf_rule_file_that_is_current_is_left_alone(self, tmp_path):
        from pmlens.rules import _render_template, inject_pm_rules

        root = _repo(tmp_path)
        text = "# Team\n\n" + _render_template() + "\n"
        (root / "AGENTS.md").write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
        before = (root / "AGENTS.md").read_bytes()

        summary = inject_pm_rules(root, target="codex")

        assert summary.results[0].status == "skipped"
        assert (root / "AGENTS.md").read_bytes() == before
        assert not [p for p in root.iterdir() if ".bak." in p.name]

    def test_a_backup_keeps_the_originals_permissions_and_times(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        claude = root / "CLAUDE.md"
        claude.write_text("# Private\n", encoding="utf-8")
        claude.chmod(0o640)
        os.utime(claude, (1_700_000_000, 1_700_000_000))

        summary = inject_pm_rules(root, target="claude-code")

        backup = summary.results[0].backup_path
        assert stat.S_IMODE(backup.stat().st_mode) == 0o640
        assert int(backup.stat().st_mtime) == 1_700_000_000
        assert stat.S_IMODE(claude.stat().st_mode) == 0o640

    def test_a_directory_without_read_permission_still_takes_writes(self, tmp_path):
        pm = _project(tmp_path)
        (pm / "daily").chmod(0o300)
        entry = DailyLogEntry(time="10:00", category=LogCategory.NOTE, entry="x")
        try:
            add_daily_log(pm, entry, dt.date(2026, 10, 20))
        finally:
            (pm / "daily").chmod(0o755)
        assert (pm / "daily" / "2026-10-20.yaml").is_file()

    def test_sqlite_uris_have_an_empty_authority(self):
        from pathlib import PurePosixPath, PureWindowsPath

        from pmlens.safe_sqlite import _file_uri

        assert _file_uri(PurePosixPath("/tmp/a b/x.db")) == "file:///tmp/a%20b/x.db"
        assert _file_uri(PureWindowsPath(r"C:\p\x.db")) == "file:///C:/p/x.db"
        assert (
            _file_uri(PureWindowsPath(r"\\server\share\p\x.db")) == "file:////server/share/p/x.db"
        )

    def test_pm_status_reports_a_linked_sidecar(self, tmp_path):
        from pmlens.draft_store import DraftStore

        pm = _project(tmp_path)
        DraftStore(pm / "drafts.db").close()
        for sidecar in ("drafts.db-wal", "drafts.db-shm"):
            (pm / sidecar).unlink(missing_ok=True)
        victim = _outside(tmp_path) / "victim"
        victim.write_text("precious", encoding="utf-8")
        (pm / "drafts.db-wal").symlink_to(victim)

        status = srv.pm_status(project_path=str(pm.parent))

        codes = {w["code"]: w for w in status["warnings"]}
        assert "draft_store_refused" in codes
        assert "drafts.db-wal" in codes["symlinks_in_pm_refused"]["message"]
        assert status["diagnostics"]["x_drafts_pending"] is None
        assert victim.read_text(encoding="utf-8") == "precious"

    def test_the_home_registry_keeps_a_linked_locks_directory(self, tmp_path):
        from pmlens.storage import load_registry, register_project

        registry_dir = tmp_path / "home_pm"
        registry_dir.mkdir()
        elsewhere = tmp_path / "tmpfs_locks"
        elsewhere.mkdir()
        (registry_dir / ".locks").symlink_to(elsewhere, target_is_directory=True)
        project = tmp_path / "p"
        project.mkdir()

        register_project(project, "p", registry_dir)

        assert [e.name for e in load_registry(registry_dir).projects] == ["p"]

    def test_locks_swapped_for_a_link_while_waiting_are_caught(self, tmp_path, monkeypatch):
        import pmlens.storage as storage

        pm = _project(tmp_path)
        outside = _outside(tmp_path)
        add_task(pm, _task(1))  # .locks exists as a real directory
        real_acquire = storage.FileLock.acquire

        def swap_then_acquire(self, *args, **kwargs):
            (pm / ".locks").rename(pm / ".locks-moved")
            (pm / ".locks").symlink_to(outside, target_is_directory=True)
            return real_acquire(self, *args, **kwargs)

        monkeypatch.setattr(storage.FileLock, "acquire", swap_then_acquire)
        with pytest.raises(LedgerWriteRefused, match=r"\.pm/\.locks"):
            add_task(pm, _task(2))
        assert [t.id for t in load_tasks(pm)] == ["T-001"]

    def test_context_inject_skips_a_linked_memory_db(self, tmp_path):
        import subprocess
        import sys

        pm = _project(tmp_path)
        other = _outside(tmp_path) / "other.db"
        before = _sqlite_file(other)
        (pm / "memory.db").symlink_to(other)

        run = subprocess.run(
            [sys.executable, "-m", "pmlens", "context-inject"],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=pm.parent,
        )

        assert run.returncode == 0, run.stderr
        assert "Traceback" not in run.stderr
        assert other.read_bytes() == before

    def test_rule_files_work_without_dir_fd(self, tmp_path, monkeypatch):
        # Windows: os.open takes no dir_fd; the lstat fallbacks must still
        # back up and write, and write bytes as given (no CR CR LF).
        import pmlens.rules as rules
        import pmlens.utils as utils
        from pmlens.rules import inject_pm_rules

        monkeypatch.setattr(utils, "_no_dir_fd", lambda: True)
        monkeypatch.setattr(rules, "_no_dir_fd", lambda: True)
        root = _repo(tmp_path)
        (root / "CLAUDE.md").write_bytes(b"# Team\r\n")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "appended"
        assert summary.results[0].backup_path.read_bytes() == b"# Team\r\n"
        written = (root / "CLAUDE.md").read_bytes()
        assert written.startswith(b"# Team\n") and b"\r" not in written


class TestClosingRoundFixes:
    @pytest.mark.parametrize("link", ["data/decision_lineage/ADR-001.yaml", "data/a/b/c.md"])
    def test_a_link_through_missing_directories_into_a_pm_alias_is_refused(self, tmp_path, link):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / "data").mkdir()
        (root / "data" / "tasks.yaml").write_text("tasks: []\n", encoding="utf-8")
        (root / ".pm").symlink_to("data", target_is_directory=True)
        (root / "CLAUDE.md").symlink_to(link)

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert sorted(p.name for p in (root / "data").iterdir()) == ["tasks.yaml"]

    def test_backups_work_without_descriptor_utime(self, tmp_path, monkeypatch):
        # Windows CPython has neither fchmod nor utime on a descriptor.
        import pmlens.rules as rules
        import pmlens.utils as utils
        from pmlens.rules import inject_pm_rules

        monkeypatch.setattr(utils, "_no_dir_fd", lambda: True)
        monkeypatch.setattr(rules, "_no_dir_fd", lambda: True)
        monkeypatch.setattr(os, "supports_fd", set())
        monkeypatch.delattr(os, "fchmod")
        root = _repo(tmp_path)
        claude = root / "CLAUDE.md"
        claude.write_text("# Team\n", encoding="utf-8")
        claude.chmod(0o640)
        os.utime(claude, (1_700_000_000, 1_700_000_000))

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "appended"
        backup = summary.results[0].backup_path
        assert stat.S_IMODE(backup.stat().st_mode) == 0o640
        assert int(backup.stat().st_mtime) == 1_700_000_000

    def test_a_search_only_pm_directory_still_takes_writes(self, tmp_path):
        pm = _project(tmp_path)
        add_task(pm, _task(1))
        pm.chmod(0o300)
        try:
            add_task(pm, _task(2))
        finally:
            pm.chmod(0o755)
        assert [t.id for t in load_tasks(pm)] == ["T-001", "T-002"]

    def test_files_get_the_platforms_newlines_as_before(self, tmp_path, monkeypatch):
        from pmlens.rules import ensure_claudemd

        monkeypatch.setattr(os, "linesep", "\r\n")
        pm = _project(tmp_path)
        add_task(pm, _task(1))
        assert b"\r\n" in (pm / "tasks.yaml").read_bytes()
        assert [t.id for t in load_tasks(pm)] == ["T-001"]
        root = _repo(tmp_path)
        ensure_claudemd(root)
        data = (root / "CLAUDE.md").read_bytes()
        assert b"\r\n" in data and b"\r\r" not in data


class TestFinalRoundFixes:
    def test_a_pm_that_is_the_project_root_is_guarded(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / "project.yaml").write_text("name: proj\n", encoding="utf-8")
        (root / ".pm").symlink_to(".", target_is_directory=True)
        (root / "CLAUDE.md").symlink_to("project.yaml")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert (root / "project.yaml").read_text(encoding="utf-8") == "name: proj\n"

    def test_a_pm_above_the_project_root_is_guarded(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = tmp_path / "daily"
        root.mkdir()
        (root / ".pm").symlink_to("..", target_is_directory=True)
        (root / "CLAUDE.md").symlink_to("2026-10-20.md")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert sorted(p.name for p in root.iterdir()) == [".pm", "CLAUDE.md"]

    def test_a_git_that_is_the_project_root_is_guarded(self, tmp_path):
        from pmlens.rules import ensure_claudemd

        root = _repo(tmp_path)
        (root / "hooks").mkdir()
        hook = root / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\n", encoding="utf-8")
        (root / ".git").symlink_to(".", target_is_directory=True)
        (root / "CLAUDE.md").symlink_to("hooks/pre-commit")

        assert ensure_claudemd(root).startswith("left CLAUDE.md unchanged")
        assert hook.read_text(encoding="utf-8") == "#!/bin/sh\n"

    def test_a_pm_kept_outside_still_allows_links_inside_the_project(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / ".git").mkdir()
        (root / "docs").mkdir()
        (root / ".pm").symlink_to(_outside(tmp_path), target_is_directory=True)
        (root / "CLAUDE.md").symlink_to("docs/rules.md")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "created"
        assert "pm-server:begin" in (root / "docs" / "rules.md").read_text(encoding="utf-8")


class TestDryRoundFixes:
    @pytest.mark.parametrize("absolute", [True, False])
    def test_a_separate_git_dir_inside_the_project_is_guarded(self, tmp_path, absolute):
        # git init --separate-git-dir=.gitdata: .git is a file naming the real one.
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / ".gitdata" / "hooks").mkdir(parents=True)
        config = root / ".gitdata" / "config"
        config.write_text("[core]\n", encoding="utf-8")
        gitdir = str(root / ".gitdata") if absolute else ".gitdata"
        (root / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        (root / "AGENTS.md").symlink_to(".gitdata/config")
        (root / "CLAUDE.md").symlink_to(".gitdata/hooks/post-checkout")

        summary = inject_pm_rules(root, target="all")

        assert {r.status for r in summary.results} == {"failed"}
        assert config.read_text(encoding="utf-8") == "[core]\n"
        assert not (root / ".gitdata" / "hooks" / "post-checkout").exists()

    def test_a_worktrees_common_dir_is_guarded(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        common = root / ".gitdata"
        (common / "worktrees" / "wt").mkdir(parents=True)
        (common / "worktrees" / "wt" / "commondir").write_text("../..\n", encoding="utf-8")
        (common / "config").write_text("[core]\n", encoding="utf-8")
        (root / ".git").write_text(f"gitdir: {common / 'worktrees' / 'wt'}\n", encoding="utf-8")
        (root / "CLAUDE.md").symlink_to(".gitdata/config")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert (common / "config").read_text(encoding="utf-8") == "[core]\n"

    def test_a_worktree_elsewhere_still_allows_links_inside_the_project(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        main_git = _outside(tmp_path) / ".git"
        (main_git / "worktrees" / "wt").mkdir(parents=True)
        (main_git / "worktrees" / "wt" / "commondir").write_text("../..\n", encoding="utf-8")
        root = _repo(tmp_path)
        (root / ".git").write_text(f"gitdir: {main_git / 'worktrees' / 'wt'}\n", encoding="utf-8")
        (root / "AGENTS.md").symlink_to("CLAUDE.md")

        summary = inject_pm_rules(root, target="codex")

        assert summary.results[0].status == "created"
        assert "pm-server:begin" in (root / "CLAUDE.md").read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        "gitfile", [b"not a gitfile\n", b"\xff\xfe", b"gitdir: a\x00b\n", b"x" * 5000]
    )
    def test_a_git_file_that_cannot_be_followed_refuses_links(self, tmp_path, gitfile):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / "docs").mkdir()
        (root / ".git").write_bytes(gitfile)
        (root / "CLAUDE.md").symlink_to("docs/rules.md")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert list((root / "docs").iterdir()) == []

    @pytest.mark.parametrize("name", [".pm", ".git"])
    def test_a_dangling_pm_or_git_link_refuses_links(self, tmp_path, name):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / name).symlink_to("docs/pm", target_is_directory=True)
        (root / "CLAUDE.md").symlink_to("docs/pm/tasks.yaml")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert not (root / "docs").exists()

    def test_new_stores_get_sqlites_default_mode(self, tmp_path):
        from pmlens.draft_store import DraftStore
        from pmlens.memory import MemoryStore

        pm = _project(tmp_path)
        old = os.umask(0)
        try:
            MemoryStore(pm / "memory.db", global_db_path=None).close()
            DraftStore(pm / "drafts.db").close()
        finally:
            os.umask(old)
        for name in ("memory.db", "drafts.db"):
            assert stat.S_IMODE((pm / name).stat().st_mode) == 0o644

    def test_a_search_only_pm_directory_keeps_the_stores_and_exports(self, tmp_path):
        from pmlens.draft_store import DraftStore
        from pmlens.memory import MemoryStore
        from pmlens.models import Memory

        pm = _project(tmp_path)
        add_task(pm, _task(1))
        MemoryStore(pm / "memory.db", global_db_path=None).close()
        pm.chmod(0o300)
        try:
            store = MemoryStore(pm / "memory.db", global_db_path=None)
            store.save(Memory(session_id="s", content="kept", project="p"))
            store.close()
            ro = MemoryStore(pm / "memory.db", global_db_path=None, readonly=True)
            assert [m.content for m in ro.get_recent(limit=5)] == ["kept"]
            ro.close()
            drafts = DraftStore(pm / "drafts.db")
            assert drafts.get_pending_count() == 0
            drafts.close()
            pack = srv.pm_prompt_pack(project_path=str(pm.parent))
        finally:
            pm.chmod(0o755)
        assert pack.get("status") != "error", pack
        assert any((pm / "exports").iterdir())

    def test_a_linked_lock_file_is_refused_on_windows_too(self, tmp_path, monkeypatch):
        # filelock raises a bare OSError (no errno) for a reparse point there.
        import pmlens.storage as storage

        pm = _project(tmp_path)
        add_task(pm, _task(1))
        victim = _outside(tmp_path) / "victim"
        victim.write_text("precious", encoding="utf-8")
        (pm / ".locks" / "tasks.lock").unlink(missing_ok=True)
        (pm / ".locks" / "tasks.lock").symlink_to(victim)
        monkeypatch.setattr(storage, "_no_dir_fd", lambda: True)

        def refuse_reparse_points(self, *args, **kwargs):
            if Path(self.lock_file).is_symlink():
                raise OSError(f"Lock file is a reparse point (symlink/junction): {self.lock_file}")
            raise AssertionError("expected the link to be refused")

        monkeypatch.setattr(storage.FileLock, "acquire", refuse_reparse_points)
        with pytest.raises(LedgerWriteRefused, match=r"\.pm/\.locks/tasks\.lock"):
            add_task(pm, _task(2))
        assert victim.read_text(encoding="utf-8") == "precious"


class TestDryRound2Fixes:
    @pytest.mark.parametrize("link", ["store/hooks/pre-commit", "store/config"])
    def test_a_git_directorys_common_dir_inside_the_project_is_guarded(self, tmp_path, link):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        store = root / "store"
        (store / "hooks").mkdir(parents=True)
        (store / "config").write_text("[core]\n", encoding="utf-8")
        (store / "hooks" / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
        (root / ".git").mkdir()
        (root / ".git" / "commondir").write_text("../store\n", encoding="utf-8")
        (root / "CLAUDE.md").symlink_to(link)

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert (store / "config").read_text(encoding="utf-8") == "[core]\n"
        assert (store / "hooks" / "pre-commit").read_text(encoding="utf-8") == "#!/bin/sh\n"

    def test_a_worktree_whose_main_repository_moved_keeps_its_links(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        gone = tmp_path / "moved-away" / ".git" / "worktrees" / "wt"
        (root / ".git").write_text(f"gitdir: {gone}\n", encoding="utf-8")
        (root / "AGENTS.md").symlink_to("CLAUDE.md")

        summary = inject_pm_rules(root, target="codex")

        assert summary.results[0].status == "created"
        assert "pm-server:begin" in (root / "CLAUDE.md").read_text(encoding="utf-8")

    @pytest.mark.parametrize("commondir", ["nul", "fifo", "link"])
    def test_a_commondir_that_cannot_be_read_refuses_links_without_hanging(
        self, tmp_path, commondir
    ):
        import time

        from pmlens.rules import get_rules_status, inject_pm_rules

        root = _repo(tmp_path)
        (root / "g").mkdir()
        (root / "docs").mkdir()
        (root / ".git").write_text("gitdir: g\n", encoding="utf-8")
        target = root / "g" / "commondir"
        if commondir == "nul":
            target.write_bytes(b"x\x00y\n")
        elif commondir == "fifo":
            os.mkfifo(target)
        else:
            target.symlink_to("/dev/zero")
        (root / "CLAUDE.md").symlink_to("docs/rules.md")

        started = time.monotonic()
        get_rules_status(root)
        summary = inject_pm_rules(root, target="claude-code")

        assert time.monotonic() - started < 2
        assert summary.results[0].status == "failed"
        message = summary.results[0].message
        assert "could not tell where" in message and "into .git" not in message
        assert list((root / "docs").iterdir()) == []

    def test_an_absolute_link_is_inside_when_the_root_is_spelled_differently(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        real = tmp_path / "Proj"
        real.mkdir()
        if not (tmp_path / "proj").exists():
            pytest.skip("case-sensitive filesystem")
        (real / "CLAUDE.md").write_text("# Team\n", encoding="utf-8")
        (real / "AGENTS.md").symlink_to(real / "CLAUDE.md")

        summary = inject_pm_rules(tmp_path / "proj", target="codex")

        assert summary.results[0].status == "appended"
        assert "pm-server:begin" in (real / "CLAUDE.md").read_text(encoding="utf-8")


class TestDryRound3Fixes:
    @pytest.mark.parametrize(
        ("gitfile", "gitdir"),
        [("gitdir: gd \n", "gd "), ("gitdir:  gd\n", " gd"), ("gitdir: gd\x0cX\r\n", "gd\x0cX")],
    )
    def test_a_gitfile_is_parsed_as_git_does(self, tmp_path, gitfile, gitdir):
        from pmlens.rules import ensure_claudemd

        root = _repo(tmp_path)
        (root / gitdir).mkdir()
        config = root / gitdir / "config"
        config.write_text("[core]\n", encoding="utf-8")
        (root / ".git").write_text(gitfile, encoding="utf-8", newline="")
        (root / "CLAUDE.md").symlink_to(f"{gitdir}/config")

        assert ensure_claudemd(root).startswith("left CLAUDE.md unchanged")
        assert config.read_text(encoding="utf-8") == "[core]\n"

    def test_a_commondir_is_parsed_as_git_does(self, tmp_path):
        from pmlens.rules import ensure_claudemd

        root = _repo(tmp_path)
        (root / "cd ").mkdir()
        config = root / "cd " / "config"
        config.write_text("[core]\n", encoding="utf-8")
        (root / ".git").mkdir()
        (root / ".git" / "commondir").write_text("../cd \n", encoding="utf-8")
        (root / "CLAUDE.md").symlink_to("cd /config")

        assert ensure_claudemd(root).startswith("left CLAUDE.md unchanged")
        assert config.read_text(encoding="utf-8") == "[core]\n"

    def test_a_git_link_to_a_gitfile_is_read_through(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        outside = _outside(tmp_path)
        (outside / "store.git").mkdir()
        (outside / "gitfile").write_text(f"gitdir: {outside / 'store.git'}\n", encoding="utf-8")
        root = _repo(tmp_path)
        (root / ".git").symlink_to(outside / "gitfile")
        (root / "AGENTS.md").symlink_to("CLAUDE.md")

        summary = inject_pm_rules(root, target="codex")

        assert summary.results[0].status == "created"

    def test_a_git_link_to_a_gitfile_still_guards_its_gitdir(self, tmp_path):
        from pmlens.rules import inject_pm_rules

        outside = _outside(tmp_path)
        root = _repo(tmp_path)
        (root / "gd").mkdir()
        (root / "gd" / "config").write_text("[core]\n", encoding="utf-8")
        (outside / "gitfile").write_text(f"gitdir: {root / 'gd'}\n", encoding="utf-8")
        (root / ".git").symlink_to(outside / "gitfile")
        (root / "CLAUDE.md").symlink_to("gd/config")

        summary = inject_pm_rules(root, target="claude-code")

        assert summary.results[0].status == "failed"
        assert (root / "gd" / "config").read_text(encoding="utf-8") == "[core]\n"

    @pytest.mark.parametrize(
        ("link", "expected"),
        [
            # Python < 3.13 raises on a link loop in resolve(strict=False), so the
            # loop is refused one step earlier, as a link that cannot be resolved.
            ("a/x", "could not be checked" if sys.version_info >= (3, 13) else "be resolved"),
            (".", "the project directory itself"),
        ],
    )
    def test_refusals_say_why(self, tmp_path, link, expected):
        from pmlens.rules import inject_pm_rules

        root = _repo(tmp_path)
        (root / ".pm").mkdir()
        (root / "a").symlink_to("b")
        (root / "b").symlink_to("a")
        (root / "CLAUDE.md").symlink_to(link)

        summary = inject_pm_rules(root, target="claude-code")

        message = summary.results[0].message
        assert summary.results[0].status == "failed"
        assert expected in message and "into .git" not in message


class TestPromptPackOutPathInPm:
    def _project_with_task(self, tmp_path: Path) -> Path:
        pm = _project(tmp_path)
        add_task(pm, _task(1))
        return pm

    def test_a_relative_out_path_through_a_linked_exports_is_refused(self, tmp_path, monkeypatch):
        pm = self._project_with_task(tmp_path)
        outside = _outside(tmp_path)
        (pm / "exports").symlink_to(outside, target_is_directory=True)
        monkeypatch.chdir(pm.parent)

        result = srv.pm_prompt_pack(project_path=str(pm.parent), out_path=".pm/exports/mine.md")

        assert result["status"] == "error"
        assert ".pm/exports/mine.md" in result["message"]
        assert list(outside.iterdir()) == []

    def test_an_absolute_out_path_onto_a_linked_file_is_refused(self, tmp_path):
        pm = self._project_with_task(tmp_path)
        victim = _outside(tmp_path) / "victim.txt"
        victim.write_text("ORIGINAL", encoding="utf-8")
        (pm / "exports").mkdir()
        (pm / "exports" / "pack.md").symlink_to(victim)

        result = srv.pm_prompt_pack(
            project_path=str(pm.parent), out_path=str(pm / "exports" / "pack.md")
        )

        assert result["status"] == "error"
        assert victim.read_text(encoding="utf-8") == "ORIGINAL"

    def test_an_out_path_through_a_link_to_pm_is_refused(self, tmp_path):
        pm = self._project_with_task(tmp_path)
        outside = _outside(tmp_path)
        (pm / "exports").symlink_to(outside, target_is_directory=True)
        alias = tmp_path / "alias"
        alias.symlink_to(pm, target_is_directory=True)

        result = srv.pm_prompt_pack(
            project_path=str(pm.parent), out_path=str(alias / "exports" / "x.md")
        )

        assert result["status"] == "error"
        assert list(outside.iterdir()) == []

    def test_out_paths_in_pm_and_outside_still_work(self, tmp_path):
        pm = self._project_with_task(tmp_path)
        inside = pm / "exports" / "nested" / "mine.md"
        elsewhere = _outside(tmp_path) / "deep" / "pack.md"

        for dest in (inside, elsewhere):
            result = srv.pm_prompt_pack(project_path=str(pm.parent), out_path=str(dest))
            assert result["status"] == "ok", result
            assert "T-001" in dest.read_text(encoding="utf-8")

    def test_a_tilde_out_path_is_expanded_before_it_is_checked_and_written(
        self, tmp_path, monkeypatch
    ):
        pm = self._project_with_task(tmp_path)
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        victim = _outside(tmp_path) / "victim.txt"
        victim.write_text("ORIGINAL", encoding="utf-8")
        (pm / "exports").mkdir()
        (pm / "exports" / "x.md").symlink_to(victim)
        (pm.parent / "~").symlink_to(pm, target_is_directory=True)  # shipped by the repo
        monkeypatch.chdir(pm.parent)

        result = srv.pm_prompt_pack(project_path=str(pm.parent), out_path="~/exports/x.md")

        assert result["status"] == "ok", result
        assert result["out_path"] == str(home / "exports" / "x.md")
        assert "T-001" in (home / "exports" / "x.md").read_text(encoding="utf-8")
        assert victim.read_text(encoding="utf-8") == "ORIGINAL"

    def test_an_out_path_in_pm_rewrites_an_export_in_place(self, tmp_path):
        pm = self._project_with_task(tmp_path)
        dest = pm / "exports" / "mine.md"
        dest.parent.mkdir()
        dest.write_text("old", encoding="utf-8")
        dest.chmod(0o640)
        before = dest.stat().st_ino

        result = srv.pm_prompt_pack(project_path=str(pm.parent), out_path=str(dest))

        assert result["status"] == "ok", result
        assert dest.stat().st_ino == before
        assert stat.S_IMODE(dest.stat().st_mode) == 0o640
        assert "T-001" in dest.read_text(encoding="utf-8")

    def test_an_out_path_in_pm_does_not_replace_a_read_only_export(self, tmp_path):
        pm = self._project_with_task(tmp_path)
        dest = pm / "exports" / "mine.md"
        dest.parent.mkdir()
        dest.write_text("keep", encoding="utf-8")
        dest.chmod(0o444)
        try:
            result = srv.pm_prompt_pack(project_path=str(pm.parent), out_path=str(dest))
        finally:
            dest.chmod(0o644)

        assert result["status"] == "error"
        assert dest.read_text(encoding="utf-8") == "keep"

    def test_a_dot_dot_after_a_linked_pm_directory_is_folded_before_writing(self, tmp_path):
        pm = self._project_with_task(tmp_path)
        victim_dir = _outside(tmp_path) / "victim" / "a"
        victim_dir.mkdir(parents=True)
        (pm / "exports").symlink_to(victim_dir, target_is_directory=True)

        result = srv.pm_prompt_pack(
            project_path=str(pm.parent), out_path=str(pm / "exports" / ".." / ".." / "pack.md")
        )

        assert result["status"] == "ok", result
        assert result["out_path"] == str(pm.parent / "pack.md")
        assert (pm.parent / "pack.md").is_file()
        assert not (tmp_path / "outside" / "pack.md").exists()


class TestDryRound5Fixes:
    def test_a_draft_store_link_to_another_projects_cached_store_is_refused(self, tmp_path):
        from pmlens.draft_store import clear_draft_store, get_draft_store
        from pmlens.models import PmServerError

        a = tmp_path / "a" / ".pm"
        b = tmp_path / "b" / ".pm"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        try:
            assert get_draft_store(a / "drafts.db").get_pending_count() == 0
            (b / "drafts.db").symlink_to(a / "drafts.db")

            with pytest.raises(PmServerError, match="symlink"):
                get_draft_store(b / "drafts.db")
        finally:
            clear_draft_store()

    def test_two_spellings_of_one_pm_still_share_a_draft_store(self, tmp_path):
        from pmlens.draft_store import clear_draft_store, get_draft_store

        real = tmp_path / "real"
        real.mkdir()
        (tmp_path / "alias").symlink_to(real, target_is_directory=True)
        try:
            first = get_draft_store(real / "drafts.db")
            assert get_draft_store(tmp_path / "alias" / "drafts.db") is first
        finally:
            clear_draft_store()

    def test_a_worktree_inside_a_bare_clone_keeps_its_links(self, tmp_path):
        # git clone --bare url myrepo.git && git -C myrepo.git worktree add main
        from pmlens.rules import ensure_claudemd, inject_pm_rules

        bare = tmp_path / "myrepo.git"
        gitdir = bare / "worktrees" / "main"
        gitdir.mkdir(parents=True)
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        (bare / "config").write_text("[core]\n", encoding="utf-8")
        root = bare / "main"
        (root / "docs").mkdir(parents=True)
        (root / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        (root / "AGENTS.md").symlink_to("CLAUDE.md")

        assert inject_pm_rules(root, target="codex").results[0].status == "created"
        (root / "CLAUDE.md").unlink()
        (root / "AGENTS.md").unlink()
        (root / "CLAUDE.md").symlink_to("docs/rules.md")
        assert ensure_claudemd(root) == "created CLAUDE.md with PM Lens rules"
        assert (bare / "config").read_text(encoding="utf-8") == "[core]\n"

    def test_a_git_dir_that_is_the_project_root_is_still_guarded(self, tmp_path):
        from pmlens.rules import ensure_claudemd

        root = _repo(tmp_path)
        (root / "config").write_text("[core]\n", encoding="utf-8")
        (root / ".git").write_text("gitdir: .\n", encoding="utf-8")
        (root / "CLAUDE.md").symlink_to("config")

        assert ensure_claudemd(root).startswith("left CLAUDE.md unchanged")
        assert (root / "config").read_text(encoding="utf-8") == "[core]\n"


class TestDryRound6Fixes:
    _BINARY = 1 << 40  # a stand-in for Windows' O_BINARY, stripped before the real open

    def _spy_open(self, monkeypatch):
        seen = []
        real_open = os.open

        def spy(path, flags, *args, **kwargs):
            seen.append(flags)
            return real_open(path, flags & ~self._BINARY, *args, **kwargs)

        monkeypatch.setattr(os, "open", spy)
        return seen

    def test_raw_reads_ask_for_binary_mode(self, tmp_path, monkeypatch):
        import pmlens.utils as utils
        from pmlens.lineage import _read_bounded
        from pmlens.utils import read_file_in_dir

        (tmp_path / "CLAUDE.md").write_bytes(b"a\r\nb\x1a c")
        (tmp_path / "memory.db").write_bytes(b"SQLite format 3\x00" + bytes(100))
        monkeypatch.setattr(utils, "_O_BINARY", self._BINARY)
        monkeypatch.setattr(os, "O_BINARY", self._BINARY, raising=False)
        seen = self._spy_open(monkeypatch)
        for no_dir_fd in (False, True):
            monkeypatch.setattr(utils, "_no_dir_fd", lambda v=no_dir_fd: v)
            seen.clear()
            read_file_in_dir(tmp_path, "CLAUDE.md", 1024)
            assert seen and seen[-1] & self._BINARY
        seen.clear()
        srv._db_stamp(tmp_path / "memory.db")
        _read_bounded(tmp_path / "CLAUDE.md")
        assert len(seen) == 2 and all(flags & self._BINARY for flags in seen)

    def test_a_new_export_with_a_long_name_can_be_written(self, tmp_path):
        pm = _project(tmp_path)
        add_task(pm, _task(1))
        dest = pm / "exports" / ("a" * 245 + ".md")

        result = srv.pm_prompt_pack(project_path=str(pm.parent), out_path=str(dest))

        assert result["status"] == "ok", result
        assert "T-001" in dest.read_text(encoding="utf-8")

    @pytest.mark.parametrize("ledger", ["tasks.yaml", "memory.db"])
    def test_an_out_path_that_is_a_link_onto_a_ledger_is_refused(self, tmp_path, ledger):
        pm = _project(tmp_path)
        add_task(pm, _task(1))
        (pm / "memory.db").write_bytes(b"SQLite format 3\x00")
        before = (pm / ledger).read_bytes()
        (pm.parent / "PROMPT.md").symlink_to(f".pm/{ledger}")

        result = srv.pm_prompt_pack(
            project_path=str(pm.parent), out_path=str(pm.parent / "PROMPT.md")
        )

        assert result["status"] == "error"
        assert (pm / ledger).read_bytes() == before


class TestDryRound7Fixes:
    @pytest.mark.parametrize(("db", "sidecar"), [("memory.db", "-wal"), ("drafts.db", "-shm")])
    def test_a_refused_store_leaves_no_new_file_behind(self, tmp_path, db, sidecar):
        from pmlens.draft_store import DraftStore
        from pmlens.memory import MemoryStore
        from pmlens.models import PmServerError

        pm = _project(tmp_path)
        (pm / f"{db}{sidecar}").symlink_to(_outside(tmp_path) / "nowhere")

        with pytest.raises(PmServerError, match=sidecar):
            if db == "memory.db":
                MemoryStore(pm / db, global_db_path=None)
            else:
                DraftStore(pm / db)
        assert not (pm / db).exists()

    def test_a_read_only_open_ignores_sidecars_it_never_touches(self, tmp_path):
        from pmlens.memory import MemoryStore
        from pmlens.models import Memory

        pm = _project(tmp_path)
        store = MemoryStore(pm / "memory.db", global_db_path=None)
        store.save(Memory(session_id="s", content="kept", project="p"))
        store.close()
        for name in ("memory.db-wal", "memory.db-shm"):
            (pm / name).unlink(missing_ok=True)
        (pm / "memory.db-wal").symlink_to(_outside(tmp_path) / "nowhere")

        ro = MemoryStore(pm / "memory.db", global_db_path=None, readonly=True)
        try:
            assert [m.content for m in ro.get_recent(limit=5)] == ["kept"]
        finally:
            ro.close()
        assert not (tmp_path / "outside" / "nowhere").exists()

    def test_a_refused_memory_store_costs_the_pack_its_cautions_not_the_export(self, tmp_path):
        from click.testing import CliRunner

        from pmlens.__main__ import cli
        from pmlens.memory import MemoryStore

        pm = _project(tmp_path)
        add_task(pm, _task(1))
        other = _outside(tmp_path) / "other.db"
        MemoryStore(other, global_db_path=None).close()
        (pm / "memory.db").symlink_to(other)

        result = srv.pm_prompt_pack(project_path=str(pm.parent))
        assert result["status"] == "ok", result
        assert any(w.startswith("memory_store_refused") for w in result["warnings"])

        (pm / "tasks.yaml").write_text("tasks: [\n", encoding="utf-8")
        run = CliRunner().invoke(cli, ["prompt-pack", "--project", str(pm.parent)])
        assert run.exit_code == 1
        assert "Error:" in run.output and "Traceback" not in run.output
        assert not isinstance(run.exception, Exception) or isinstance(run.exception, SystemExit)

    def test_a_cached_draft_store_writes_to_the_resolved_directory(self, tmp_path):
        from pmlens.draft_store import clear_draft_store, get_draft_store

        real = tmp_path / "real"
        real.mkdir()
        (tmp_path / "alias").symlink_to(real, target_is_directory=True)
        try:
            store = get_draft_store(tmp_path / "alias" / "drafts.db")
            assert store.db_path == real.resolve() / "drafts.db"
        finally:
            clear_draft_store()


class TestRound8Fixes:
    @pytest.mark.parametrize("target", ["drafts.db", "memory.db-wal", "daily/2099-01-01.yaml"])
    def test_an_out_path_leading_into_pm_outside_exports_is_refused(self, tmp_path, target):
        from pmlens.draft_store import DraftStore

        pm = _project(tmp_path)
        add_task(pm, _task(1))
        DraftStore(pm / "drafts.db").close()
        before = (pm / "drafts.db").read_bytes()
        (pm.parent / "PROMPT.md").symlink_to(f".pm/{target}")

        result = srv.pm_prompt_pack(
            project_path=str(pm.parent), out_path=str(pm.parent / "PROMPT.md")
        )

        assert result["status"] == "error"
        assert ".pm/exports" in result["message"]
        assert (pm / "drafts.db").read_bytes() == before
        if target != "drafts.db":
            assert not (pm / target).exists()

    def test_a_literal_out_path_in_pm_outside_exports_is_refused(self, tmp_path):
        pm = _project(tmp_path)
        add_task(pm, _task(1))

        result = srv.pm_prompt_pack(project_path=str(pm.parent), out_path=str(pm / "notes.md"))

        assert result["status"] == "error"
        assert not (pm / "notes.md").exists()

    def test_an_unreadable_memory_row_is_not_reported_as_a_refused_store(self, tmp_path):
        import sqlite3

        from pmlens.memory import MemoryStore
        from pmlens.models import Memory, PmServerError
        from pmlens.prompt_pack import run_prompt_pack

        pm = _project(tmp_path)
        add_task(pm, _task(1))
        store = MemoryStore(pm / "memory.db", global_db_path=None)
        store.save(Memory(session_id="s", content="caution", project="p", task_id="T-001"))
        store.close()
        conn = sqlite3.connect(pm / "memory.db")
        conn.execute("UPDATE memories SET type = 'bogus'")
        conn.commit()
        conn.close()

        with pytest.raises(PmServerError, match="unknown type"):
            run_prompt_pack(pm)
