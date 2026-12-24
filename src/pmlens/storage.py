"""YAML file storage for PM Lens.

All YAML operations use safe_load / safe_dump only (security).
Output is human-readable with comment headers.

Concurrency (PMSERV-048 / ADR-011) and the private-save API (PMSERV-067):
- ``_save_yaml`` writes via ``utils._atomic_write_text`` (mkstemp + os.replace),
  preventing partial-write corruption on SIGKILL / OS crash.
- Public **mutators** (``add_*`` / ``update_*``) are the supported write API:
  each wraps the read-modify-write cycle in ``_yaml_transaction`` to prevent
  lost updates between concurrent processes. External callers MUST go through
  these — not through raw saves.
- ``_save_*`` helpers (``_save_tasks`` / ``_save_project`` / …) are PRIVATE raw
  I/O with no locking, renamed from the former public ``save_*`` (PMSERV-067)
  precisely to enforce the rule above. The only sanctioned callers are:
  (a) the mutators in this module, and (b) a small set of in-layer composite
  read-modify-write sites that already hold their own ``_yaml_transaction`` and
  must avoid re-entrant locking — ``server.pm_add_issue`` (load_tasks + multi-
  edit + ``_save_tasks``), ``server.pm_discover`` / ``server.pm_cleanup``
  (``_save_registry`` under a held registry lock), and
  ``workflow.advance_step`` (``_save_workflows``). Those call ``_save_*``
  deliberately; the leading underscore marks the intentional lock bypass.

Decision Lineage (ADR-056 S1) is the first place that holds two ledger locks at
once: ``add_decision_with_lineage`` and ``change_decision_lineage`` take the
decisions.yaml lock and then the ADR's own lineage lock
(``.pm/.locks/decision_lineage-ADR-NNN.lock``), always in that order. A writer
that only touches a lineage (S2) takes the lineage lock alone and must not take
the decisions lock inside it, and nobody holds two lineage locks at once.
``_yaml_transaction`` enforces this order at run time: taking the decisions
lock while a lineage lock is held, or a second lineage lock, raises
``PmServerError`` at once instead of risking an AB-BA deadlock. Other lock
labels are not ranked and behave as before. Lineage files are read through
``lineage.read_lineage_raw`` (bounded, lock-free) and written only through
``_save_yaml`` from the two composite functions above.

The project's decision posture (S2) has a lock of its own,
``.pm/.locks/decision_policy.lock``, taken alone: ``change_decision_posture``
takes no other lock while it holds it, and no writer takes it inside another
lock. The label is not ranked, so the run-time check above does not cover it;
tests/test_decision_posture.py pins the convention.
"""

from __future__ import annotations

import datetime as _dt
import errno
import os
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

import yaml
from filelock import FileLock
from filelock import Timeout as FileLockTimeout
from pydantic import BaseModel

from . import lineage as _lineage
from . import policy as _policy
from . import safe_yaml as _safe_yaml
from .ledger_errors import LedgerReadError, LedgerWriteRefused, build_record, build_records
from .lineage import LineageChange, LineageWriteRefused
from .models import (
    DailyLog,
    DailyLogEntry,
    Decision,
    DecisionStatus,
    KnowledgeNotFoundError,
    KnowledgeRecord,
    Milestone,
    PmServerError,
    Project,
    ProjectNotFoundError,
    Registry,
    RegistryEntry,
    Risk,
    Task,
    TaskNotFoundError,
    Workflow,
    WorkflowNotFoundError,
    WorkflowStep,
    WorkflowTemplate,
    has_url_credentials,
)
from .utils import (
    FileRefusedError,
    _atomic_write_text,
    _no_dir_fd,
    create_file_in_dir,
    open_dir_below,
    read_file_in_dir,
    replace_file_in_dir,
    write_file_below,
)

PM_DIR = ".pm"
GLOBAL_PM_DIR = Path.home() / ".pm"

DEFAULT_LOCK_TIMEOUT_S = 5.0
# Env override for the lock-acquire timeout (PMSERV-109). Lets operators on slow
# or heavily-contended filesystems (networked storage, oversubscribed CI runners)
# raise the timeout without weakening the in-process fail-fast default.
_LOCK_TIMEOUT_ENV = "PM_LOCK_TIMEOUT_S"
_LOCKS_DIR = ".locks"
_LOCKS_GITIGNORE = "*\n!.gitignore\n"

# ``.pm/.gitignore``: what pm_init seeds so that ``git add .`` in a user's
# repository does not stage pmlens's databases. The draft databases hold
# ``raw_content``, the text before redaction. The memory database is ignored by
# default as well: it is binary, it can hold private notes, and tracking it
# while its ``-wal`` sidecar is ignored commits a file that can lack its
# newest rows.
PM_GITIGNORE = ".gitignore"
PM_GITIGNORE_ENTRIES: tuple[str, ...] = (
    "drafts.db*",
    "x_drafts.db*",
    "memory.db*",
    "*.db-wal",
    "*.db-shm",
    ".locks/",
)
_PM_GITIGNORE_TEXT = """\
# Created by pmlens (pm_init). pmlens never rewrites this file: edit it freely.
#
# Draft databases hold text before redaction. Keep them ignored.
drafts.db*
x_drafts.db*
# The memory database. Remove the next line to track memory.db in git; the
# sidecar rules below still apply, so a tracked copy can lack its newest rows.
memory.db*
# SQLite sidecars of any database here, and pmlens's lock files.
*.db-wal
*.db-shm
.locks/
"""


# ─── Internal helpers ────────────────────────────────


def _yaml_header(filename: str) -> str:
    return f"# PM Lens - {filename}\n"


# How far YAML aliases may inflate a ledger past its own size (see
# _expanded_size). A ledger pmlens wrote has no aliases at all, so the factor
# only matters for hand-edited or planted files.
_EXPANSION_FLOOR = 4 * 1024 * 1024
_EXPANSION_FACTOR = 4


class _ExpansionLimitError(Exception):
    """Raised by :func:`_expanded_size` once the running total passes its limit."""


def _expanded_size(root: object, limit: int) -> int:
    """Size of ``root`` once every YAML alias is written out in full.

    safe_load shares one object for every ``*alias``. PyYAML re-emits shared
    lists and dicts as anchors, but never strings, and pydantic copies the
    lists of declared fields, so a rewrite or a JSON response expands each
    reference: a few hundred bytes of nested aliases became ~20 MB and seconds
    under the ledger lock. Each container is sized once (memoised by id) and
    added once per reference, so this runs in linear time; a cycle counts as
    one node. Strings and bytes count their length, other scalars 1.

    Raises:
        _ExpansionLimitError: as soon as the size passes ``limit``.
    """
    memo: dict[int, int] = {}
    active: set[int] = set()

    def leaf(value: object) -> int:
        return len(value) if isinstance(value, (str, bytes)) else 1

    def children(node: object) -> Iterable[object]:
        if isinstance(node, dict):
            return chain.from_iterable(node.items())
        return node  # list / tuple / set

    containers = (dict, list, tuple, set)
    if not isinstance(root, containers):
        return leaf(root)
    stack: list[tuple[object, bool]] = [(root, False)]
    while stack:
        node, expanded = stack.pop()
        nid = id(node)
        if expanded:
            size = 1
            for child in children(node):
                size += memo.get(id(child), 1) if isinstance(child, containers) else leaf(child)
                if size > limit:
                    raise _ExpansionLimitError
            memo[nid] = size
            active.discard(nid)
            continue
        if nid in memo or nid in active:
            continue
        active.add(nid)
        stack.append((node, True))
        for child in children(node):
            if isinstance(child, containers) and id(child) not in memo and id(child) not in active:
                stack.append((child, False))
    return memo[id(root)]


# A project ledger larger than this is not read. The largest ones seen are under
# 1 MiB, and PyYAML would take minutes over a file near the limit.
_LEDGER_MAX_BYTES = 64 * 1024 * 1024


def _load_yaml(path: Path, *, root: Path | None = None) -> dict | list | None:
    """Parse a YAML ledger, or None when there is no such file.

    Args:
        path: The file to read.
        root: For a project ledger, its ``.pm`` directory: a symlink at the file
            or at a directory between the two is refused, since the text of
            whatever it points at would end up in tool responses (PMSERV-278).
            ``.pm`` itself may be a symlink. None for files no repository
            supplies (the ``~/.pm`` registry, the built-in templates), which are
            read as before.

    Raises:
        LedgerReadError: The file cannot be read or is not valid YAML; quotes
            nothing from it.
    """
    if root is None:
        if not path.exists():
            return None
        return _parse_yaml_text(path.read_text(encoding="utf-8"), path.name)
    parts = path.relative_to(root).parts
    try:
        directory = root.resolve()
    except (OSError, RuntimeError):  # a link loop
        summary = "the .pm directory could not be opened"
        raise LedgerReadError(f"{path.name}: {summary}", summary) from None
    return _read_contained_yaml(
        directory,
        parts,
        "/".join(parts),
        _LEDGER_MAX_BYTES,
        symlink_note="pmlens does not follow symlinks inside .pm (to move or share the data, "
        "make .pm itself the symlink)",
    )


def _read_contained_yaml(
    directory: Path,
    name: str | Sequence[str],
    file: str,
    max_bytes: int,
    *,
    symlink_note: str,
) -> dict | list | None:
    """Parse a YAML file below ``directory``, or None when there is no such file.

    The file is read once without following a symlink (utils.read_file_in_dir),
    so neither a link nor a swap after a check can redirect it elsewhere.

    Args:
        directory: The directory the file must be under.
        name: The file name, or its path below ``directory`` as parts.
        file: The name to use in messages.
        max_bytes: The largest file accepted.
        symlink_note: What a message adds when the reason for refusing the file
            is a symlink.

    Raises:
        LedgerReadError: The file exists but is a symlink (or a directory on the
            way is), not a regular file, larger than the limit, not UTF-8 or not
            valid YAML.
    """
    try:
        raw = read_file_in_dir(directory, name, max_bytes)
    except FileRefusedError as exc:
        summary = str(exc)
        if "symlink" in summary:
            summary += f"; {symlink_note}"
        raise LedgerReadError(f"{file}: {summary}", summary) from None
    if raw is None:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        summary = "the file is not UTF-8 text"
        raise LedgerReadError(f"{file}: {summary}", summary) from None
    return _parse_yaml_text(text, file)


def _parse_yaml_text(text: str, name: str) -> dict | list | None:
    """Parse a ledger's text; errors quote nothing from it (PMSERV-266).

    Args:
        text: The file's text.
        name: The file name for messages.
    """
    try:
        data = _safe_yaml.safe_load(text)
    except yaml.YAMLError as e:
        # Position only: str(e) quotes the offending line, which can be a secret.
        # from None: FastMCP logs a tool's traceback with its chained exceptions.
        summary = _lineage.error_summary(e)
        raise LedgerReadError(f"Failed to parse {name}: {summary}", summary) from None
    limit = max(_EXPANSION_FLOOR, _EXPANSION_FACTOR * len(text))
    try:
        _expanded_size(data, limit)
    except _ExpansionLimitError:
        summary = (
            f"grows past {limit} characters once its YAML aliases (*name) are expanded; "
            "replace the aliases with plain values"
        )
        raise LedgerReadError(f"{name} {summary}", summary) from None
    return data


def _save_yaml(
    path: Path, data: dict | list, header_name: str, *, root: Path | None = None
) -> None:
    """Write a YAML ledger atomically.

    Args:
        path: The file to write.
        data: The document.
        header_name: The name in the file's comment header.
        root: For a project ledger, its ``.pm`` directory: nothing below it is
            followed if it is a symlink (PMSERV-277). None for files outside a
            project (the ``~/.pm`` registry), written as before.

    Raises:
        LedgerWriteRefused: A directory on the way or the file is a symlink or
            not a regular file.
    """
    body = yaml.safe_dump(
        data,
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
    )
    text = _yaml_header(header_name) + body
    if root is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, text)
        return
    parts = path.relative_to(root).parts
    try:
        # The platform's newlines, as the text-mode write before PMSERV-277 did.
        replace_file_in_dir(root, parts, text.replace("\n", os.linesep).encode("utf-8"))
    except FileRefusedError as exc:
        raise _write_refused("/".join(parts), exc) from None


