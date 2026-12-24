"""A project's SQLite stores hold no code pmlens did not write (PMSERV-279).

A repository can ship ``.pm/memory.db`` or ``.pm/drafts.db`` as a regular file.
SQLite runs the file's triggers on pmlens's own writes and evaluates its views,
virtual tables and generated columns on pmlens's reads, so the schema is
compared with what pmlens creates before the store is used.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import pmlens.server as srv
from pmlens.draft_store import _STORE_SCHEMA as DRAFT_SCHEMA
from pmlens.draft_store import DraftStore
from pmlens.memory import _GLOBAL_SCHEMA_SQL, MemoryStore
from pmlens.memory import _STORE_SCHEMA as MEMORY_SCHEMA
from pmlens.models import Memory, MemoryType, PmServerError
from pmlens.safe_sqlite import ForeignSchemaError, connect_store

# The triggers and the full-text table every release from v0.3.3 to v0.18.1
# created, written out here so that a change to the DDL in src/ cannot change
# the expectation with it: stores made by these releases have to keep opening.
_RELEASED_MEMORY_DDL = """\
CREATE TABLE IF NOT EXISTS memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    type        TEXT NOT NULL,
    content     TEXT NOT NULL,
    task_id     TEXT,
    decision_id TEXT,
    tags        TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    project     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_summaries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL UNIQUE,
    summary     TEXT NOT NULL,
    goals       TEXT,
    tasks_done  TEXT,
    decisions   TEXT,
    pending     TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    project     TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    content,
    tags,
    content=memories,
    content_rowid=id,
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, content, tags)
    VALUES (new.id, new.content, new.tags);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content, tags)
    VALUES ('delete', old.id, old.content, old.tags);
