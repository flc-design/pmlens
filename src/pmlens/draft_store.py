"""Per-project content draft staging store (PMSERV-113, ADR-024).

Append-only staging buffer for publication drafts derived from ``.pm``
by-products (lessons / insights / ADRs / defects). Lives at
``<project>/.pm/drafts.db`` (or the existing legacy ``x_drafts.db``) —
**per-project**, NOT the global
``~/.pm/desktop/desktop.db`` outbox — so accounts/projects never co-mingle.

Safety model (ADR-024): pm-server holds NO publishing credentials and performs NO
network / post action, so "never auto-post" is a *structural* fact, not a
gate. The human reviews redacted drafts and publishes manually, outside the
system. This store therefore enforces only the invariants that actually
matter:

* **Provenance is immutable** — an append-only trigger freezes the columns
  that tie a draft back to its ``.pm`` source (so a draft is always
  reconstructible from the SSoT and can never silently rewrite its origin).
* **The review queue exposes ONLY redacted fields** — :meth:`pending` never
  returns ``raw_content``, the un-redacted ``hook``/``body_json`` (PMSERV-113
  cross-check must-fix #1) or hashtags that were not scrubbed. The human
  copy-pastes from the queue, so the queue must never carry the unscrubbed
  concentrate.

Cloned from :class:`pmlens.outbox.DesktopOutboxStore`, but with a
**db_path-keyed factory** (mirroring ``server._memory_stores``) instead of the
outbox's single-slot module global, because a process may touch several
projects' stores (cross-check must-fix #2).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from .memory import _apply_pragmas
from .models import PmServerError
from .safe_sqlite import StoreSchema, connect_store, refusal_message
from .utils import FileRefusedError

# Frozen enums. SQLite cannot ALTER a CHECK constraint and there is no
# migration framework (user_version pinned at 1), so the value sets below are
# fixed at first ship — trimmed to only the states the code can actually
# produce (cross-check must-fix #4). In particular there is no 'approved'
# status and no 'skill_passed'/'cleared' redaction_status: the simplified
# design (ADR-024) has no approval transition for those to come from.
DraftStatus = Literal["draft", "redacted", "rejected", "posted"]
DraftSignalType = Literal["lesson", "insight", "adr", "mistake"]
DraftKind = Literal["single", "thread"]
RedactionStatus = Literal["unreviewed", "auto_flagged"]

_VALID_SIGNAL_TYPES: frozenset[str] = frozenset({"lesson", "insight", "adr", "mistake"})
_VALID_STATUSES: frozenset[str] = frozenset({"draft", "redacted", "rejected", "posted"})
_VALID_KINDS: frozenset[str] = frozenset({"single", "thread"})

# Columns safe to expose in the review queue / any postable surface. Note the
# DELIBERATE omissions: ``raw_content`` (the unscrubbed concentrate) and the
# pre-redaction ``hook``/``body_json``. Listing columns explicitly — rather
# than ``SELECT *`` — is what structurally enforces must-fix #1. ``hashtags``
# has no redacted twin (the table's definition is fixed), so a row read with
# these columns goes through ``_review_rows``.
_SAFE_COLUMNS: tuple[str, ...] = (
    "id",
    "workflow_id",
    "signal_type",
    "source_refs",
    "kind",
    "status",
    "redaction_status",
    "redacted_hook",
    "redacted_body_json",
    "hashtags",
    "redaction_report",
    "reject_reason",
    "edit_notes",
    "created_at",
    "posted_at",
)
_SAFE_SELECT: str = ", ".join(_SAFE_COLUMNS)


def _hashtags_scrubbed(redaction_report: str | None) -> bool:
    """Whether the redaction that wrote this report covered the hashtags."""
    try:
        report = json.loads(redaction_report or "")
    except (ValueError, RecursionError):
        return False
    return isinstance(report, dict) and report.get("hashtags_scrubbed") is True


def _review_rows(rows: Iterable[sqlite3.Row]) -> list[dict]:
    """The rows as a review surface may show them.

    Hashtags are staged as given and overwritten by :meth:`DraftStore.set_redacted`.
    A draft that is not redacted yet, was rejected before it was, or was
    redacted by v0.18.1 or earlier still holds them as given: they are replaced
    with None and the row says so with ``hashtags_withheld``.
    """
    items = [dict(row) for row in rows]
    for item in items:
        if item["hashtags"] and not _hashtags_scrubbed(item["redaction_report"]):
            item["hashtags"] = None
            item["hashtags_withheld"] = True
    return items


# Statuses that count as "still in the review pipeline" — used for the pending
# diagnostic and for source-refs dedupe (a rejected draft does not block a
# re-draft of the same source).
_LIVE_STATUSES: tuple[str, ...] = ("draft", "redacted", "posted")


class DraftStoreConflictError(RuntimeError):
    """Both database names exist, so the authoritative store is ambiguous."""

    def __init__(self) -> None:
        super().__init__(
            "Both .pm/drafts.db and .pm/x_drafts.db exist; no draft store was opened. "
            "Stop all clients using this project and back up both databases with their "
            "WAL/SHM files before reconciling them. See docs/content-tool-migration.md."
        )


def default_draft_db_path(pm_path: Path) -> Path:
    """Choose the project store without creating, opening or moving files.

    Reuse an existing legacy database in place, including its WAL/SHM files,
    so older clients keep seeing the same drafts. New projects use drafts.db.
    Never silently choose between two stores: their IDs may overlap and their
    histories may diverge. Even a dangling symlink reserves its database name.
    """
    preferred = Path(pm_path) / "drafts.db"
    legacy = Path(pm_path) / "x_drafts.db"
    preferred_exists = preferred.exists() or preferred.is_symlink()
    legacy_exists = legacy.exists() or legacy.is_symlink()
    if preferred_exists and legacy_exists:
        raise DraftStoreConflictError
    return legacy if legacy_exists else preferred


# ─── Schema SQL (PRAGMA user_version=1, independent of memory.db versioning) ──

_SCHEMA_SQL = """\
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