def _write_refused(rel: str, exc: FileRefusedError) -> LedgerWriteRefused:
    reason = str(exc)
    if "symlink" in reason or "not a regular file" in reason or "not a directory" in reason:
        return LedgerWriteRefused(
            f"refusing to write .pm/{rel}: it or a directory on the way is {reason}; pmlens does "
            "not write through symlinks inside .pm (to move or share the data, make .pm itself "
            "the symlink)"
        )
    return LedgerWriteRefused(f"could not write .pm/{rel}: {reason}")


def _is_link(path: Path) -> bool:
    """Whether ``path`` is a symlink or (Windows) a junction."""
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    return os.path.islink(path) or bool(isjunction and isjunction(path))


def _ensure_locks_dir(
    base_dir: Path, *, contained: bool = True
) -> tuple[Path, tuple[int, int] | None]:
    """Create ``base_dir/.locks/`` and seed it with a self-ignoring .gitignore.

    The seeded ``.gitignore`` (``*\\n!.gitignore\\n``) means lock files never
    get committed, even for users who track ``.pm/`` in git.

    A repository can ship ``.pm/.locks`` or ``.pm/.locks/.gitignore`` as a
    symlink (PMSERV-277): ``write_text`` through a dangling ``.gitignore`` link
    created its target, such as git's global excludes file, with ``*`` in it,
    and lock files landed in a linked directory, where filelock truncates a
    same-named file. ``.locks`` is opened without following a link and the
    ``.gitignore`` is created only if no entry has that name, so neither is
    written through. ``base_dir`` itself is trusted.

    Returns:
        The lock directory and its (st_dev, st_ino), which the caller checks
        again once the lock is held (None where ``os.open`` takes no
        ``dir_fd``).

    ``contained=False`` is for the home ``~/.pm`` registry, which no repository
    supplies: its ``.locks`` is used as before, a user's symlink included.

    Raises:
        LedgerWriteRefused: ``.locks`` is a symlink or not a directory.
    """
    lock_dir = base_dir / _LOCKS_DIR
    if not contained:
        lock_dir.mkdir(parents=True, exist_ok=True)
        gitignore = lock_dir / ".gitignore"
        if not gitignore.is_symlink() and not gitignore.exists():
            gitignore.write_text(_LOCKS_GITIGNORE, encoding="utf-8")
        return lock_dir, None
    if _no_dir_fd():  # pragma: no cover - Windows: lstat checks, not atomic
        if lock_dir.is_symlink():
            raise _write_refused(_LOCKS_DIR, FileRefusedError("a symlink or not a directory"))
        lock_dir.mkdir(parents=True, exist_ok=True)
        gitignore = lock_dir / ".gitignore"
        if not gitignore.is_symlink() and not gitignore.exists():
            gitignore.write_text(_LOCKS_GITIGNORE, encoding="utf-8")
        return lock_dir, None
    try:
        fd = open_dir_below(base_dir, (_LOCKS_DIR,))
    except FileRefusedError as exc:
        raise _write_refused(_LOCKS_DIR, exc) from None
    try:
        create_file_in_dir(fd, ".gitignore", _LOCKS_GITIGNORE.encode("utf-8"))
        info = os.fstat(fd)
    finally:
        os.close(fd)
    return lock_dir, (info.st_dev, info.st_ino)


def _resolve_lock_timeout() -> float:
    """Resolve the default lock-acquire timeout, honoring ``PM_LOCK_TIMEOUT_S``.

    The in-process default is :data:`DEFAULT_LOCK_TIMEOUT_S` (5s) — deliberately
    fail-fast so a genuinely stuck lock surfaces quickly to the caller. Operators
    on slow or heavily-contended filesystems (networked storage, oversubscribed
    CI runners) can raise it via the ``PM_LOCK_TIMEOUT_S`` environment variable
    without weakening that default for everyone. Missing, non-numeric, or
    non-positive values fall back to :data:`DEFAULT_LOCK_TIMEOUT_S`.
    """
    raw = os.environ.get(_LOCK_TIMEOUT_ENV)
    if raw is None:
        return DEFAULT_LOCK_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_LOCK_TIMEOUT_S
    return value if value > 0 else DEFAULT_LOCK_TIMEOUT_S


@contextmanager
def _yaml_transaction(
    base_dir: Path,
    filename: str,
    *,
    timeout: float | None = None,
) -> Iterator[None]:
    """Acquire an exclusive lock for a yaml file's read-modify-write cycle.

    The lock file lives at ``base_dir/.locks/{stem}.lock`` where ``stem`` is
    ``filename`` with any ``.yaml`` suffix stripped (so callers can pass either
    ``"tasks.yaml"`` or a plain label like ``"registry"``).

    ``timeout`` is the seconds to wait for the lock. When ``None`` (the default
    used by every mutator), it is resolved via :func:`_resolve_lock_timeout`,
    which honors the ``PM_LOCK_TIMEOUT_S`` env override. An explicit value (e.g.
    a short timeout in tests asserting contention) bypasses the env entirely.

    Raises ``PmServerError`` if the lock cannot be acquired within ``timeout``
    seconds.

    Implementation note: ``filelock.FileLock`` is reentrant within the same
    instance but two distinct ``FileLock(same_path)`` calls in the same process
    deadlock. The convention for callers: do not nest mutators — i.e. inside
    a ``with _yaml_transaction(...):`` block, do not call another public
    mutator that would acquire the same lock.

    Nesting two ledger locks is allowed in exactly one order, decisions →
    ``decision_lineage-ADR-NNN`` (ADR-056 S1), and that order is checked at run
    time per thread: a ranked lock (decisions = 0, any lineage = 1) cannot be
    taken while a lock of the same or a higher rank is held. The violation
    raises ``PmServerError`` before any waiting, so holding a lineage lock and
    then asking for decisions (or for a second lineage) fails at once rather
    than deadlocking. Unranked labels (tasks, registry, daily-…) are not
    checked.
    """
    stem = filename.removesuffix(".yaml")
    rank = _lock_rank(stem)
    held = _held_ranked_locks()
    if rank is not None:
        blocking = [label for label, held_rank in held if held_rank >= rank]
        if blocking:
            raise PmServerError(
                f"lock order violation: cannot take {stem} while holding {blocking[-1]} "
                "(decisions must come first, and only one decision_lineage lock at a time)"
            )
    if timeout is None:
        timeout = _resolve_lock_timeout()
    # The registry lock lives in the home ~/.pm, which no repository supplies.
    contained = stem != "registry"
    lock_dir, identity = _ensure_locks_dir(base_dir, contained=contained)
    lock_path = lock_dir / f"{stem}.lock"
    lock = FileLock(str(lock_path), timeout=timeout)
    try:
        lock.acquire()
    except FileLockTimeout as e:
        raise PmServerError(
            f"Failed to acquire lock on {filename}: timeout after {timeout}s"
        ) from e
    except OSError as e:
        # filelock opens the lock file with O_NOFOLLOW: a symlink there is ELOOP.
        # On Windows it raises a bare OSError (no errno) for a reparse point.
        if e.errno in {errno.ELOOP, errno.EMLINK} or (contained and _is_link(lock_path)):
            raise _write_refused(
                f"{_LOCKS_DIR}/{stem}.lock", FileRefusedError("a symlink")
            ) from None
        raise
    try:
        if identity is not None:
            # .locks swapped for a link between the check and filelock's open
            # by path: the lock is not where it was checked, so refuse.
            try:
                now = os.stat(lock_dir, follow_symlinks=False)
            except OSError:
                now = None
            if now is None or (now.st_dev, now.st_ino) != identity:
                raise _write_refused(_LOCKS_DIR, FileRefusedError("a symlink or not a directory"))
        if rank is not None:
            held.append((stem, rank))
        try:
            yield
        finally:
            if rank is not None:
                held.pop()
    finally:
        lock.release()


# Per-thread stack of the ranked ledger locks currently held (see
# _yaml_transaction). The MCP server runs sync tools on worker threads, so the
# order is tracked per thread; across processes the order itself is what keeps
# two writers from deadlocking.
_LOCK_STATE = threading.local()
_DECISIONS_LOCK = "decisions"
_LINEAGE_LOCK_PREFIX = "decision_lineage-"


def _lock_rank(stem: str) -> int | None:
    """Rank of a lock label in the decisions → decision_lineage order, if any."""
    if stem == _DECISIONS_LOCK:
        return 0
    if stem.startswith(_LINEAGE_LOCK_PREFIX):
        return 1
    return None


def _held_ranked_locks() -> list[tuple[str, int]]:
    """This thread's stack of held ranked locks (label, rank)."""
    stack = getattr(_LOCK_STATE, "stack", None)
    if stack is None:
        stack = []
        _LOCK_STATE.stack = stack
    return stack


def _model_dump(model: BaseModel) -> dict:
    """Dump a Pydantic model to a dict for ``yaml.safe_dump``.

    Declared fields go through ``mode="json"`` (enums and dates become plain
    scalars). Keys kept by ``extra="allow"`` (PMSERV-218) are written back as
    the very objects ``safe_load`` produced, NOT re-serialised: a JSON-mode dump
    copies every shared reference, so a YAML alias "billion laughs" in an
    unknown key expanded to ~117 MB and held the ledger lock for ~25 s, while
    ``!!binary`` or a recursive anchor made every later write raise. Handed over
    unchanged, ``safe_dump`` re-emits the anchors/aliases and keeps the value's
    YAML type (bytes, dates, NaN, non-string keys) intact.
    """
    data = model.model_dump(mode="json", exclude=_extra_exclusions(model) or None)
    _merge_raw_extras(model, data)
    return data


def _extra_exclusions(model: BaseModel) -> dict:
    """``exclude`` spec covering a model's extras, nested models included."""
    spec: dict = dict.fromkeys(model.__pydantic_extra__ or {}, True)
    for name in type(model).model_fields:
        value = getattr(model, name, None)
        if isinstance(value, BaseModel):
            nested = _extra_exclusions(value)
            if nested:
                spec[name] = nested
    return spec


def _merge_raw_extras(model: BaseModel, data: dict) -> None:
    """Put each model's extras back into ``data`` as the loaded objects."""
    data.update(model.__pydantic_extra__ or {})
    for name in type(model).model_fields:
        value = getattr(model, name, None)
        if isinstance(value, BaseModel) and isinstance(data.get(name), dict):
            _merge_raw_extras(value, data[name])


def _with_sibling_keys(path: Path, list_key: str, items: list[dict], *, root: Path) -> dict:
    """Build a ledger document that keeps the file's other top-level keys.

    Whole-file rewrites used to emit only ``{list_key: [...]}``, so any
    top-level key a newer pmlens (or a person) added was dropped on the next
    write (PMSERV-218). Key order is preserved; ``list_key`` stays in place.
    """
    existing = _load_yaml(path, root=root)
    if not isinstance(existing, dict):
        return {list_key: items}
    doc = {k: (items if k == list_key else v) for k, v in existing.items()}
    doc.setdefault(list_key, items)
    return doc


def _next_number_from_ids(ids: Iterable[str]) -> int:
    """Return max(numeric id suffix) + 1, or 1 when there is none.

    Only ASCII digits count: ``"²".isdigit()`` is True but ``int("²")`` raises
    a ValueError that quotes the stored id (PMSERV-266).
    """
    numbers = []
    for item_id in ids:
        parts = item_id.rsplit("-", 1)
        if len(parts) == 2 and parts[1].isascii() and parts[1].isdigit():
            numbers.append(int(parts[1]))
    return max(numbers, default=0) + 1


def _reject_duplicate_id(existing_ids: Iterable[str], new_id: str, ledger: str) -> None:
    """Refuse to append a record whose id is already in the ledger.

    Last line of defence for the numbering race (PMSERV-219): two records with
    the same id would otherwise both be saved, and every lookup by id would
    silently act on the first one only.
    """
    if new_id in set(existing_ids):
        raise PmServerError(f"{new_id} already exists in {ledger}; refusing a duplicate id")


# ─── Project ─────────────────────────────────────────