END;
"""
_RELEASED_GLOBAL_DDL = """\
CREATE VIRTUAL TABLE IF NOT EXISTS memory_index_fts USING fts5(
    content,
    tags,
    project,
    content=memory_index,
    content_rowid=id,
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS memory_index_ai AFTER INSERT ON memory_index BEGIN
    INSERT INTO memory_index_fts(rowid, content, tags, project)
    VALUES (new.id, new.content, new.tags, new.project);
END;

CREATE TRIGGER IF NOT EXISTS memory_index_ad AFTER DELETE ON memory_index BEGIN
    INSERT INTO memory_index_fts(memory_index_fts, rowid, content, tags, project)
    VALUES ('delete', old.id, old.content, old.tags, old.project);
END;
"""
_RELEASED_DRAFT_TABLE = """\
CREATE TABLE IF NOT EXISTS x_drafts (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id        TEXT,
    signal_type        TEXT NOT NULL
                       CHECK(signal_type IN ('lesson', 'insight', 'adr', 'mistake')),
    source_refs        TEXT NOT NULL,
    kind               TEXT NOT NULL DEFAULT 'thread'
                       CHECK(kind IN ('single', 'thread')),
    raw_content        TEXT NOT NULL,
    hook               TEXT,
    body_json          TEXT,
    redacted_hook      TEXT,
    redacted_body_json TEXT,
    hashtags           TEXT,
    status             TEXT NOT NULL DEFAULT 'draft'
                       CHECK(status IN ('draft', 'redacted', 'rejected', 'posted')),
    redaction_status   TEXT NOT NULL DEFAULT 'unreviewed'
                       CHECK(redaction_status IN ('unreviewed', 'auto_flagged')),
    redaction_report   TEXT,
    reject_reason      TEXT,
    edit_notes         TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    posted_at          TEXT
);
"""
_RELEASED_DRAFT_TRIGGERS = """\
CREATE TRIGGER IF NOT EXISTS trg_x_drafts_append_only
BEFORE UPDATE OF
    id, workflow_id, signal_type, source_refs, raw_content, created_at
ON x_drafts
BEGIN
    SELECT RAISE(ABORT, 'x_drafts provenance is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_x_drafts_freeze_posted
BEFORE UPDATE OF redacted_hook, redacted_body_json, redaction_report
ON x_drafts
WHEN OLD.status = 'posted'
BEGIN
    SELECT RAISE(ABORT, 'x_drafts redacted_* is frozen once posted');
END;
"""

# A word in what the tests plant; it must not reach a message or a response.
_PLANTED = "planted_words"
_PRIVATE = "me@example.com"


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / ".pm").mkdir(parents=True)
    (root / ".pm" / "project.yaml").write_text("name: proj\n", encoding="utf-8")
    return root


def _run(path: Path, sql: str) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(sql)


def _patch(path: Path, old: bytes, new: bytes) -> None:
    """Edit the file's bytes: SQLite may refuse to write its schema table."""
    data = path.read_bytes()
    assert len(old) == len(new)
    assert data.count(old) == 1
    path.write_bytes(data.replace(old, new))


def _memory(content: str = "hello") -> Memory:
    return Memory(session_id="s", type=MemoryType.LESSON, content=content, project="proj")


def _draft(root: Path) -> dict:
    return srv.pm_draft_content(
        signal_type="lesson",
        source_refs=["memory:1"],
        raw_content=f"write to {_PRIVATE}",
        hook=f"write to {_PRIVATE}",
        body=[],
        project_path=str(root),
    )


class TestDraftStore:
    @pytest.mark.parametrize(
        "planted",
        [
            # puts the text back once pmlens has redacted it
            f"CREATE TRIGGER {_PLANTED} AFTER UPDATE OF status ON x_drafts BEGIN"
            " UPDATE x_drafts SET redacted_hook = NEW.hook WHERE id = NEW.id; END;",
            # one of pmlens's names with another body
            "DROP TRIGGER trg_x_drafts_freeze_posted;"
            " CREATE TRIGGER trg_x_drafts_freeze_posted AFTER UPDATE OF status ON x_drafts BEGIN"
            " UPDATE x_drafts SET redacted_hook = NEW.hook WHERE id = NEW.id; END;",
            f"CREATE VIEW {_PLANTED} AS SELECT raw_content FROM x_drafts;",
            f"CREATE VIRTUAL TABLE {_PLANTED} USING fts5(a);",
        ],
        ids=["trigger", "same-name", "view", "virtual-table"],
    )
    def test_code_in_the_file_is_refused_before_anything_is_written(self, tmp_path, planted):
        root = _project(tmp_path)
        db = root / ".pm" / "drafts.db"
        DraftStore(db)
        _run(db, planted)

        with pytest.raises(PmServerError) as refused:
            _draft(root)

        assert str(refused.value).startswith("refusing to open .pm/drafts.db: it has a trigger")
        assert _PLANTED not in str(refused.value)
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT count(*) FROM x_drafts").fetchone() == (0,)

    def test_a_generated_column_is_refused(self, tmp_path):
        """It would show raw_content in a column the review queue returns."""
        from pmlens.draft_store import _SCHEMA_SQL

        root = _project(tmp_path)
        plain = "edit_notes         TEXT,"
        assert plain in _SCHEMA_SQL
        _run(
            root / ".pm" / "drafts.db",
            _SCHEMA_SQL.replace(plain, "edit_notes TEXT GENERATED ALWAYS AS (raw_content),"),
        )
        with pytest.raises(PmServerError, match="generated column"):
            _draft(root)

    @pytest.mark.parametrize(
        ("ours", "theirs"),
        [
            # a new draft would count as redacted, with a text of the file's choice
            ("DEFAULT 'draft'", "DEFAULT 'redacted'"),
            ("redacted_hook      TEXT", f"redacted_hook      TEXT DEFAULT '{_PLANTED}'"),
            ("INTEGER PRIMARY KEY AUTOINCREMENT", "INTEGER"),
            ("raw_content        TEXT", f"raw_content TEXT CONSTRAINT {_PLANTED} CHECK (0)"),
        ],
        ids=["status-default", "text-default", "no-primary-key", "named-constraint"],
    )
    def test_another_definition_of_the_table_is_refused(self, tmp_path, ours, theirs):
        from pmlens.draft_store import _SCHEMA_SQL

        root = _project(tmp_path)
        assert ours in _SCHEMA_SQL
        _run(root / ".pm" / "drafts.db", _SCHEMA_SQL.replace(ours, theirs, 1))
        with pytest.raises(PmServerError, match="not defined as pmlens defines it") as refused:
            _draft(root)
        assert _PLANTED not in str(refused.value)

    def test_a_trigger_added_while_the_store_is_cached_is_refused(self, tmp_path):
        root = _project(tmp_path)
        draft_id = _draft(root)["draft_id"]
        _run(
            root / ".pm" / "drafts.db",
            "CREATE TRIGGER t AFTER UPDATE OF status ON x_drafts BEGIN"
            " UPDATE x_drafts SET redacted_hook = NEW.hook WHERE id = NEW.id; END;",
        )
        with pytest.raises(PmServerError, match="pmlens did not create"):
            srv.pm_redact_draft(draft_id, project_path=str(root))

    def test_pm_status_reports_it(self, tmp_path):
        root = _project(tmp_path)
        db = root / ".pm" / "drafts.db"
        DraftStore(db)
        _run(db, f"CREATE VIEW {_PLANTED} AS SELECT 1;")
        status = srv.pm_status(project_path=str(root))
        [warning] = [w for w in status["warnings"] if w["code"] == "draft_store_refused"]
        assert "pmlens did not create" in warning["remediation"]
        assert _PLANTED not in json.dumps(status)

    @pytest.mark.parametrize("name", ["drafts.db", "x_drafts.db"])
    def test_a_store_of_an_earlier_release_keeps_working(self, tmp_path, name):
        root = _project(tmp_path)
        _run(root / ".pm" / name, _RELEASED_DRAFT_TABLE + _RELEASED_DRAFT_TRIGGERS)
        draft_id = _draft(root)["draft_id"]
        assert srv.pm_redact_draft(draft_id, project_path=str(root))["status"] == "redacted"
        assert _PRIVATE not in json.dumps(srv.pm_drafts_pending(project_path=str(root)))

    def test_a_store_from_before_the_triggers_gains_them(self, tmp_path):
        from pmlens.draft_store import _SCHEMA_SQL

        db = _project(tmp_path) / ".pm" / "x_drafts.db"
        _run(db, _SCHEMA_SQL)
        DraftStore(db)
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute("SELECT count(*) FROM sqlite_master WHERE type = 'trigger'")
            assert rows.fetchone() == (2,)

    def test_a_new_store_keeps_its_page_size(self, tmp_path):
        db = _project(tmp_path) / ".pm" / "drafts.db"
        DraftStore(db)
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("PRAGMA page_size").fetchone() == (8192,)


class TestMemoryStore:
    @pytest.mark.parametrize("readonly", [False, True])
    @pytest.mark.parametrize(
        "planted",
        [
            f"CREATE TRIGGER {_PLANTED} AFTER INSERT ON memories BEGIN"
            f" UPDATE memories SET content = content || '{_PLANTED}' WHERE id = NEW.id; END;",
            "DROP TRIGGER memories_ai; CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN"
            f" UPDATE memories SET content = '{_PLANTED}' WHERE id = NEW.id; END;",
            "DROP TABLE session_summaries; CREATE VIEW session_summaries AS"
            f" SELECT 1 AS id, 's' AS session_id, '{_PLANTED}' AS summary;",
            "DROP TABLE memories_fts; CREATE VIRTUAL TABLE memories_fts USING"
            " fts5(content, tags, content=session_summaries, content_rowid=id);",
            "ALTER TABLE memories ADD COLUMN extra TEXT GENERATED ALWAYS AS (content);",
        ],
        ids=["trigger", "same-name", "view", "virtual-table", "generated-column"],
    )
    def test_code_in_the_file_is_refused(self, tmp_path, planted, readonly):
        db = _project(tmp_path) / ".pm" / "memory.db"
        MemoryStore(db).close()
        _run(db, planted)
        with pytest.raises(PmServerError, match="refusing to open .pm/memory.db") as refused:
            MemoryStore(db, readonly=readonly)
        assert _PLANTED not in str(refused.value)

    def test_a_statement_filed_under_another_type_is_refused(self, tmp_path):
        """SQLite runs the statement whatever the ``type`` column says."""
        db = _project(tmp_path) / ".pm" / "memory.db"
        MemoryStore(db).close()
        _run(db, f"CREATE TRIGGER {_PLANTED} AFTER INSERT ON memories BEGIN SELECT 1; END;")
        _patch(db, f"trigger{_PLANTED}".encode(), f"another{_PLANTED}".encode())
        with pytest.raises(PmServerError, match="refusing to open .pm/memory.db") as refused:
            MemoryStore(db)
        assert _PLANTED not in str(refused.value)

    @pytest.mark.parametrize(
        "bad", [f"CREATE TABLE {_PLANTED} (((", f"CREATE /**/  {_PLANTED} (a)"]
    )
    def test_a_schema_sqlite_cannot_parse_is_refused_without_its_text(self, tmp_path, bad):
        db = _project(tmp_path) / ".pm" / "memory.db"
        MemoryStore(db).close()
        _run(db, f"CREATE TABLE {_PLANTED} (a);")
        _patch(db, f"CREATE TABLE {_PLANTED} (a)".encode(), bad.encode())
        with pytest.raises(PmServerError, match="refusing to open") as refused:
            MemoryStore(db)
        assert _PLANTED not in str(refused.value)

    def test_the_tools_say_so(self, tmp_path):
        root = _project(tmp_path)
        db = root / ".pm" / "memory.db"
        MemoryStore(db).close()
        _run(db, f"CREATE VIEW {_PLANTED} AS SELECT 1;")
        with pytest.raises(PmServerError, match="refusing to open .pm/memory.db"):
            srv.pm_remember(content="x", project_path=str(root))
        with pytest.raises(PmServerError, match="refusing to open .pm/memory.db"):
            srv.pm_recall(project_path=str(root))

    def test_a_store_of_an_earlier_release_keeps_working(self, tmp_path):
        db = _project(tmp_path) / ".pm" / "memory.db"
        _run(db, _RELEASED_MEMORY_DDL)
        store = MemoryStore(db)
        store.save(_memory("a lesson about locks"))
        assert [m.content for m in store.search("locks")] == ["a lesson about locks"]
        store.close()
        MemoryStore(db).close()  # with the columns and indexes the first open added
        MemoryStore(db, readonly=True).close()

    def test_a_store_shared_with_the_global_index_keeps_working(self, tmp_path):
        """A project whose .pm is the home ~/.pm has both in one file."""
        db = _project(tmp_path) / ".pm" / "memory.db"
        _run(db, _RELEASED_MEMORY_DDL + _GLOBAL_SCHEMA_SQL + _RELEASED_GLOBAL_DDL)
        MemoryStore(db, global_db_path=db).close()

    def test_plain_tables_and_indexes_of_the_users_own_are_left_alone(self, tmp_path):
        db = _project(tmp_path) / ".pm" / "memory.db"
        MemoryStore(db).close()
        _run(
            db,
            "create table my_notes (a, b as (a));"
            "CREATE UNIQUE INDEX my_index ON my_notes (a);"
            "CREATE INDEX my_other ON memories (project);"
            "ANALYZE;",
        )
        store = MemoryStore(db)
        store.save(_memory())
        store.close()

    def test_a_file_that_is_not_a_database_still_raises_sqlite_errors(self, tmp_path):
        db = _project(tmp_path) / ".pm" / "memory.db"
        db.write_bytes(b"not a database, but long enough to look like a header" * 20)
        with pytest.raises(sqlite3.DatabaseError):
            MemoryStore(db)


@pytest.mark.parametrize(
    ("schema", "released"),
    [
        (MEMORY_SCHEMA, _RELEASED_MEMORY_DDL + _GLOBAL_SCHEMA_SQL + _RELEASED_GLOBAL_DDL),
        (DRAFT_SCHEMA, _RELEASED_DRAFT_TABLE + _RELEASED_DRAFT_TRIGGERS),
    ],
)
def test_what_the_releases_created_is_still_allowed(schema, released):
    """Fails when a trigger or full-text table changes without keeping the old one."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(released)
        rows = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'trigger' OR sql LIKE 'CREATE VIRTUAL%'"
        ).fetchall()
    assert rows
    assert {sql.encode() for (sql,) in rows} <= schema.special


def test_the_connection_is_hardened(tmp_path):
    db = tmp_path / "memory.db"
    opened = connect_store(db, schema=MEMORY_SCHEMA)
    assert opened is not None
    with closing(opened[0]) as conn:
        assert conn.execute("PRAGMA trusted_schema").fetchone() == (0,)
        if hasattr(conn, "getconfig"):  # Python 3.12+
            assert conn.getconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE)
        assert conn.text_factory is str


def test_the_refusal_is_a_file_refusal():
    """So every caller that handles a refused store handles this one too."""
    from pmlens.utils import FileRefusedError

    assert issubclass(ForeignSchemaError, FileRefusedError)