CREATE INDEX IF NOT EXISTS idx_x_drafts_status_created
    ON x_drafts(status, created_at);
CREATE INDEX IF NOT EXISTS idx_x_drafts_signal_status
    ON x_drafts(signal_type, status);
CREATE INDEX IF NOT EXISTS idx_x_drafts_source_refs
    ON x_drafts(source_refs);
"""

# Append-only trigger: any UPDATE touching a provenance column raises and
# aborts. Permitted-to-mutate columns (hook / body_json / redacted_* /
# hashtags / status / redaction_status / redaction_report / reject_reason /
# edit_notes / posted_at) are excluded from the OF list so legitimate
# draft-edit and state transitions succeed. Mirrors trg_outbox_append_only but
# scoped to provenance only (cross-check: freeze source, allow in-place review
# edits before the human posts).
#
# Post-freeze trigger (PMSERV-121): once a draft is 'posted', its scrubbed,
# already-published content (redacted_hook / redacted_body_json /
# redaction_report) is frozen too — you cannot silently rewrite what was made
# public. This is defense-in-depth: the API never re-redacts a posted row
# (set_redacted requires status='draft'), and mark_posted touches only
# status/posted_at (so it does NOT trip this trigger), but a raw UPDATE could —
# this closes that gap. CREATE TRIGGER IF NOT EXISTS is additive, so existing
# x_drafts.db files gain the trigger on next open (no migration; user_version
# stays 1).
_TRIGGER_SQL = """\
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

# What a draft database may hold: the review queue is only as safe as the rule
# that nothing in the file rewrites a redacted column (PMSERV-279).
# x_drafts has had one definition in every release (v0.10.0 on).
_STORE_SCHEMA = StoreSchema(_SCHEMA_SQL, _TRIGGER_SQL, exact_tables=("x_drafts",))