def has_project_file(pm_path: Path) -> bool:
    """Whether ``.pm`` holds a project.yaml, for the tools that look at every project.

    Also True when that cannot be told, for example without permission to enter
    ``.pm`` or on a network drive that fails: loading it then says why
    (:class:`LedgerReadError`). In that case ``Path.exists`` raises up to Python
    3.13 and answers False from 3.14 on.
    """
    try:
        (pm_path / "project.yaml").stat()
    except OSError as exc:
        # Not there, below a file, or behind a link that leads to itself.
        return exc.errno not in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}
    except ValueError:  # a null character in the path
        return False
    return True


def load_project(pm_path: Path) -> Project:
    """Load project.yaml. Returns default Project if file doesn't exist."""
    data = _load_yaml(pm_path / "project.yaml", root=pm_path)
    if data is None:
        return Project(name=pm_path.parent.name)
    return build_record(Project, data, "project.yaml")


def saved_repository_has_credentials(pm_path: Path) -> bool:
    """Whether ``repository`` in project.yaml itself still holds credentials.

    :class:`Project` leaves them out of what it loads, so only the file shows it.
    A user name alone does not count (:func:`models.has_url_credentials`).
    """
    data = _load_yaml(pm_path / "project.yaml", root=pm_path)
    url = data.get("repository") if isinstance(data, dict) else None
    return isinstance(url, str) and has_url_credentials(url)


def _save_project(pm_path: Path, project: Project) -> None:
    """Save project to project.yaml."""
    _save_yaml(pm_path / "project.yaml", _model_dump(project), "project.yaml", root=pm_path)


def load_tracks(pm_path: Path) -> dict[str, list[str]]:
    """Load ``.pm/tracks.yaml`` — logical work-line label → branch glob patterns.

    Used by ``pm_recall(track=...)`` to resolve a logical line label (e.g.
    本流 / 論文 / 教材) to the git branches whose session summaries belong to that
    line (PMSERV-125 / ADR-028 / SynapticLedger ADR-035). Resolution happens at
    *query* time, so renaming or adding branches within a line never breaks
    continuity history.

    File format (absent file ⇒ ``{}`` ⇒ ``track`` is matched as a raw branch)::

        tracks:
          本流: [main]
          論文: [feat/p3-*, research/wave-scattering-*]
          教材: [edu/*]

    Returns a mapping of ``label -> [fnmatch glob, ...]``. A scalar value is
    promoted to a one-element list; non-string / empty patterns are dropped; a
    label left with no patterns is omitted. Raises ``PmServerError`` on
    malformed YAML (callers may degrade to raw-branch resolution).
    """
    data = _load_yaml(pm_path / "tracks.yaml", root=pm_path)
    if not isinstance(data, dict):
        return {}
    raw = data.get("tracks")
    if not isinstance(raw, dict):
        return {}
    result: dict[str, list[str]] = {}
    for label, globs in raw.items():
        if isinstance(globs, str):
            patterns = [globs] if globs.strip() else []
        elif isinstance(globs, list):
            patterns = [g for g in globs if isinstance(g, str) and g.strip()]
        else:
            patterns = []
        if patterns:
            result[str(label)] = patterns
    return result


# ─── Tasks ───────────────────────────────────────────


def load_tasks(pm_path: Path) -> list[Task]:
    """Load all tasks from tasks.yaml."""
    data = _load_yaml(pm_path / "tasks.yaml", root=pm_path)
    if data is None or not isinstance(data, dict) or "tasks" not in data:
        return []
    return build_records(Task, data["tasks"], "tasks.yaml", "tasks")


def _save_tasks(pm_path: Path, tasks: list[Task]) -> None:
    """Save all tasks to tasks.yaml."""
    _save_yaml(
        pm_path / "tasks.yaml",
        {"tasks": [_model_dump(t) for t in tasks]},
        "tasks.yaml",
        root=pm_path,
    )


def add_task(pm_path: Path, task: Task) -> Task:
    """Append a new task and save."""
    with _yaml_transaction(pm_path, "tasks.yaml"):
        tasks = load_tasks(pm_path)
        _reject_duplicate_id((t.id for t in tasks), task.id, "tasks.yaml")
        tasks.append(task)
        _save_tasks(pm_path, tasks)
    return task


def add_task_with_next_id(pm_path: Path, build: Callable[[int], Task]) -> Task:
    """Number and append a task inside ONE tasks.yaml transaction (PMSERV-219).

    ``build`` receives the next task number and returns the Task to append.
    Computing the number outside the lock (``next_task_number`` + ``add_task``)
    let two concurrent callers take the same number and save duplicate ids.

    Contract for every ``add_*_with_next_id``: ``build`` runs while the ledger
    lock is held, so it must only construct the record. Calling a mutator or
    taking any ledger lock from inside it self-deadlocks (same lock) or risks
    an AB-BA deadlock (another ledger); do that work before or after the call.
    The one exception is the decisions → decision_lineage order that this
    module's composite functions (``add_decision_with_lineage``,
    ``change_decision_lineage``) take outside ``build``; ``_yaml_transaction``
    checks that order at run time.
    """
    with _yaml_transaction(pm_path, "tasks.yaml"):
        tasks = load_tasks(pm_path)
        task = build(_next_task_number_from_list(tasks))
        _reject_duplicate_id((t.id for t in tasks), task.id, "tasks.yaml")
        tasks.append(task)
        _save_tasks(pm_path, tasks)
    return task


def update_task(pm_path: Path, task_id: str, **updates) -> Task:
    """Update fields on an existing task by ID."""
    with _yaml_transaction(pm_path, "tasks.yaml"):
        tasks = load_tasks(pm_path)
        for task in tasks:
            if task.id == task_id:
                for key, value in updates.items():
                    if value is not None and hasattr(task, key):
                        setattr(task, key, value)
                task.updated = _dt.date.today()
                _save_tasks(pm_path, tasks)
                return task
    raise TaskNotFoundError(f"Task {task_id} not found")


def _next_task_number_from_list(tasks: list[Task]) -> int:
    """Compute the next task number from an already-loaded tasks list.

    Pure helper for compound-RMW callers that already hold
    ``_yaml_transaction(..., 'tasks.yaml')`` (e.g. ``pm_add_issue`` —
    see ADR-012 / PMSERV-065). Avoids the nested-load race that would
    occur if ``next_task_number`` were re-entered inside an open lock.
    """
    return _next_number_from_ids(t.id for t in tasks)


def next_task_number(pm_path: Path) -> int:
    """Return the next available task number.

    Read-only preview: it takes no lock, so do not use it to number a record
    you are about to append — use :func:`add_task_with_next_id` (PMSERV-219).
    """
    return _next_task_number_from_list(load_tasks(pm_path))


# ─── Decisions ───────────────────────────────────────


def load_decisions(pm_path: Path) -> list[Decision]:
    """Load all ADRs from decisions.yaml."""
    data = _load_yaml(pm_path / "decisions.yaml", root=pm_path)
    if data is None or not isinstance(data, dict) or "decisions" not in data:
        return []
    return build_records(Decision, data["decisions"], "decisions.yaml", "decisions")


def _save_decisions(pm_path: Path, decisions: list[Decision]) -> None:
    """Save all decisions to decisions.yaml (other top-level keys are kept)."""
    path = pm_path / "decisions.yaml"
    _save_yaml(
        path,
        _with_sibling_keys(path, "decisions", [_model_dump(d) for d in decisions], root=pm_path),
        "decisions.yaml",
        root=pm_path,
    )


def unknown_decision_statuses(decisions: list[Decision]) -> list[dict]:
    """Return ``{"id", "status"}`` for ADRs whose status is not a DecisionStatus.

    Loading keeps such a value as a raw string rather than failing the whole
    file (PMSERV-218); pm_status reports them as ``decision_status_unknown``.
    """
    return [
        {"id": d.id, "status": d.status}
        for d in decisions
        if not isinstance(d.status, DecisionStatus)
    ]


def _require_known_status(decision: Decision) -> None:
    """A NEW ADR must carry a DecisionStatus value (PMSERV-218 / ADR-056 D1).

    Loading tolerates an unknown status so one odd record does not take the
    whole file down, but writing one would make decisions.yaml unreadable for
    every already-shipped reader, so new records are held to the enum.
    """
    if not isinstance(decision.status, DecisionStatus):
        allowed = ", ".join(s.value for s in DecisionStatus)
        raise PmServerError(f"{decision.id}: status {decision.status!r} is not one of {allowed}")


def add_decision(pm_path: Path, decision: Decision) -> Decision:
    """Append a new ADR and save."""
    _require_known_status(decision)
    with _yaml_transaction(pm_path, "decisions.yaml"):
        decisions = load_decisions(pm_path)
        _reject_duplicate_id((d.id for d in decisions), decision.id, "decisions.yaml")
        decisions.append(decision)
        _save_decisions(pm_path, decisions)
    return decision


def add_decision_with_next_id(pm_path: Path, build: Callable[[int], Decision]) -> Decision:
    """Number and append an ADR inside ONE decisions.yaml transaction (PMSERV-219).

    ``build`` runs under the lock — see :func:`add_task_with_next_id`. Numbers
    skip ids still held by a lineage file (:func:`_next_decision_number`).
    """
    with _yaml_transaction(pm_path, "decisions.yaml"):
        decisions = load_decisions(pm_path)
        decision = build(_next_decision_number(pm_path, decisions))
        _require_known_status(decision)
        _reject_duplicate_id((d.id for d in decisions), decision.id, "decisions.yaml")
        decisions.append(decision)
        _save_decisions(pm_path, decisions)
    return decision


def next_decision_number(pm_path: Path) -> int:
    """Return the next available ADR number (read-only preview, no lock)."""
    return _next_decision_number(pm_path, load_decisions(pm_path))


def _lineage_stems(pm_path: Path) -> list[str]:
    """Ids of the lineage files on disk (``ADR-*.yaml`` whose stem is an ADR id).

    The stem must match ``lineage.DECISION_ID_RE``: ``"ADR-²".isdigit()`` is
    True but ``int("²")`` raises, and a ``tmp*.tmp`` left by a killed atomic
    write is not a lineage at all.
    """
    directory = pm_path / _lineage.LINEAGE_DIR
    try:
        names = [entry.stem for entry in directory.glob("ADR-*.yaml")]
    except OSError:
        return []
    return [name for name in names if _lineage.is_decision_id(name)]


def _next_decision_number(pm_path: Path, decisions: list[Decision]) -> int:
    """Next ADR number: past every id in decisions.yaml AND every lineage file.

    Counting lineage files keeps a new ADR off an orphaned lineage (one whose
    ADR was deleted by hand), which would otherwise hand the new ADR an old
    lifecycle, declared values and events (design §5.1).
    """
    return _next_number_from_ids(chain((d.id for d in decisions), _lineage_stems(pm_path)))


@dataclass(frozen=True)
class DecisionWrite:
    """Result of :func:`add_decision_with_lineage`.

    Attributes:
        decision: The appended ADR, or ``None`` when ``error`` is set.
        error: ``decision_id_exhausted`` or ``decisions_yaml_unreadable``
            (nothing written in either case), else ``None``.
        error_detail: For ``decisions_yaml_unreadable``, a content-free
            summary (:func:`lineage.error_summary`): the YAML position, or which
            record and fields are invalid; never the exception text.
        lineage_state: ``written``; ``not_written`` (checking for or writing
            the lineage failed with an OS error — the ADR is saved without a
            lineage); or ``preexisting`` (a file was already there and was
            left untouched).
        recorded_at: The timestamp stored in the new lineage (``None`` unless
            it was written).
        lifecycle: The lifecycle readers show for the ADR after the call: the
            new lineage's when written, otherwise what
            :func:`lineage.effective_lifecycle` finds (derived from the status,
            or a preexisting file's own lifecycle when that file is attributed
            to the ADR).
    """

    decision: Decision | None
    error: str | None = None
    error_detail: str | None = None
    lineage_state: str = "written"
    recorded_at: str | None = None
    lifecycle: str | None = None


class _SizeCapExceededError(Exception):
    """The text a :class:`_CappedText` holds would exceed its cap."""


