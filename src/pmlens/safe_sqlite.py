"""Open a project's SQLite store without trusting what is at its path.

A cloned repository can ship ``.pm/memory.db`` or ``.pm/drafts.db`` as a
symlink, and SQLite follows it: a dangling link made pmlens create the target
anywhere the user can write and put memories, or a draft's unredacted
``raw_content``, in it. Python's ``sqlite3`` cannot pass
``SQLITE_OPEN_NOFOLLOW`` (which would also refuse /var -> /private/var
ancestors), so the store is checked by descriptor first and the connection
then confirms which file it opened.

The ``.pm`` directory and its ancestors are trusted: a symlinked ``.pm`` keeps
working, as the rest of pmlens does.

A regular file can carry code too (PMSERV-279): SQLite runs a trigger of the
file on every write pmlens makes, and a view, a virtual table or a generated
column can stand in for a column pmlens reads. Before anything else uses the
connection, the schema is compared with what pmlens itself creates
(:class:`StoreSchema`).
"""

from __future__ import annotations

import os
import re
import sqlite3
import stat
from contextlib import closing
from functools import cached_property
from pathlib import Path
from urllib.parse import quote

from .utils import FileRefusedError, _no_dir_fd, open_trusted_dir

_SIDECARS = ("-wal", "-shm", "-journal")
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
# SQLITE_DEFAULT_FILE_PERMISSIONS: the mode sqlite3.connect created stores
# with before they were pre-created here; -wal / -shm take the store's mode.
_DB_MODE = 0o644


# A plain table or index, as SQLite writes the statement into its schema table.
# Anything else in there runs code or computes what a read returns.
_PLAIN_STATEMENT_RE = re.compile(rb"CREATE\s+(?:TABLE|INDEX|UNIQUE\s+INDEX)\s", re.IGNORECASE)
# PRAGMA table_xinfo's ``hidden`` for a virtual and a stored generated column.
_GENERATED = frozenset({2, 3})


class ForeignSchemaError(FileRefusedError):
    """The store's schema holds something pmlens did not create; fixed text."""


class StoreSchema:
    """What pmlens creates in one kind of store, taken from its own DDL.

    The statements are read back from an in-memory database, so they have the
    form SQLite stores. Every release so far created the same triggers and
    full-text tables (v0.3.3 on). When one of them changes, the DDL of the old
    one has to be passed as well, or stores made before are refused.

    Args:
        scripts: The DDL scripts, in the order they run.
        exact_tables: Tables whose own statement has to match too, for a table
            that no release ever altered. A default, a missing primary key or
            a constraint of another table definition can change what a write
            stores without any trigger.
    """

    def __init__(self, *scripts: str, exact_tables: tuple[str, ...] = ()) -> None:
        self._scripts = scripts
        self._exact_tables = exact_tables

    @cached_property
    def _rows(self) -> list[tuple[str, str]]:
        with closing(sqlite3.connect(":memory:")) as conn:
            for script in self._scripts:
                conn.executescript(script)
            return conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            ).fetchall()

    @cached_property
    def special(self) -> frozenset[bytes]:
        """The triggers and virtual tables, as the exact statements."""
        statements = (sql.encode("utf-8") for _, sql in self._rows)
        return frozenset(s for s in statements if not _PLAIN_STATEMENT_RE.match(s))

    @cached_property
    def tables(self) -> tuple[str, ...]:
        """The names of the plain tables."""
        return tuple(name for name, sql in self._rows if sql.startswith("CREATE TABLE "))

    @cached_property
    def exact(self) -> dict[str, bytes]:
        """The statement of each table that has to match exactly."""
        return {name: sql.encode("utf-8") for name, sql in self._rows if name in self._exact_tables}


def _refuse_foreign_schema(conn: sqlite3.Connection, schema: StoreSchema) -> None:
    """Refuse a database whose schema does more than hold tables and indexes.

    Decided by the statement alone, which is what SQLite runs: the ``type`` and
    ``name`` columns of a crafted file can say anything, and a trigger with one
    of pmlens's names would keep ``CREATE TRIGGER IF NOT EXISTS`` from
    replacing it. Plain tables and indexes a user added are left alone.

    Raises:
        ForeignSchemaError: There is a trigger, view or virtual table that is not
            exactly one pmlens creates, one of its tables has a generated
            column, or a table of ``schema.exact`` is defined differently. The
            message names nothing from the file.
    """
    text_factory = conn.text_factory
    conn.text_factory = bytes  # a statement that is not UTF-8 is refused, not quoted
    try:
        for (sql,) in conn.execute("SELECT sql FROM main.sqlite_master WHERE sql IS NOT NULL"):
            if not isinstance(sql, bytes) or not (
                sql in schema.special or _PLAIN_STATEMENT_RE.match(sql)
            ):
                raise ForeignSchemaError(
                    "it has a trigger, a view or a virtual table that pmlens did not create"
                )
        for table in schema.tables:
            columns = conn.execute(f'PRAGMA main.table_xinfo("{table}")')
            if any(column[6] in _GENERATED for column in columns):
                raise ForeignSchemaError("it has a generated column that pmlens did not create")
        for table, statement in schema.exact.items():
            if conn.execute(f'PRAGMA main.table_xinfo("{table}")').fetchone() is None:
                continue  # not created yet
            rows = conn.execute(
                "SELECT sql FROM main.sqlite_master"
                " WHERE type = 'table' AND name = ? COLLATE NOCASE",
                (table,),
            ).fetchall()
            if rows != [(statement,)]:
                raise ForeignSchemaError("one of its tables is not defined as pmlens defines it")
    except sqlite3.DatabaseError as exc:
        # SQLite quotes the name and the text of a statement it cannot parse.
        if str(exc).startswith("malformed database schema"):
            raise ForeignSchemaError("its schema cannot be read") from None
        raise
    finally:
        conn.text_factory = text_factory