def _open_store(db_path: Path, *, create: bool) -> tuple[sqlite3.Connection, bool]:
    """Open the draft database, refusing a symlink at it or its sidecars (PMSERV-277).

    A dangling ``.pm/drafts.db`` link used to make SQLite create the target
    anywhere and write unredacted ``raw_content`` into it.

    Raises:
        PmServerError: The database (or a sidecar) is a symlink or not a
            regular file, holds a trigger, view, virtual table or generated
            column pmlens did not create, or is missing when it may not be
            created.
    """
    try:
        opened = connect_store(db_path, schema=_STORE_SCHEMA, create=create)
    except FileRefusedError as exc:
        raise PmServerError(refusal_message(db_path, exc)) from None
    if opened is None:
        raise PmServerError(f".pm/{db_path.name} disappeared while it was in use")
    return opened


def _ensure_schema(db_path: Path) -> None:
    """Create the x_drafts schema if missing.

    ``PRAGMA page_size=8192`` must be set before any write commits the DB
    header (it is sticky thereafter); we detect first-init via file
    non-existence and apply it first. Mirrors ``outbox._ensure_schema``.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn, is_new = _open_store(db_path, create=True)
    try:
        if is_new:
            conn.execute("PRAGMA page_size = 8192")
        _apply_pragmas(conn)
        conn.executescript(_SCHEMA_SQL)
        conn.executescript(_TRIGGER_SQL)
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()


def normalize_source_refs(source_refs: list[str]) -> str:
    """Normalize a list of source refs into a stable comma string for dedupe.

    Refs are stripped, de-duplicated, and sorted so that the same set of
    sources always produces the same stored key regardless of input order —
    this is the dedupe key ``pm_draft_content`` checks against (cross-check:
    "spec the dedupe key explicitly").
    """
    cleaned = sorted({ref.strip() for ref in source_refs if ref and ref.strip()})
    return ",".join(cleaned)


class DraftStore:
    """Per-project append-only staging store for publication drafts.

    Lifecycle: ``append`` (status=draft) → ``set_redacted`` (status=redacted)
    → human reviews via the queue and posts manually → optional ``mark_posted``
    (bookkeeping only). ``mark_rejected`` discards at any pre-post stage with a
    mandatory reason. Provenance columns are immutable after insert.
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path: Path = Path(db_path)
        _ensure_schema(self.db_path)

    def _connect(self) -> sqlite3.Connection:
        """Open a short-lived RW connection with WAL pragmas applied.

        Reopened for every write, so the symlink check runs every time:
        ``raw_content`` is written on these connections (PMSERV-277).
        """
        conn, _ = _open_store(self.db_path, create=False)
        conn.row_factory = sqlite3.Row
        _apply_pragmas(conn)
        return conn

    # ─── Writes ─────────────────────────────────────────

    def append(
        self,
        signal_type: DraftSignalType,
        source_refs: str,
        raw_content: str,
        hook: str | None = None,
        body_json: str | None = None,
        kind: DraftKind = "thread",
        hashtags: str | None = None,
        workflow_id: str | None = None,
    ) -> int:
        """Append a new draft (status=draft). Returns the new row id.

        ``source_refs`` should already be normalized via
        :func:`normalize_source_refs`. ``raw_content`` is the unscrubbed
        concentrate assembled from ``.pm``; it is frozen by the trigger and
        never surfaced by :meth:`pending`.
        """
        if signal_type not in _VALID_SIGNAL_TYPES:
            raise ValueError(
                f"invalid signal_type: {signal_type!r} "
                f"(expected one of {sorted(_VALID_SIGNAL_TYPES)})"
            )
        if kind not in _VALID_KINDS:
            raise ValueError(f"invalid kind: {kind!r} (expected one of {sorted(_VALID_KINDS)})")
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                INSERT INTO x_drafts
                    (workflow_id, signal_type, source_refs, kind,
                     raw_content, hook, body_json, hashtags)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    workflow_id,
                    signal_type,
                    source_refs,
                    kind,
                    raw_content,
                    hook,
                    body_json,
                    hashtags,
                ),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()

    def set_redacted(
        self,
        id: int,
        redacted_hook: str,
        redacted_body_json: str,
        redaction_report: str,
        flagged: bool,
        redacted_hashtags: str | None = None,
    ) -> bool:
        """Transition draft → redacted, writing the scrubbed fields.

        ``redacted_hashtags`` replaces the hashtags the draft was staged with,
        so that no unscrubbed copy is left to show; None drops them. The report
        must say that they were scrubbed, or the queue withholds them.

        ``flagged`` reflects whether redaction raised findings the human should
        review: True → redaction_status='auto_flagged', False → 'unreviewed'
        (status=redacted already conveys that redaction ran, so 'unreviewed'
        here means "redacted, nothing auto-flagged"). Returns True if updated,
        False if the row was not in 'draft' (idempotent skip).
        """
        new_redaction_status = "auto_flagged" if flagged else "unreviewed"
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                UPDATE x_drafts
                   SET status = 'redacted',
                       redacted_hook = ?,
                       redacted_body_json = ?,
                       hashtags = ?,
                       redaction_report = ?,
                       redaction_status = ?
                 WHERE id = ? AND status = 'draft'
                """,
                (
                    redacted_hook,
                    redacted_body_json,
                    redacted_hashtags,
                    redaction_report,
                    new_redaction_status,
                    id,
                ),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def mark_rejected(self, id: int, reason: str) -> bool:
        """Discard a draft (status → rejected) with a mandatory reason.

        Allowed from 'draft' or 'redacted'. Returns True if updated, False if
        already rejected/posted (idempotent skip).
        """
        if not reason or not reason.strip():
            raise ValueError("reason is required for rejection")
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                UPDATE x_drafts
                   SET status = 'rejected',
                       reject_reason = ?
                 WHERE id = ? AND status IN ('draft', 'redacted')
                """,
                (reason, id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def mark_posted(self, id: int) -> bool:
        """Stamp a human-set 'posted' marker (bookkeeping only, NOT a control).

        Allowed only from 'redacted'. Carries no network/credential meaning —
        the human publishes manually; this just records that they did.
        Returns True if updated, False otherwise (idempotent skip).
        """
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                UPDATE x_drafts
                   SET status = 'posted',
                       posted_at = datetime('now')
                 WHERE id = ? AND status = 'redacted'
                """,
                (id,),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    # ─── Reads ──────────────────────────────────────────

    def get(self, id: int) -> dict | None:
        """Fetch a full row by id (INCLUDING raw_content), or None.

        For INTERNAL pipeline use only (e.g. ``pm_redact_draft`` reads
        ``hook``/``body_json`` to scrub them). The tool layer must NOT return
        ``raw_content`` to the user — use :meth:`pending` for any user-facing
        listing.
        """
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM x_drafts WHERE id = ?", (id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def pending(
        self,
        filter_status: str = "redacted",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """Paginated review queue — exposes ONLY safe columns (must-fix #1).

        ``raw_content`` and the un-redacted ``hook``/``body_json`` are never in
        the projection, so a caller cannot copy-paste unscrubbed text from the
        queue; hashtags that were not scrubbed are withheld (``_review_rows``).
        ``filter_status='all'`` lists across every status.

        Returns {"items": [...], "total": N, "has_more": bool, "next_offset": int}.
        """
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must be non-negative")
        if filter_status != "all" and filter_status not in _VALID_STATUSES:
            raise ValueError(f"invalid filter_status: {filter_status!r}")

        clauses: list[str] = []
        params: list[object] = []
        if filter_status != "all":
            clauses.append("status = ?")
            params.append(filter_status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

        conn = self._connect()
        try:
            total = int(conn.execute(f"SELECT COUNT(*) FROM x_drafts{where}", params).fetchone()[0])
            rows = conn.execute(
                f"SELECT {_SAFE_SELECT} FROM x_drafts{where} "
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        finally:
            conn.close()

        items = _review_rows(rows)
        next_offset = offset + len(items)
        # ``has_more`` must imply the page advanced, or a caller paginating on
        # next_offset spins forever. With limit=0 the query returns zero rows so
        # next_offset == offset (no progress) while rows remain — guard against
        # that by requiring a non-empty page (PMSERV-121). We keep limit=0 a
        # VALID input (count-only probe) for parity with the outbox, rather than
        # rejecting it at the boundary; we just never claim "more" on a 0-row page.
        return {
            "items": items,
            "total": total,
            "has_more": bool(items) and next_offset < total,
            "next_offset": next_offset,
        }

    def find_live_by_source_refs(self, source_refs: str) -> list[dict]:
        """Return non-rejected drafts that share the exact normalized source_refs.

        Used by ``pm_draft_x`` to dedupe: if a draft/redacted/posted row already
        exists for the same sources, a re-trigger (e.g. after a compaction-
        induced re-record of the same lesson) should skip-with-warning rather
        than create a duplicate. Safe columns only.
        """
        placeholders = ", ".join("?" for _ in _LIVE_STATUSES)
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT {_SAFE_SELECT} FROM x_drafts "
                f"WHERE source_refs = ? AND status IN ({placeholders}) "
                "ORDER BY id DESC",
                [source_refs, *_LIVE_STATUSES],
            ).fetchall()
        finally:
            conn.close()
        return _review_rows(rows)

    def recent_live_drafts(self, within_seconds: int) -> list[dict]:
        """Return live (non-rejected) drafts created within the last N seconds.

        Used by ``pm_draft_x``'s debounce (PMSERV-121): if the session just
        produced a draft, a second *distinct* draft is suppressed (nudging the
        author to batch this session's lessons into one) unless forced. Safe
        columns only. ``created_at`` is a UTC ``'YYYY-MM-DD HH:MM:SS'`` string,
        so a lexical ``>=`` against ``datetime('now', '-N seconds')`` is a valid
        recency test.
        """
        if within_seconds < 0:
            raise ValueError("within_seconds must be non-negative")
        placeholders = ", ".join("?" for _ in _LIVE_STATUSES)
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT {_SAFE_SELECT} FROM x_drafts "
                f"WHERE status IN ({placeholders}) "
                "AND created_at >= datetime('now', ?) "
                "ORDER BY id DESC",
                [*_LIVE_STATUSES, f"-{within_seconds} seconds"],
            ).fetchall()
        finally:
            conn.close()
        return _review_rows(rows)

    def get_pending_count(self) -> int:
        """Count drafts still awaiting review (status in draft/redacted).

        Used by the pm_status x_drafts_pending diagnostic.
        """
        conn = self._connect()
        try:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM x_drafts WHERE status IN ('draft', 'redacted')"
                ).fetchone()[0]
            )
        finally:
            conn.close()

    def close(self) -> None:
        """No-op for the short-lived connection design; symmetry with
        DesktopOutboxStore / MemoryStore and a clear factory shutdown hook."""
        return None


# ─── db_path-keyed factory (cross-check must-fix #2) ───────────────────────
# Unlike outbox's single-slot module global, content drafts are per-project: one
# process may legitimately serve several projects' stores, so the cache is
# keyed by resolved db_path (mirrors server._memory_stores: dict[str, ...]).

_draft_stores: dict[str, DraftStore] = {}


def get_draft_store(db_path: Path) -> DraftStore:
    """Return the per-db_path DraftStore, creating it on first use.

    Keyed by the db_path with its directory resolved, so projectA's drafts
    never surface under projectB within one process.
    """
    # The directory is resolved so two spellings of the same .pm (symlinks,
    # '..' segments) map to ONE store. The file name is not: a repository can
    # ship .pm/drafts.db as a link to another project's database, and keying
    # by the link's target handed that project's cached store (and its rows)
    # to this one without the symlink check ever running (PMSERV-277).
    path = Path(db_path)
    key = str(path.parent.resolve() / path.name)
    if key not in _draft_stores:
        # Built from the key, not the first caller's spelling: a cached store
        # must not keep writing through a path another project spelled.
        _draft_stores[key] = DraftStore(Path(key))
    return _draft_stores[key]


def clear_draft_store() -> None:
    """Reset the whole factory cache (ALL keys).

    Required by pytest fixtures so tests do not leak draft database handles across
    cases — a single-key clear would leave other projects' stale handles
    pointing at deleted tmp_path dirs (cross-check must-fix #2).
    """
    for store in _draft_stores.values():
        store.close()
    _draft_stores.clear()