def written_size(text: str) -> int:
    """How many bytes ``_save_yaml(root=...)`` writes for ``text`` (S2 spec §2.8).

    It writes the platform's newlines, so on Windows every newline becomes two
    bytes on disk, and readers cap a file by its size on disk
    (``lineage._read_bounded``). Comparing the LF text's UTF-8 length with a
    cap would accept a lineage that is then too large to read back; every
    size cap of a rewritten ledger counts through this one function instead.
    """
    size = len(text) if text.isascii() else len(text.encode("utf-8"))
    if os.linesep != "\n":
        size += text.count("\n") * (len(os.linesep.encode("utf-8")) - 1)
    return size


class _CappedText:
    """A text stream for ``safe_dump`` that refuses to hold more than ``limit`` bytes on disk.

    safe_dump writes a string out once per place it appears (PyYAML never
    gives a str an anchor), so a small lineage whose unknown keys repeat one
    long string through aliases expands on every rewrite: a 45 KB file took
    20 s and 300 MB to dump, under both locks. Counting while the emitter
    writes stops after about ``limit`` bytes instead. The bytes are counted as
    ``_save_yaml`` writes them (:func:`written_size`).
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._size = 0
        self._parts: list[str] = []

    def write(self, text: str) -> None:
        """Take one chunk from the emitter.

        Raises:
            _SizeCapExceededError: The text would exceed the cap.
        """
        self._size += written_size(text)
        if self._size > self._limit:
            raise _SizeCapExceededError
        self._parts.append(text)

    def flush(self) -> None:
        """Nothing to flush (the emitter calls it at the end of the stream)."""

    def getvalue(self) -> str:
        """Everything written so far."""
        return "".join(self._parts)


def _dump_yaml_capped(doc: Mapping, header_name: str, max_bytes: int) -> str | None:
    """The text ``_save_yaml`` writes for ``doc``, giving up once it would exceed ``max_bytes``.

    Produces the same text (header included) as ``_save_yaml`` with the LF
    newlines it holds before writing; ``max_bytes`` is compared with what
    goes to disk (:func:`written_size`). lineage.py cannot hold this because
    it never writes, not even to a stream. The time and memory a rewrite takes
    under a lock stay proportional to the cap, whatever the loaded document
    repeats.

    Args:
        doc: The document.
        header_name: The name in the file's comment header.
        max_bytes: The cap, in bytes as written.

    Returns:
        The text, or ``None`` when it would be larger than ``max_bytes``.

    Raises:
        RecursionError: The document nests too deeply to dump (readers refuse
            such files first: ``lineage.MAX_LINEAGE_DEPTH``).
        yaml.YAMLError: A value safe_dump cannot represent.
    """
    out = _CappedText(max_bytes)
    try:
        out.write(_yaml_header(header_name))
        yaml.safe_dump(
            doc,
            out,
            default_flow_style=False,
            allow_unicode=True,
            sort_keys=False,
        )
    except _SizeCapExceededError:
        return None
    return out.getvalue()


def _dump_lineage_capped(doc: Mapping, decision_id: str, max_bytes: int) -> str | None:
    """``lineage.dump_lineage`` under a cap: :func:`_dump_yaml_capped` with the lineage header."""
    return _dump_yaml_capped(doc, _lineage.lineage_header_name(decision_id), max_bytes)


def _lineage_write_target(pm_path: Path, decision_id: str) -> Path:
    """Path of an ADR's lineage file, refusing a symlinked lineage directory.

    Callers decide what a symlink at the file itself means: creation treats it
    as an existing file (left alone), a change refuses it.

    Raises:
        LineageWriteRefused: The id is not an ADR id, or the lineage directory
            is a symbolic link (``decision_lineage_unreadable``).
    """
    if not _lineage.is_decision_id(decision_id):
        raise LineageWriteRefused(
            _lineage.LINEAGE_UNREADABLE, "a lineage file needs an id of the form ADR-NNN"
        )
    directory = pm_path / _lineage.LINEAGE_DIR
    if directory.is_symlink():
        raise LineageWriteRefused(
            _lineage.LINEAGE_UNREADABLE,
            f".pm/{_lineage.LINEAGE_DIR} is a symbolic link; refusing to write through it",
        )
    return directory / f"{decision_id}.yaml"


def add_decision_with_lineage(
    pm_path: Path,
    build: Callable[[int], Decision],
    *,
    declared: Mapping[str, str] | None = None,
    via: str = "pm_add_decision",
) -> DecisionWrite:
    """Number and append an ADR, then create its lineage (design §5.1).

    Locks are taken decisions → ``decision_lineage-ADR-NNN``, and the lineage
    lock is taken before anything is written, so a lineage-lock timeout leaves
    both files untouched. Writes go decisions.yaml first, lineage second: if
    the process dies between them, or checking for or writing the lineage
    fails with an OS error (``lineage_state="not_written"``), the ADR exists
    without a lineage and readers derive its lifecycle from the status. An
    existing lineage file is never overwritten (``lineage_state="preexisting"``),
    and a symlinked lineage directory refuses the call before anything is
    written.

    ``build`` runs under the decisions lock and must only construct the record
    (see :func:`add_task_with_next_id`); the lineage is written outside it.
    The title is stored as a reload of decisions.yaml gives it back
    (:func:`lineage.stored_title`), so the new lineage's anchor matches the
    ADR from the first read on.

    Args:
        pm_path: The project's ``.pm`` directory.
        build: Receives the next ADR number, returns the ADR to append. Its
            status must be a DecisionStatus and its id an ``ADR-NNN`` id.
        declared: Declared provenance (origin / recorded_timing /
            decision_kind); missing values are ``unknown``.
        via: The tool name recorded on the ``created`` event.

    Returns:
        The write result; ``error="decision_id_exhausted"`` when the next
        number would exceed 999,999, and ``error="decisions_yaml_unreadable"``
        when decisions.yaml cannot be loaded (described in ``error_detail`` by
        a content-free summary). Nothing is written in either case.

    Raises:
        LineageWriteRefused: ``.pm/decision_lineage`` is a symbolic link
            (``decision_lineage_unreadable``). Checked before anything is
            written, so nothing is.
        PmServerError: A lock timed out, a declared value or the status is
            outside its vocabulary, the id is not an ADR id, or it is a
            duplicate. Nothing is written in these cases.
    """
    problem = _lineage.declared_error(declared or {})
    if problem is not None:
        raise PmServerError(problem["message"])
    with _yaml_transaction(pm_path, "decisions.yaml"):
        try:
            decisions = load_decisions(pm_path)
        except Exception as exc:  # noqa: BLE001 - reported as a content-free summary
            # str(exc) would quote the offending YAML line or pydantic's
            # input_value, which can be a secret (design §4, D11).
            return DecisionWrite(
                decision=None,
                error="decisions_yaml_unreadable",
                error_detail=_lineage.error_summary(exc),
            )
        number = _next_decision_number(pm_path, decisions)
        if number > _lineage.MAX_DECISION_NUMBER:
            return DecisionWrite(decision=None, error="decision_id_exhausted")
        decision = build(number)
        _require_known_status(decision)
        _reject_duplicate_id((d.id for d in decisions), decision.id, "decisions.yaml")
        if not _lineage.is_decision_id(decision.id):
            raise PmServerError(f"{decision.id!r} is not an ADR-NNN id; refusing to record it")
        # Store the title in the form a reload gives back, so the anchor hashes
        # the title every reader sees: a YAML round trip turns U+0085 into a
        # space, which left a fresh ADR detached from its own lineage.
        title = _lineage.stored_title(decision.title)
        if title != decision.title:
            decision = decision.model_copy(update={"title": title})
        now = _lineage._utc_now()
        doc = _lineage.new_lineage_doc(decision, declared, now, via=via)
        with _yaml_transaction(pm_path, f"{_LINEAGE_LOCK_PREFIX}{decision.id}"):
            # Checked before decisions.yaml is written: a symlinked lineage
            # directory refuses the whole call instead of leaving an ADR
            # without its lineage (design §2.1).
            path = _lineage_write_target(pm_path, decision.id)
            decisions.append(decision)
            _save_decisions(pm_path, decisions)
            state = "written"
            lifecycle = doc["lifecycle"]
            # The existence check is inside the try: Path.exists() raises on
            # EACCES (an unsearchable lineage directory), and decisions.yaml is
            # already saved, so any OS error here means "nothing written".
            try:
                if path.exists() or path.is_symlink():
                    state = "preexisting"
                else:
                    _save_yaml(path, doc, _lineage.lineage_header_name(decision.id), root=pm_path)
            except (OSError, LedgerWriteRefused):
                state = "not_written"
            if state != "written":
                # Report what a reader shows for this ADR now. A preexisting
                # file without an anchor is attributed to the new ADR, so its
                # lifecycle (not the one this call started with) is shown.
                lifecycle = _lineage.effective_lifecycle(
                    decision, _lineage.read_lineage_raw(pm_path, decision.id)
                )
    return DecisionWrite(
        decision=decision,
        lineage_state=state,
        recorded_at=now if state == "written" else None,
        lifecycle=lifecycle,
    )


@dataclass
class LineageChangeResult:
    """Result of :func:`change_decision_lineage` (design §4.3).

    Attributes:
        status: ``updated``, ``unchanged`` or ``error``.
        decision_id: The ADR id the call named.
        error: The error dict when ``status == "error"`` (nothing was written).
        lifecycle: The lineage lifecycle after the call.
        decision_status: decisions.yaml's status after the call (a redacted label).
        changes: What changed (``lifecycle`` / ``decision_status`` / ``declared``,
            or ``fact_core`` for a fact core call).
        links: The ADR's links after the call.
        events_added: Kinds of the events appended, in file order.
        warnings: Warning entries (``server._build_warning`` shape).
        next: A follow-up hint (the other side of a supersedes link), if any.
        fact_core: ``{"version", "ids"}`` after a call that passed ``fact_core``
            (``unchanged`` included); ``None`` for any other call (S2 spec §3.1).
    """

    status: str
    decision_id: str
    error: dict | None = None
    lifecycle: str | None = None
    decision_status: str | None = None
    changes: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)
    events_added: list[str] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    next: str | None = None
    fact_core: dict | None = None


def _read_lineage_for_write(pm_path: Path, decision: Decision) -> dict | None:
    """Load an ADR's lineage for rewriting, or ``None`` when it has none.

    Uses the same bounded, symlink-refusing reader as the read path, then the
    write checks of design §2.6.

    Raises:
        LineageWriteRefused: The file cannot be read, or its shape, schema,
            lifecycle or anchor make it unsafe to rewrite.
    """
    raw = _lineage.read_lineage_raw(pm_path, decision.id)
    if not raw.exists:
        return None
    if raw.error:
        reason = f" ({raw.detail})" if raw.detail else ""
        raise LineageWriteRefused(
            _lineage.LINEAGE_UNREADABLE,
            f"{decision.id}: the lineage file cannot be read{reason}; fix it or move it out of "
            f".pm/{_lineage.LINEAGE_DIR} by hand",
        )
    refusal = _lineage.write_refusal(raw.data, decision)
    if refusal is not None:
        raise LineageWriteRefused(*refusal)
    return raw.data


def _counterpart_hints(
    pm_path: Path, decision_id: str, added: Mapping[str, list[str]]
) -> tuple[list[dict], str | None]:
    """Notices and a hint for supersedes links whose other side is not recorded.

    Only this ADR's lineage is ever written; the counterpart's lineage is just
    read (bounded, no lock) to see whether the reverse link exists.
    """
    hints: list[str] = []
    missing: list[str] = []
    for target in added.get("supersedes", []):
        reverse = _lineage.link_targets(_lineage.read_lineage_raw(pm_path, target), "superseded_by")
        if decision_id not in reverse:
            missing.append(target)
            hints.append(
                f"{target}'s lifecycle and superseded_by were not changed. If {decision_id} "
                f"replaces it, call pm_update_decision on {target} with lifecycle=superseded "
                f"and add_links superseded_by=[{decision_id}]."
            )
    for target in added.get("superseded_by", []):
        reverse = _lineage.link_targets(_lineage.read_lineage_raw(pm_path, target), "supersedes")
        if decision_id not in reverse:
            missing.append(target)
            hints.append(
                f"{target} does not list {decision_id} in supersedes. If it replaces "
                f"{decision_id}, call pm_update_decision on {target} with add_links "
                f"supersedes=[{decision_id}]."
            )
    if not missing:
        return [], None
    notices = [
        _lineage.notice(
            "info",
            "decision_lineage_link_asymmetric",
            f"{decision_id}: the reverse link is not recorded on {', '.join(missing)}.",
        )
    ]
    return notices, " ".join(hints)


def change_decision_lineage(
    pm_path: Path, decision_id: str, change: LineageChange
) -> LineageChangeResult:
    """Change one ADR's lineage and project its status (design §5.2, S2 spec §5.2).

    Under the decisions lock and then the ADR's lineage lock: the lineage is
    loaded (or started from the status), the change is validated against the
    current state and applied (:func:`lineage.apply_change`; a fact core call
    is checked against its version there, D5), the result is serialised under
    a size cap and checked in bytes as written (:func:`lineage.size_refusal`:
    notes, evaluations and fact core versions stop short of the cap so
    lifecycle and link changes still fit), the lineage is saved, and
    decisions.yaml is rewritten only when the projected status changed — and
    only that ADR's status (a fact core call never changes it). The ADR
    text is never touched. A failure to save decisions.yaml after the lineage
    was saved leaves the lineage (the source of truth) ahead; it is reported as
    ``decision_status_not_projected`` and repaired by calling again with the
    same lifecycle.

    Args:
        pm_path: The project's ``.pm`` directory.
        decision_id: The ADR id.
        change: What to change.

    Returns:
        The result. Expected failures come back as ``status="error"`` with
        nothing written; that includes a decisions.yaml that cannot be loaded
        (``decisions_yaml_unreadable``, described by a content-free summary).

    Raises:
        PmServerError: A lock timed out, or the projected status is not one of
            the four DecisionStatus values. Nothing is written in these cases.
    """
    if not _lineage.is_decision_id(decision_id):
        return LineageChangeResult(
            status="error",
            decision_id=_lineage.scrub_label(decision_id),
            error=_lineage._error("invalid_decision_id", "decision_id must look like ADR-NNN"),
        )
    problem = _lineage.validate_change(change)
    if problem is not None:
        return LineageChangeResult(status="error", decision_id=decision_id, error=problem)
    with _yaml_transaction(pm_path, "decisions.yaml"):
        try:
            decisions = load_decisions(pm_path)
        except Exception as exc:  # noqa: BLE001 - reported as a content-free summary
            # str(exc) would quote the offending YAML line or pydantic's
            # input_value, which can be a secret (design §4, D11).
            return LineageChangeResult(
                status="error",
                decision_id=decision_id,
                error=_lineage._error(
                    "decisions_yaml_unreadable",
                    f"decisions.yaml could not be read: {_lineage.error_summary(exc)}. Fix the "
                    "file by hand; nothing was changed.",
                ),
            )
        matches = [d for d in decisions if d.id == decision_id]
        if not matches:
            return LineageChangeResult(
                status="error",
                decision_id=decision_id,
                error=_lineage._error(
                    "decision_not_found", f"{decision_id} is not in decisions.yaml"
                ),
            )
        if len(matches) > 1:
            return LineageChangeResult(
                status="error",
                decision_id=decision_id,
                error=_lineage._error(
                    _lineage.DECISION_ID_DUPLICATE,
                    f"decisions.yaml holds {decision_id} {len(matches)} times; give one of them "
                    "another id by hand before changing its lineage",
                ),
            )
        adr = matches[0]
        with _yaml_transaction(pm_path, f"{_LINEAGE_LOCK_PREFIX}{decision_id}"):
            try:
                path = _lineage_write_target(pm_path, decision_id)
                if path.is_symlink():
                    raise LineageWriteRefused(
                        _lineage.LINEAGE_UNREADABLE,
                        f"{decision_id}: the lineage file is a symbolic link; refusing to "
                        "write through it",
                    )
                doc = _read_lineage_for_write(pm_path, adr)
            except LineageWriteRefused as refused:
                return LineageChangeResult(
                    status="error",
                    decision_id=decision_id,
                    error=_lineage._error(refused.code, str(refused)),
                )
            outcome = _lineage.apply_change(
                doc, adr, change, (d.id for d in decisions), _lineage._utc_now()
            )
            if outcome.error is not None:
                return LineageChangeResult(
                    status="error", decision_id=decision_id, error=outcome.error
                )
            result = LineageChangeResult(
                status="updated" if outcome.changed else "unchanged",
                decision_id=decision_id,
                lifecycle=outcome.lifecycle,
                decision_status=_lineage.scrub_label(outcome.new_status),
                changes=outcome.changes,
                links=outcome.links,
                events_added=outcome.events_added,
                warnings=list(outcome.notices),
                fact_core=outcome.fact_core,
            )
            if not outcome.changed or outcome.doc is None:
                return result
            try:
                text = _dump_lineage_capped(outcome.doc, decision_id, _lineage.MAX_LINEAGE_BYTES)
            except (RecursionError, yaml.YAMLError) as exc:
                # The readers' depth check keeps deep files out, so this is the
                # last line; the type alone is reported (design §2.7).
                return LineageChangeResult(
                    status="error",
                    decision_id=decision_id,
                    error=_lineage._error(
                        _lineage.LINEAGE_UNREADABLE,
                        f"{decision_id}: the lineage cannot be written back "
                        f"({_lineage.error_summary(exc)}); nothing was written. Fix the file "
                        f"or move it out of .pm/{_lineage.LINEAGE_DIR} by hand.",
                    ),
                )
            # The bytes as written, so a lineage accepted near the cap still
            # reads back where newlines are CRLF (S2 spec §2.8).
            too_large = _lineage.size_refusal(
                decision_id,
                None if text is None else written_size(text),
                appends=_lineage.appends(change),
            )
            if too_large is not None:
                return LineageChangeResult(status="error", decision_id=decision_id, error=too_large)
            status_changes = outcome.new_status != adr.status
            new_status: DecisionStatus | str = outcome.new_status
            if status_changes:
                try:
                    new_status = DecisionStatus(outcome.new_status)
                except ValueError:
                    pass  # _require_known_status rejects it below
                # Checked before anything is written: _save_decisions does not.
                _require_known_status(adr.model_copy(update={"status": new_status}))
            try:
                _save_yaml(
                    path, outcome.doc, _lineage.lineage_header_name(decision_id), root=pm_path
                )
            except LedgerWriteRefused as exc:
                raise LineageWriteRefused(_lineage.LINEAGE_UNREADABLE, str(exc)) from None
            if status_changes:
                old_status = adr.status
                adr.status = new_status
                try:
                    _save_decisions(pm_path, decisions)
                except OSError:
                    adr.status = old_status
                    dropped = result.changes.pop("decision_status", {})
                    result.decision_status = dropped.get("from", result.decision_status)
                    # apply_change said a prior mismatch was resolved; it was not,
                    # and decision_status_not_projected below says what is left.
                    result.warnings = [
                        warning
                        for warning in result.warnings
                        if warning.get("code") != "decision_status_mismatch_resolved"
                    ]
                    result.warnings.append(
                        _lineage.notice(
                            "warning",
                            "decision_status_not_projected",
                            f"{decision_id}: the lineage was saved, but decisions.yaml could "
                            "not be updated, so its status still shows the old value.",
                            f"Call pm_update_decision on {decision_id} again with the same "
                            "lifecycle to project the status.",
                        )
                    )
    notices, hint = _counterpart_hints(pm_path, decision_id, outcome.added_links)
    result.warnings.extend(notices)
    result.next = hint
    return result


# ─── Lineage-only writers (S2 spec §5.1) ─────────────


@dataclass
class LineageAppendResult:
    """Result of :func:`_append_to_lineage` (S2 spec §5.1).

    Attributes:
        status: ``recorded`` or ``error``.
        decision_id: The ADR id the call named (a redacted label when it is not one).
        error: The error dict when ``status == "error"`` (nothing was written).
        fields: The writer's own response fields (``lineage.AppendOutcome.fields``).
        warnings: Warning entries (``server._build_warning`` shape).
    """

    status: str
    decision_id: str
    error: dict | None = None
    fields: dict = field(default_factory=dict)
    warnings: list[dict] = field(default_factory=list)


def _append_to_lineage(
    pm_path: Path,
    decision_id: str,
    apply: Callable[[dict, Decision, str], _lineage.AppendOutcome],
    *,
    when_missing: str,
    via: str,
    section: str,
) -> LineageAppendResult:
    """Append to one ADR's lineage under its lineage lock alone (S2 spec §5.1).

    The one place a lineage-only writer (an explanation, feedback) takes a
    lock. decisions.yaml is read without its lock, only to find the ADR and
    its anchor: tools never remove an ADR or change its title or date, and its
    status changes only under this same lineage lock (S2 spec §5.1). The
    decisions lock is never taken, so a call finishes while another writer
    holds it, and decisions.yaml is never written. Under the lineage lock the
    file is read with the S1 writer's refusals (a symlinked directory or file,
    size, nesting, shape, schema, lifecycle, anchor), ``apply`` checks and
    builds the new document, and the result is serialised under a cap and
    checked in bytes as written against MAX_APPEND_BYTES (S2 spec §2.8)
    before it is saved.

    Args:
        pm_path: The project's ``.pm`` directory.
        decision_id: The ADR id.
        apply: The writer's pure step, ``apply(doc, adr, now)``; it never
            changes ``doc`` in place.
        when_missing: ``refuse`` (an explanation needs a fact core, so a
            missing lineage is ``decision_fact_core_missing``) or ``start``
            (a lineage is started from the ADR's status first).
        via: The tool named on a started lineage's event.
        section: The section appended to, as size refusals name it.

    Returns:
        The result. Expected failures come back as ``status="error"`` with
        nothing written.

    Raises:
        PmServerError: The lineage lock timed out, or is taken while this
            thread holds a lineage lock. Nothing is written.
        LineageWriteRefused: Saving was refused at the file (a link swapped in).
    """

    def failed(error: dict) -> LineageAppendResult:
        return LineageAppendResult(status="error", decision_id=decision_id, error=error)

    if not _lineage.is_decision_id(decision_id):
        return LineageAppendResult(
            status="error",
            decision_id=_lineage.scrub_label(decision_id),
            error=_lineage._error("invalid_decision_id", "decision_id must look like ADR-NNN"),
        )
    try:
        decisions = load_decisions(pm_path)
    except Exception as exc:  # noqa: BLE001 - reported as a content-free summary
        # str(exc) could quote a secret from decisions.yaml (design §4, D11).
        return failed(
            _lineage._error(
                "decisions_yaml_unreadable",
                f"decisions.yaml could not be read: {_lineage.error_summary(exc)}. Fix the file "
                "by hand; nothing was changed.",
            )
        )
    matches = [d for d in decisions if d.id == decision_id]
    if not matches:
        return failed(
            _lineage._error("decision_not_found", f"{decision_id} is not in decisions.yaml")
        )
    if len(matches) > 1:
        return failed(
            _lineage._error(
                _lineage.DECISION_ID_DUPLICATE,
                f"decisions.yaml holds {decision_id} {len(matches)} times; give one of them "
                "another id by hand before changing its lineage",
            )
        )
    adr = matches[0]
    with _yaml_transaction(pm_path, f"{_LINEAGE_LOCK_PREFIX}{decision_id}"):
        try:
            path = _lineage_write_target(pm_path, decision_id)
            if path.is_symlink():
                raise LineageWriteRefused(
                    _lineage.LINEAGE_UNREADABLE,
                    f"{decision_id}: the lineage file is a symbolic link; refusing to write "
                    "through it",
                )
            doc = _read_lineage_for_write(pm_path, adr)
        except LineageWriteRefused as refused:
            return failed(_lineage._error(refused.code, str(refused)))
        warnings: list[dict] = []
        now = _lineage._utc_now()
        if doc is None:
            if when_missing == "refuse":
                return failed(_lineage.fact_core_missing(decision_id))
            doc = _lineage.started_doc(adr, now, via=via)
            if doc is None:
                return failed(
                    _lineage._error(
                        "decision_status_unknown",
                        f"{decision_id}: its status is not one pmlens knows, so a lineage "
                        "cannot be started from it; nothing was written.",
                    )
                )
            warnings.append(
                _lineage.notice(
                    "info",
                    _lineage.LINEAGE_STARTED,
                    f"{decision_id} had no lineage; one was started from its status. When it "
                    "was recorded and who decided it are not recorded.",
                )
            )
        outcome = apply(doc, adr, now)
        if outcome.error is not None:
            return failed(outcome.error)
        new_doc = outcome.doc
        if new_doc is None:
            raise PmServerError(f"{decision_id}: the lineage writer built no document")
        try:
            text = _dump_lineage_capped(new_doc, decision_id, _lineage.MAX_LINEAGE_BYTES)
        except (RecursionError, yaml.YAMLError) as exc:
            # The type alone is reported, as change_decision_lineage does.
            return failed(
                _lineage._error(
                    _lineage.LINEAGE_UNREADABLE,
                    f"{decision_id}: the lineage cannot be written back "
                    f"({_lineage.error_summary(exc)}); nothing was written. Fix the file or "
                    f"move it out of .pm/{_lineage.LINEAGE_DIR} by hand.",
                )
            )
        too_large = _lineage.size_refusal(
            decision_id,
            None if text is None else written_size(text),
            appends=True,
            section=section,
        )
        if too_large is not None:
            return failed(too_large)
        try:
            _save_yaml(path, new_doc, _lineage.lineage_header_name(decision_id), root=pm_path)
        except LedgerWriteRefused as exc:
            raise LineageWriteRefused(_lineage.LINEAGE_UNREADABLE, str(exc)) from None
    return LineageAppendResult(
        status="recorded",
        decision_id=decision_id,
        fields=dict(outcome.fields),
        warnings=warnings + list(outcome.notices),
    )


def record_lineage_explanation(
    pm_path: Path,
    decision_id: str,
    *,
    fact_core_version: object,
    paragraphs: object,
    question: object = None,
) -> LineageAppendResult:
    """Save an explanation of an ADR written from its current fact core (S2 spec §3.2).

    The arguments are checked by their shape first, before any file is read
    (step 1): the id, a version of 1 or more and the paragraphs' and
    question's shapes. Then :func:`_append_to_lineage` takes the ADR's
    lineage lock alone and :func:`lineage.add_explanation_doc` checks the
    version and the coverage (D4) against the lineage as it is under the lock.
    The lifecycle, the status and decisions.yaml never change.

    Args:
        pm_path: The project's ``.pm`` directory.
        decision_id: The ADR id.
        fact_core_version: The fact core version the explanation was written from.
        paragraphs: ``[{fact_ids, text}]``.
        question: ``{question_kind, fact_ids, text}``, or ``None``.

    Returns:
        The result; ``fields`` holds the explanation's id, its version,
        ``fact_ids_present``, ``accuracy`` (always unconfirmed) and the
        number of paragraphs.
    """
    problem = _lineage.explanation_call_error(decision_id, fact_core_version, paragraphs, question)
    if problem is not None:
        if not _lineage.is_decision_id(decision_id):
            decision_id = _lineage.scrub_label(decision_id)
        return LineageAppendResult(status="error", decision_id=decision_id, error=problem)

    def apply(doc: dict, adr: Decision, now: str) -> _lineage.AppendOutcome:
        return _lineage.add_explanation_doc(
            doc,
            adr,
            now,
            fact_core_version=fact_core_version,
            paragraphs=paragraphs,
            question=question,
        )

    return _append_to_lineage(
        pm_path,
        decision_id,
        apply,
        when_missing="refuse",
        via=_lineage.EXPLANATION_VIA,
        section="explanations",
    )


def record_lineage_feedback(
    pm_path: Path,
    decision_id: str,
    *,
    feedback_kind: object,
    text: object,
    explanation_id: object = None,
    fact_ids: object = None,
    respondent_scope: object = "unknown",
) -> LineageAppendResult:
    """Record what the user said about an ADR (S2 spec §3.4).

    The arguments are checked by their shape first, before any file is read
    (:func:`lineage.feedback_call_error`, the check the tool also runs before
    the project is resolved). Then :func:`_append_to_lineage` takes the ADR's
    lineage lock alone, starts a lineage from the ADR's status when it has
    none (``decision_lineage_started``), and :func:`lineage.add_feedback_doc`
    checks the reply against the lineage as it is under the lock and numbers
    it. The lifecycle, the status and decisions.yaml never change, approve
    and reject included.

    Args:
        pm_path: The project's ``.pm`` directory.
        decision_id: The ADR id.
        feedback_kind: One of the eight feedback kinds.
        text: The user's words.
        explanation_id: The explanation replied to (required for check_answer).
        fact_ids: Facts of the current version the reply is about.
        respondent_scope: can_judge, cannot_judge or unknown, as declared.

    Returns:
        The result; ``fields`` holds the feedback id, its kind, the fact core
        version it was recorded against, the declared scope, the review label
        derived from it and the ``next`` step.
    """
    problem = _lineage.feedback_call_error(
        decision_id, feedback_kind, text, explanation_id, fact_ids, respondent_scope
    )
    if problem is not None:
        if not _lineage.is_decision_id(decision_id):
            decision_id = _lineage.scrub_label(decision_id)
        return LineageAppendResult(status="error", decision_id=decision_id, error=problem)

    def apply(doc: dict, adr: Decision, now: str) -> _lineage.AppendOutcome:
        return _lineage.add_feedback_doc(
            doc,
            adr,
            now,
            feedback_kind=feedback_kind,
            text=text,
            explanation_id=explanation_id,
            fact_ids=fact_ids,
            respondent_scope=respondent_scope,
        )

    return _append_to_lineage(
        pm_path,
        decision_id,
        apply,
        when_missing="start",
        via=_lineage.FEEDBACK_VIA,
        section="feedback",
    )


# ─── Decision posture (S2 spec §2.10, §3.8) ──────────


@dataclass
class PostureChangeResult:
    """Result of :func:`change_decision_posture`.

    Attributes:
        status: ``updated`` (the posture changed and the history gained an
            entry), ``unchanged`` (it already had that value), ``not_changed``
            (``only_if_unset`` and a posture other than unset is set) or
            ``error``.
        decision_posture: The posture afterwards: the value set, or the
            stored one for ``unchanged`` / ``not_changed``, labelled as
            :func:`policy.posture_label` does (redacted when it is not a known
            value, ``None`` when it is not a string).
        previous: For ``updated``, the posture before, labelled the same way
            (what the history entry records as ``from``); otherwise ``None``.
        history_total: The history entries afterwards, counted as pm_status
            counts them.
        warnings: Notices (``_build_warning`` shape): ``decision_posture_changed``
            for an update, ``decision_policy_secrets_redacted`` when the
            saved text needed redaction.
        error: For ``error``, the error dict; nothing was written.
    """

    status: str
    decision_posture: str | None = None
    previous: str | None = None
    history_total: int = 0
    warnings: list[dict] = field(default_factory=list)
    error: dict | None = None


def _is_global_pm_dir(pm_path: Path) -> bool:
    """Whether ``pm_path`` is the global ``~/.pm`` (registry, memory), not a project's.

    An explicit ``project_path`` or ``PM_PROJECT_PATH`` of the home directory
    resolves to it, since the resolver only asks for a ``.pm`` directory there.
    Both the module's ``GLOBAL_PM_DIR`` and the current ``$HOME`` are checked.
    Comparing resolved paths alone misses another spelling of the same
    directory (a case variant on a case-insensitive file system keeps its
    case through ``resolve()``), so existing paths are also compared as files
    (``os.path.samefile``: device and inode).
    """
    try:
        target = pm_path.resolve()
        candidates = {GLOBAL_PM_DIR.resolve(), (Path.home() / PM_DIR).resolve()}
    except (OSError, RuntimeError):
        return False
    if target in candidates:
        return True
    for candidate in candidates:
        try:
            if os.path.samefile(target, candidate):
                return True
        except OSError:
            # A path that does not exist is no other name for the global .pm.
            continue
    return False


def change_decision_posture(
    pm_path: Path, to: str, reason: str, via: str, *, only_if_unset: bool = False
) -> PostureChangeResult:
    """Change the project's decision posture (S2 spec §3.8, §5.3).

    Takes the ``decision_policy`` lock and no other, and does everything
    inside it: the bounded read of decision_policy.yaml
    (:func:`policy.read_policy_raw`), the writer's refusals (unreadable file,
    a history that is not a list, unknown schema), ``unchanged`` when the
    posture already has the value (no history entry), ``not_changed`` for
    ``only_if_unset`` when a posture other than unset is set (pm_init sets a
    new project's posture only then; deciding on a value read outside the
    lock could overwrite one set meanwhile), the refusal of a value safe_dump
    would change (:func:`policy.unwritable_value_refusal`), then the reason's redaction, the
    appended history entry, the serialisation under MAX_POLICY_BYTES counted
    in bytes as written (:func:`written_size`) and the atomic write. Every
    key the file holds besides the posture and the history is written back
    as loaded; the loaded document is not modified.

    ``reason`` is not checked here: the change tool requires one before
    calling, and pm_init passes an empty one (the server must not invent a
    reason).

    Args:
        pm_path: The project's ``.pm`` directory.
        to: bold, cautious or unset.
        reason: The user's reason, saved after redaction.
        via: The tool that asked for the change (``pm_init`` or
            ``pm_update_decision_posture``).
        only_if_unset: Change only a posture that is unset (no file included).

    Returns:
        The result; an expected failure is ``status="error"`` with nothing
        written.

    Raises:
        ProjectNotFoundError: ``pm_path`` is the global ``~/.pm``, not a
            project's; nothing is written and no lock is taken (S2 spec §6.3:
            decision_policy.yaml is written only to a project's ``.pm``).
        PmServerError: The lock timed out.
        LedgerWriteRefused: ``.pm/.locks`` or decision_policy.yaml is a link
            (or not what it should be). Nothing is written.
    """
    if _is_global_pm_dir(pm_path):
        # The resolver takes any directory holding a .pm for an explicit
        # project_path or PM_PROJECT_PATH, so $HOME reaches here; pm_cleanup
        # does not look for this file in ~/.pm (S2 spec §6.3).
        raise ProjectNotFoundError(
            "The home directory's .pm holds pmlens's global data, not a project; the "
            "decision posture was not changed. Pass the project's directory as "
            "project_path."
        )
    if to not in _policy.POSTURES:
        return PostureChangeResult(
            status="error",
            error=_lineage._error(
                _policy.INVALID_POSTURE,
                f"decision_posture must be one of {', '.join(_policy.POSTURES)}",
            ),
        )
    with _yaml_transaction(pm_path, _policy.POLICY_FILE):
        raw = _policy.read_policy_raw(pm_path)
        refusal = _policy.posture_write_refusal(raw)
        if refusal is not None:
            return PostureChangeResult(status="error", error=refusal)
        doc = raw.data
        stored = _policy.stored_posture(doc)
        if isinstance(stored, str) and stored == to:
            return PostureChangeResult(
                status="unchanged", decision_posture=to, history_total=_policy.history_count(doc)
            )
        previous, label_hits = _policy.posture_label(stored)
        if only_if_unset and not (isinstance(stored, str) and stored == _policy.UNSET):
            return PostureChangeResult(
                status="not_changed",
                decision_posture=previous,
                history_total=_policy.history_count(doc),
            )
        unwritable = _policy.unwritable_value_refusal(doc)
        if unwritable is not None:
            return PostureChangeResult(status="error", error=unwritable)
        scrubbed, reason_hits = _lineage.scrub_text(reason)
        entry = _policy.history_entry(_lineage._utc_now(), previous, to, scrubbed, via)
        new_doc = _policy.posture_changed_doc(doc, to, entry)
        try:
            text = _dump_yaml_capped(new_doc, _policy.POLICY_FILE, _policy.MAX_POLICY_BYTES)
        except (RecursionError, yaml.YAMLError) as exc:
            # The reader's depth check keeps deep files out; the type alone
            # is reported, never the text.
            return PostureChangeResult(
                status="error",
                error=_lineage._error(
                    _policy.POLICY_UNREADABLE,
                    "decision_policy.yaml cannot be written back "
                    f"({_lineage.error_summary(exc)}); nothing was written. Fix it by hand or "
                    "move it out of .pm, then try again.",
                ),
            )
        if text is None:
            return PostureChangeResult(
                status="error",
                error=_lineage._error(
                    _policy.POLICY_TOO_LARGE,
                    f"decision_policy.yaml would exceed {_policy.MAX_POLICY_BYTES} bytes; "
                    "nothing was written.",
                    remediation=(
                        "Shorten the reason. If the history is full, move older entries out of "
                        ".pm/decision_policy.yaml by hand (keep the latest one); pmlens never "
                        "drops them itself. A value the file repeats through YAML aliases "
                        "(&name, *name) is written out in full at every repeat; replace such "
                        "repeats by hand."
                    ),
                ),
            )
        _save_yaml(pm_path / _policy.POLICY_FILE, new_doc, _policy.POLICY_FILE, root=pm_path)
    warnings = [_policy.posture_changed_notice(previous, to)]
    if label_hits + reason_hits:
        warnings.append(_policy.secrets_notice(label_hits + reason_hits))
    return PostureChangeResult(
        status="updated",
        decision_posture=to,
        previous=previous,
        history_total=_policy.history_count(new_doc),
        warnings=warnings,
    )


# ─── Milestones ──────────────────────────────────────


def load_milestones(pm_path: Path) -> list[Milestone]:
    """Load milestones from milestones.yaml."""
    data = _load_yaml(pm_path / "milestones.yaml", root=pm_path)
    if data is None or not isinstance(data, dict) or "milestones" not in data:
        return []
    return build_records(Milestone, data["milestones"], "milestones.yaml", "milestones")


def _save_milestones(pm_path: Path, milestones: list[Milestone]) -> None:
    """Save milestones to milestones.yaml."""
    _save_yaml(
        pm_path / "milestones.yaml",
        {"milestones": [_model_dump(m) for m in milestones]},
        "milestones.yaml",
        root=pm_path,
    )


def add_milestone(pm_path: Path, milestone: Milestone) -> Milestone:
    """Append a new milestone and save."""
    with _yaml_transaction(pm_path, "milestones.yaml"):
        milestones = load_milestones(pm_path)
        milestones.append(milestone)
        _save_milestones(pm_path, milestones)
    return milestone


# ─── Risks ───────────────────────────────────────────


def load_risks(pm_path: Path) -> list[Risk]:
    """Load risks from risks.yaml."""
    data = _load_yaml(pm_path / "risks.yaml", root=pm_path)
    if data is None or not isinstance(data, dict) or "risks" not in data:
        return []
    return build_records(Risk, data["risks"], "risks.yaml", "risks")


def _save_risks(pm_path: Path, risks: list[Risk]) -> None:
    """Save risks to risks.yaml."""
    _save_yaml(
        pm_path / "risks.yaml",
        {"risks": [_model_dump(r) for r in risks]},
        "risks.yaml",
        root=pm_path,
    )


def add_risk(pm_path: Path, risk: Risk) -> Risk:
    """Append a new risk and save."""
    with _yaml_transaction(pm_path, "risks.yaml"):
        risks = load_risks(pm_path)
        risks.append(risk)
        _save_risks(pm_path, risks)
    return risk


def next_risk_number(pm_path: Path) -> int:
    """Return the next available risk number."""
    risks = load_risks(pm_path)
    if not risks:
        return 1
    return _next_number_from_ids(r.id for r in risks)


# ─── Knowledge Records ──────────────────────────────


def load_knowledge(pm_path: Path) -> list[KnowledgeRecord]:
    """Load all knowledge records from knowledge.yaml."""
    data = _load_yaml(pm_path / "knowledge.yaml", root=pm_path)
    if data is None or not isinstance(data, dict) or "knowledge" not in data:
        return []
    return build_records(KnowledgeRecord, data["knowledge"], "knowledge.yaml", "knowledge")


def _save_knowledge(pm_path: Path, records: list[KnowledgeRecord]) -> None:
    """Save all knowledge records to knowledge.yaml (other top-level keys are kept)."""
    path = pm_path / "knowledge.yaml"
    _save_yaml(
        path,
        _with_sibling_keys(path, "knowledge", [_model_dump(r) for r in records], root=pm_path),
        "knowledge.yaml",
        root=pm_path,
    )


def add_knowledge(pm_path: Path, record: KnowledgeRecord) -> KnowledgeRecord:
    """Append a new knowledge record and save."""
    with _yaml_transaction(pm_path, "knowledge.yaml"):
        records = load_knowledge(pm_path)
        _reject_duplicate_id((r.id for r in records), record.id, "knowledge.yaml")
        records.append(record)
        _save_knowledge(pm_path, records)
    return record


def add_knowledge_with_next_id(
    pm_path: Path, build: Callable[[int], KnowledgeRecord]
) -> KnowledgeRecord:
    """Number and append a knowledge record inside ONE transaction (PMSERV-219).

    ``build`` runs under the lock — see :func:`add_task_with_next_id`.
    """
    with _yaml_transaction(pm_path, "knowledge.yaml"):
        records = load_knowledge(pm_path)
        record = build(_next_number_from_ids(r.id for r in records))
        _reject_duplicate_id((r.id for r in records), record.id, "knowledge.yaml")
        records.append(record)
        _save_knowledge(pm_path, records)
    return record


def update_knowledge(pm_path: Path, record_id: str, **updates) -> KnowledgeRecord:
    """Update fields on an existing knowledge record by ID."""
    with _yaml_transaction(pm_path, "knowledge.yaml"):
        records = load_knowledge(pm_path)
        for rec in records:
            if rec.id == record_id:
                for key, value in updates.items():
                    if value is not None and hasattr(rec, key):
                        setattr(rec, key, value)
                rec.updated = _dt.date.today()
                _save_knowledge(pm_path, records)
                return rec
    raise KnowledgeNotFoundError(f"Knowledge record {record_id} not found")


def next_knowledge_number(pm_path: Path) -> int:
    """Return the next available knowledge record number (read-only preview, no lock)."""
    return _next_number_from_ids(r.id for r in load_knowledge(pm_path))


# ─── Daily Log ───────────────────────────────────────


def load_daily_log(pm_path: Path, log_date: _dt.date | None = None) -> DailyLog:
    """Load a daily log for the given date (default: today)."""
    log_date = log_date or _dt.date.today()
    log_file = pm_path / "daily" / f"{log_date.isoformat()}.yaml"
    data = _load_yaml(log_file, root=pm_path)
    if data is None:
        return DailyLog(date=log_date)
    return build_record(DailyLog, data, f"daily/{log_file.name}")


def add_daily_log(
    pm_path: Path, entry: DailyLogEntry, log_date: _dt.date | None = None
) -> DailyLog:
    """Append an entry to today's daily log."""
    log_date = log_date or _dt.date.today()
    log_file = pm_path / "daily" / f"{log_date.isoformat()}.yaml"

    with _yaml_transaction(pm_path, f"daily-{log_date.isoformat()}"):
        log = load_daily_log(pm_path, log_date)
        log.entries.append(entry)
        _save_yaml(log_file, _model_dump(log), f"daily/{log_date.isoformat()}.yaml", root=pm_path)
    return log