def _harden(conn: sqlite3.Connection) -> None:
    """Take away what a crafted schema or shadow table could use.

    ``trusted_schema=OFF`` keeps functions with side effects out of the schema.
    Defensive mode refuses direct writes to shadow tables and to the schema
    table; Python can set it from 3.12 on.
    """
    conn.execute("PRAGMA trusted_schema=OFF")
    if hasattr(conn, "setconfig"):
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)


def _lstat_at(name: str, dir_fd: int | None, directory: Path) -> os.stat_result | None:
    try:
        if dir_fd is None:
            return os.lstat(directory / name)
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _refuse_unless_regular(info: os.stat_result, what: str) -> None:
    if stat.S_ISLNK(info.st_mode):
        raise FileRefusedError(f"{what} is a symlink")
    if not stat.S_ISREG(info.st_mode):
        raise FileRefusedError(f"{what} is not a regular file")


def _file_uri(target: Path) -> str:
    """A ``file:`` URI with an empty authority for an absolute path.

    ``Path.as_uri`` puts a UNC host (a mapped network drive resolves to
    ``\\\\server\\share``) in the authority, which SQLite rejects.
    """
    path = target.as_posix()
    if not path.startswith("/"):
        path = "/" + path  # C:/x -> /C:/x
    return "file://" + quote(path, safe="/:")


def refusal_message(path: Path, exc: FileRefusedError) -> str:
    """A content-free message for a store ``connect_store`` refused."""
    reason = str(exc)
    if isinstance(exc, ForeignSchemaError):
        return (
            f"refusing to open .pm/{path.name}: {reason}. If the file came with a repository "
            "you cloned, do not use it: move it out of .pm and pmlens creates a new one. If "
            "you added to the database yourself, remove what you added"
        )
    if "symlink" in reason or "not a regular file" in reason:
        return (
            f"refusing to open .pm/{path.name}: {reason}; pmlens does not open symlinks "
            "inside .pm (to move or share the data, make .pm itself the symlink)"
        )
    return f"could not open .pm/{path.name}: {reason}"


def connect_store(
    path: Path, *, schema: StoreSchema, readonly: bool = False, create: bool = True
) -> tuple[sqlite3.Connection, bool] | None:
    """Open ``path`` with sqlite3, refusing a symlink and a schema that runs code.

    Args:
        path: The database file (its directory is trusted).
        schema: What pmlens creates in this kind of store.
        readonly: Open with ``mode=ro&immutable=1`` (Lens): never creates
            anything, sidecars included.
        create: Create the file when it is missing (ignored when read-only).

    Returns:
        The connection and whether this call created the file, or None when
        the file is missing and nothing may be created.

    Raises:
        FileRefusedError: The file, or (for a read-write open) a ``-wal`` /
            ``-shm`` / ``-journal`` next to it, is a symlink or not a regular
            file, or SQLite opened a different file than the one checked.
        ForeignSchemaError: The database holds a trigger, view, virtual table or
            generated column pmlens did not create; nothing was written.
        sqlite3.Error: SQLite could not open it.
    """
    directory = path.parent.resolve()
    name = path.name
    target = directory / name
    created = False
    dir_fd = None if _no_dir_fd() else open_trusted_dir(directory)
    try:
        info = _lstat_at(name, dir_fd, directory)
        if info is None and (readonly or not create):
            return None
        if not readonly:
            # Checked before the store is created, so a refusal leaves nothing
            # behind. A read-only (immutable) open never touches the sidecars.
            for suffix in _SIDECARS:
                sidecar = _lstat_at(name + suffix, dir_fd, directory)
                if sidecar is not None:
                    _refuse_unless_regular(sidecar, f"its {suffix} file")
        if info is None:
            flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC
            try:
                if dir_fd is None:  # pragma: no cover - Windows
                    fd = os.open(target, flags, _DB_MODE)
                else:
                    fd = os.open(name, flags, _DB_MODE, dir_fd=dir_fd)
                os.close(fd)
                created = True
            except FileExistsError:
                info = _lstat_at(name, dir_fd, directory)
                if info is None:
                    raise FileRefusedError(
                        "the database file changed while it was being opened"
                    ) from None
        if info is not None:
            _refuse_unless_regular(info, "the database file")
    finally:
        if dir_fd is not None:
            os.close(dir_fd)
    mode = "?mode=ro&immutable=1" if readonly else "?mode=rw"
    conn = sqlite3.connect(_file_uri(target) + mode, uri=True, check_same_thread=False)
    try:
        # mode=rw never creates, so a link swapped in for a missing target fails
        # to open; a link to an existing file is caught here, before any write.
        row = conn.execute("PRAGMA database_list").fetchone()
        opened = row[2] if row else ""
        if opened and os.path.normcase(opened) != os.path.normcase(str(target)):
            raise FileRefusedError("the database file changed while it was being opened")
        _harden(conn)
        _refuse_foreign_schema(conn, schema)
    except BaseException:
        conn.close()
        raise
    return conn, created