# ─── Registry ────────────────────────────────────────


def load_registry(registry_dir: Path | None = None) -> Registry:
    """Load the global registry. Creates empty Registry if not found."""
    registry_dir = registry_dir or GLOBAL_PM_DIR
    data = _load_yaml(registry_dir / "registry.yaml")
    if data is None:
        return Registry()
    return build_record(Registry, data, "registry.yaml")


def _save_registry(registry: Registry, registry_dir: Path | None = None) -> None:
    """Save the global registry."""
    registry_dir = registry_dir or GLOBAL_PM_DIR
    registry_dir.mkdir(parents=True, exist_ok=True)
    _save_yaml(registry_dir / "registry.yaml", _model_dump(registry), "registry.yaml")


def register_project(project_path: Path, name: str, registry_dir: Path | None = None) -> Registry:
    """Register a project in the global registry. Idempotent."""
    base_dir = registry_dir or GLOBAL_PM_DIR
    base_dir.mkdir(parents=True, exist_ok=True)
    with _yaml_transaction(base_dir, "registry"):
        registry = load_registry(registry_dir)
        resolved = str(project_path.resolve())
        if any(p.path == resolved for p in registry.projects):
            return registry
        registry.projects.append(RegistryEntry(path=resolved, name=name))
        _save_registry(registry, registry_dir)
    return registry


def unregister_project(project_path: Path, registry_dir: Path | None = None) -> Registry:
    """Remove a project from the global registry."""
    base_dir = registry_dir or GLOBAL_PM_DIR
    base_dir.mkdir(parents=True, exist_ok=True)
    with _yaml_transaction(base_dir, "registry"):
        registry = load_registry(registry_dir)
        resolved = str(project_path.resolve())
        registry.projects = [p for p in registry.projects if p.path != resolved]
        _save_registry(registry, registry_dir)
    return registry


# ─── Init helpers ────────────────────────────────────


def init_pm_directory(project_path: Path) -> Path:
    """Create the .pm/ directory structure. Returns the pm_path."""
    pm_path = project_path / PM_DIR
    pm_path.mkdir(exist_ok=True)
    (pm_path / "daily").mkdir(exist_ok=True)
    return pm_path


def ensure_pm_gitignore(pm_path: Path) -> bool:
    """Create ``.pm/.gitignore`` unless an entry of that name exists.

    Create-only, like the ``.gitignore`` in ``.locks``: an existing file is
    the user's and is never rewritten, and a symlink at the name (a repository
    can ship one, dangling or not) is not written through.

    Returns:
        True if the file was created, False if the name was already taken.

    Raises:
        FileRefusedError: ``pm_path`` could not be opened as a directory.
        OSError: The file could not be created.
    """
    data = _PM_GITIGNORE_TEXT.encode("utf-8")
    if _no_dir_fd():  # pragma: no cover - Windows: lstat check, not atomic
        if os.path.lexists(pm_path / PM_GITIGNORE):
            return False
        write_file_below(pm_path, (PM_GITIGNORE,), data, refuse_link=True)
        return True
    fd = open_dir_below(pm_path, ())
    try:
        return create_file_in_dir(fd, PM_GITIGNORE, data)
    finally:
        os.close(fd)


# The databases pmlens keeps in .pm. One of them existing is what makes a
# missing .pm/.gitignore worth reporting.
_PM_DATABASES = ("memory.db", "drafts.db", "x_drafts.db")


def _pm_gitignore_remediation() -> str:
    """The lines to put in ``.pm/.gitignore``, for a reader who writes it by hand."""
    return "Create .pm/.gitignore with these lines:\n" + "\n".join(PM_GITIGNORE_ENTRIES)


# Lines of a project's own .gitignore that keep all of .pm out of git.
_WHOLE_PM_IGNORES = frozenset(
    {".pm", ".pm/", "/.pm", "/.pm/", ".pm/*", "/.pm/*", ".pm/**", "/.pm/**", "**/.pm", "**/.pm/"}
)
# A project's .gitignore is a few lines; a larger one is not read for a hint.
_ROOT_GITIGNORE_LIMIT = 256 * 1024
# With either of these set, git works on a repository and a work tree that no
# ``.git`` entry near the project shows.
_GIT_DIR_ENV = "GIT_DIR"
_GIT_WORK_TREE_ENV = "GIT_WORK_TREE"


def _git_could_stage_pm(pm_path: Path) -> bool:
    """Whether ``git add`` could stage files of this .pm, as far as lstat and one bounded read tell.

    False in two cases only: the project is in no git work tree (no ``.git``
    entry at the project root or above it), or the project's own
    ``.gitignore`` ignores all of ``.pm`` and no later line re-includes
    anything. The lines are read the way git reads them: a line ends at LF,
    one CR before it is dropped, only trailing spaces are trimmed, and any
    later ``!`` line counts as a re-include, whatever it names.

    The read path runs no git, so what it can see but not judge counts as
    True and the notice is shown: a ``.pm`` that is a link (its files live in
    another directory, possibly another repository), a ``.pm`` that is a
    repository of its own (a ``.git`` entry inside it), ``GIT_DIR`` or
    ``GIT_WORK_TREE`` in the environment (git then works on a repository and
    a work tree no ``.git`` entry shows), an ignore file that cannot be read,
    and patterns this function does not know.

    Two cases cannot be seen at all. A repository elsewhere whose
    ``core.worktree`` or ``--git-dir`` alias points here leaves no trace near
    the project. And a database that was committed before ``.pm`` was ignored
    stays tracked: ``git add`` keeps staging it whatever ``.gitignore`` says
    (``git rm --cached`` ends that), with or without a ``.pm/.gitignore``.
    """
    if pm_path.is_symlink() or os.path.lexists(pm_path / ".git"):
        return True
    if os.environ.get(_GIT_DIR_ENV) or os.environ.get(_GIT_WORK_TREE_ENV):
        return True
    root = pm_path.parent
    if not any(os.path.lexists(directory / ".git") for directory in (root, *root.parents)):
        return False
    text = _lineage.read_bounded_text(root / ".gitignore", _ROOT_GITIGNORE_LIMIT)
    if text is None:
        return True
    ignored = False
    for line in text.split("\n"):
        pattern = line.removesuffix("\r").rstrip(" ")
        if pattern in _WHOLE_PM_IGNORES:
            ignored = True
        elif pattern.startswith("!"):
            ignored = False
    return not ignored


def pm_gitignore_missing_warning(pm_path: Path) -> dict | None:
    """A ``warnings[]`` info entry when git could stage a database of this .pm, or None.

    Shown when .pm holds a database and no ``.gitignore`` of its own, unless
    the project is outside git or its own ``.gitignore`` ignores all of .pm
    (:func:`_git_could_stage_pm`): a notice that repeats on every status read
    has to be one the reader can act on. It is also shown in Lens, which
    cannot write, so the remediation gives the lines to put in the file and
    names no tool.
    """
    if os.path.lexists(pm_path / PM_GITIGNORE):
        return None
    if not any(os.path.lexists(pm_path / name) for name in _PM_DATABASES):
        return None
    if not _git_could_stage_pm(pm_path):
        return None
    return {
        "level": "info",
        "code": "pm_gitignore_missing",
        "message": (
            ".pm has no .gitignore, so `git add` can stage pmlens's SQLite databases: "
            "the memory database and, once drafts exist, the draft database, which holds "
            "text before redaction. A repository that ignores .pm entirely can disregard this."
        ),
        "remediation": (
            _pm_gitignore_remediation()
            + "\nLeave out memory.db* to track the memory database in git."
        ),
    }


def pm_gitignore_not_created_warning() -> dict:
    """The ``warnings[]`` entry for an init that could not write ``.pm/.gitignore``."""
    return {
        "level": "warning",
        "code": "pm_gitignore_not_created",
        "message": (
            "pmlens could not create .pm/.gitignore, so `git add` can stage its SQLite "
            "databases, including the draft database, which holds text before redaction."
        ),
        "remediation": _pm_gitignore_remediation(),
    }


# ─── Workflows ──────────────────────────────────────

BUILTIN_TEMPLATES_DIR = Path(__file__).parent / "templates" / "workflows"


def get_builtin_templates_dir_status() -> dict:
    """Return sanity-check info for ``BUILTIN_TEMPLATES_DIR`` (PMSERV-068).

    Captures the stale-module-cache pattern documented in the 2026-05-08
    incident: ``BUILTIN_TEMPLATES_DIR`` is resolved relative to ``__file__``
    at module-import time. If the wheel is later uninstalled in the same
    Python env (typically by ``pip install -e .``), the path remains in
    memory but no longer exists on disk, and ``list_workflow_templates``
    silently returns zero built-ins. Surfacing this state lets callers
    flag the MCP server for a restart instead of misreading the empty
    list as "no templates available".
    """
    path = BUILTIN_TEMPLATES_DIR
    exists = path.is_dir()
    template_count = 0
    if exists:
        try:
            template_count = sum(1 for _ in path.glob("*.yaml"))
        except OSError:
            template_count = -1
    return {
        "path": str(path),
        "exists": exists,
        "template_count": template_count,
        "stale": not exists,
    }


def load_workflows(pm_path: Path) -> list[Workflow]:
    """Load all workflows from workflows.yaml."""
    data = _load_yaml(pm_path / "workflows.yaml", root=pm_path)
    if data is None or not isinstance(data, dict) or "workflows" not in data:
        return []
    return build_records(Workflow, data["workflows"], "workflows.yaml", "workflows")


def _save_workflows(pm_path: Path, workflows: list[Workflow]) -> None:
    """Save all workflows to workflows.yaml."""
    _save_yaml(
        pm_path / "workflows.yaml",
        {"workflows": [_model_dump(w) for w in workflows]},
        "workflows.yaml",
        root=pm_path,
    )


def add_workflow(pm_path: Path, workflow: Workflow) -> Workflow:
    """Append a new workflow and save."""
    with _yaml_transaction(pm_path, "workflows.yaml"):
        workflows = load_workflows(pm_path)
        _reject_duplicate_id((w.id for w in workflows), workflow.id, "workflows.yaml")
        workflows.append(workflow)
        _save_workflows(pm_path, workflows)
    return workflow


def add_workflow_with_next_id(pm_path: Path, build: Callable[[int], Workflow]) -> Workflow:
    """Number and append a workflow inside ONE workflows.yaml transaction (PMSERV-219).

    ``build`` runs under the lock — see :func:`add_task_with_next_id`.
    """
    with _yaml_transaction(pm_path, "workflows.yaml"):
        workflows = load_workflows(pm_path)
        workflow = build(_next_number_from_ids(w.id for w in workflows))
        _reject_duplicate_id((w.id for w in workflows), workflow.id, "workflows.yaml")
        workflows.append(workflow)
        _save_workflows(pm_path, workflows)
    return workflow


def update_workflow(pm_path: Path, workflow_id: str, **updates) -> Workflow:
    """Update fields on an existing workflow by ID."""
    with _yaml_transaction(pm_path, "workflows.yaml"):
        workflows = load_workflows(pm_path)
        for wf in workflows:
            if wf.id == workflow_id:
                for key, value in updates.items():
                    if value is not None and hasattr(wf, key):
                        setattr(wf, key, value)
                wf.updated = _dt.date.today()
                _save_workflows(pm_path, workflows)
                return wf
    raise WorkflowNotFoundError(f"Workflow {workflow_id} not found")


def next_workflow_number(pm_path: Path) -> int:
    """Return the next available workflow number (read-only preview, no lock)."""
    return _next_number_from_ids(w.id for w in load_workflows(pm_path))


# A workflow template is named by its file stem. The name is joined into a
# path, so it may not carry a path (PMSERV-271): "/abs/creds" or "../x" read
# any *.yaml on disk and returned its text. Only path separators and NUL are
# refused (plus ':' on Windows, where "C:x" names a drive); every other name
# that loaded before still does, and ".yaml" is appended, so even ".." names
# the file "...yaml" in the directory.
_TEMPLATE_NAME_FORBIDDEN = tuple(
    {"/", "\x00", os.sep, *(os.altsep or ""), *((":",) if os.name == "nt" else ())}
)


def _plain_template_name(name: object) -> bool:
    """Whether ``name`` names a file in a template directory and nothing else."""
    return (
        isinstance(name, str)
        and name != ""
        and not any(c in name for c in _TEMPLATE_NAME_FORBIDDEN)
    )


def _template_name_of(file: Path) -> str:
    """The template name of a file that ``glob("*.yaml")`` returned.

    Not ``Path.stem``: for a name that starts with dots, such as "...yaml" (the
    template ".."), Python 3.14 reports no suffix and returns the whole file
    name, where 3.13 returned "..". The name has to be the one that, with
    ".yaml" appended, is the listed file again, on every Python version.
    """
    return file.name[: -len(".yaml")]


# A template file larger than this is not a template.
_TEMPLATE_MAX_BYTES = 1024 * 1024


def _custom_templates_dir(pm_path: Path) -> Path | None:
    """``.pm/workflow_templates``, or None when the project has none.

    A symlinked directory would make every file in its target count as inside
    it (PMSERV-271), so it is refused, as is one outside the project.

    Raises:
        LedgerReadError: The directory exists but is a symlink, not a
            directory, or outside the project.
    """
    directory = pm_path / "workflow_templates"
    try:
        if not directory.is_symlink() and not directory.is_dir():
            return None  # absent, or a stray file of that name (ignored, as before)
        usable = not directory.is_symlink() and directory.resolve().is_relative_to(
            pm_path.resolve()
        )
    except OSError:
        usable = False
    if not usable:
        summary = (
            "a symlink or outside the project, so its templates are not read; replace it "
            "with a directory"
        )
        raise LedgerReadError(f"workflow_templates is {summary}", summary)
    return directory


def _read_template(directory: Path, name: str, file: str) -> dict | list | None:
    """Parse ``directory/{name}.yaml``, or None when there is no such file.

    Raises:
        LedgerReadError: As :func:`_read_contained_yaml`.
    """
    return _read_contained_yaml(
        directory, f"{name}.yaml", file, _TEMPLATE_MAX_BYTES, symlink_note="it is not read"
    )


def load_workflow_template(name: str, pm_path: Path | None = None) -> WorkflowTemplate:
    """Load a workflow template by name.

    Resolution order:
    1. Custom: .pm/workflow_templates/{name}.yaml
    2. Built-in: templates/workflows/{name}.yaml

    Raises:
        PmServerError: The name is not a plain template name, or no template
            has it.
    """
    if not _plain_template_name(name):
        raise PmServerError(
            "A workflow template name is a file name without a path separator or NUL "
            "(no path); see pm_workflow_templates"
        )
    # Custom template
    custom_dir = _custom_templates_dir(pm_path) if pm_path else None
    if custom_dir is not None:
        file = f"workflow_templates/{name}.yaml"
        data = _read_template(custom_dir, name, file)
        if data:
            return _parse_workflow_template(data, file)

    # Built-in template: package data, not a file a repository supplies, read
    # as installed (an installer may lay it down as a symlink into a cache).
    builtin_path = BUILTIN_TEMPLATES_DIR / f"{name}.yaml"
    data = _load_yaml(builtin_path)
    if data:
        return _parse_workflow_template(data, builtin_path.name)

    raise PmServerError(f"Workflow template '{name}' not found")


def list_workflow_templates(pm_path: Path | None = None) -> list[dict]:
    """List all available workflow templates (built-in + custom)."""
    templates: list[dict] = []
    seen: set[str] = set()

    # Custom templates (higher priority, listed first). Read the way
    # load_workflow_template reads them, so the list offers only templates
    # pm_workflow_start can load.
    custom_dir = _custom_templates_dir(pm_path) if pm_path else None
    if custom_dir is not None:
        for f in sorted(custom_dir.glob("*.yaml")):
            name = _template_name_of(f)
            if not _plain_template_name(name):
                continue
            file = f"workflow_templates/{f.name}"
            data = _read_template(custom_dir, name, file)
            if data is None:
                continue  # removed since the directory was listed
            seen.add(name)
            if data:
                tmpl = _parse_workflow_template(data, file)
                templates.append(
                    {
                        "name": name,
                        "description": tmpl.description,
                        "steps": len(tmpl.steps),
                        "chain_to": tmpl.chain_to,
                        "source": "custom",
                    }
                )

    # Built-in templates
    if BUILTIN_TEMPLATES_DIR.is_dir():
        for f in sorted(BUILTIN_TEMPLATES_DIR.glob("*.yaml")):
            name = _template_name_of(f)
            if name in seen:
                continue  # custom overrides built-in
            data = _load_yaml(f)
            if data:
                tmpl = _parse_workflow_template(data, f.name)
                templates.append(
                    {
                        "name": name,
                        "description": tmpl.description,
                        "steps": len(tmpl.steps),
                        "chain_to": tmpl.chain_to,
                        "source": "builtin",
                    }
                )

    return templates


def _parse_workflow_template(data: object, file: str) -> WorkflowTemplate:
    """Parse raw YAML data into a WorkflowTemplate.

    Args:
        data: The loaded template document.
        file: The template's file name, for error messages (which quote nothing
            from the file; PMSERV-266).
    """
    if not isinstance(data, dict):
        summary = f"the document is not a mapping ({type(data).__name__})"
        raise LedgerReadError(f"{file}: {summary}", summary)
    steps = build_records(WorkflowStep, data.get("steps", []), file, "steps")
    return build_record(
        WorkflowTemplate,
        {
            "name": data.get("name", ""),
            "description": data.get("description", ""),
            "chain_to": data.get("chain_to"),
            "steps": steps,
        },
        file,
    )
