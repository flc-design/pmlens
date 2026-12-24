"""Project auto-detection and information inference."""

from __future__ import annotations

import json
import os
import stat
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from .models import strip_url_credentials
from .utils import FileRefusedError, read_file_in_dir

# Hard cap when reading .git/config, README.md or package.json (defensive
# against a pathologically large or crafted file). 1 MiB is far beyond any
# real one.
_PROJECT_FILE_MAX_BYTES = 1_048_576

# The cap for TOML, lower because tomllib may need about 1,000 times the file's
# size in memory. The largest of 1,000 real files had 68 KiB.
_TOML_MAX_BYTES = 262_144

# For every key tomllib copies the name of its table and each prefix of the key,
# so names of thousands of dotted parts take time and memory in the square of
# the file: a single key of 40 KB took 1.8 GB. The limit is on (lines + dots) x
# (dots in the line with the most), which bounds that because a name cannot span
# lines. About 3,000 dots on one line (1,000 pins such as ``>=1.2.3``) stay below.
_TOML_MAX_NAME_COST = 10_000_000

# .git/HEAD is a single short line (``ref: refs/heads/<branch>`` or a 40/64-hex
# SHA). Cap the read defensively — a real HEAD is well under 256 bytes.
_GIT_HEAD_MAX_BYTES = 4_096

# How many parent levels ``read_git_branch`` walks up looking for ``.git``.
# Mirrors the plugin SessionStart hook so the write path (branch detection) and
# the read-side surfacer agree on which repo a directory belongs to.
_GIT_WALK_UP_MAX = 8

# PMSERV-081 (WF-025 R2, ADR-016): bound the discover_projects walk to
# avoid traversing dependency caches, large virtualenvs, and the user's
# global ~/.pm/ when scan_path lands near $HOME.
_DISCOVERY_MAX_DEPTH = 5

_DISCOVERY_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",  # Rust / Cargo
        ".next",
        ".nuxt",
        ".gradle",
        ".idea",
        ".vscode",
    }
)


def _read_project_file(
    project_path: Path, name: str | Sequence[str], max_bytes: int = _PROJECT_FILE_MAX_BYTES
) -> bytes | None:
    """The bytes of a file a repository supplies, or None when it is not read.

    No symlink below the project is followed: one could point at any file the
    user can read, and a line of it would be saved in ``project.yaml`` and
    returned by ``pm_init``. A link to another file in the project is refused
    too, since that may be one the user added (``.env``). What is not a regular
    file (reading a FIFO never ends) or is over the limit is not read either.

    The caller keeps its default and says nothing, as for a file that is
    missing or malformed: what is read here is only a first guess at values the
    user can edit.
    """
    try:
        # The project's own path is the user's choice, so its links count.
        return read_file_in_dir(project_path.resolve(), name, max_bytes)
    except (FileRefusedError, OSError, RuntimeError):  # RuntimeError: a link loop
        return None


def _parse_toml(raw: bytes) -> dict:
    """Parse a TOML file a repository supplies.

    Raises:
        ValueError: It is not UTF-8 or not TOML, or its dotted names are too
            long to parse (_TOML_MAX_NAME_COST).
    """
    text = raw.decode("utf-8")
    longest = max(line.count(".") for line in text.split("\n"))
    if (text.count("\n") + text.count(".")) * longest > _TOML_MAX_NAME_COST:
        raise ValueError("the dotted names are too long")
    return tomllib.loads(text)


def _read_git_remote_origin_url(project_path: Path) -> str | None:
    """Return the ``origin`` remote URL by parsing ``.git/config`` directly.

    This deliberately does **not** shell out to ``git``. Running ``git`` on a
    possibly-untrusted working tree lets a malicious ``.git/config`` (e.g.
    ``core.fsmonitor``, ``core.sshCommand``, ``core.hookspath``, ``core.pager``)
    execute arbitrary commands during ordinary operations such as
    ``git remote get-url`` — the CVE-2026-45033 / git config-exec class.
    Parsing the file as plain text cannot execute code: the worst case is
    returning ``None``.

    Credentials in the URL (``https://user:token@host/…``) are left out: the
    result is saved in ``project.yaml`` and returned by ``pm_init``.

    Returns ``None`` when the URL cannot be determined safely: no repo, a
    ``.git`` *file* (worktree/submodule pointer — not followed, to avoid an
    attacker-influenced ``gitdir:`` redirect), a symlinked ``.git`` or config,
    an unreadable/oversized config, or no ``origin`` remote.
    """
    raw_config = _read_project_file(project_path, (".git", "config"))
    if raw_config is None:
        return None
    text = raw_config.decode("utf-8", errors="replace")

    in_origin = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("["):
            end = line.find("]")
            header = line[1:end].strip().lower() if end != -1 else ""
            # git writes ``[remote "origin"]``; tolerate ``[remote.origin]``.
            in_origin = header in ('remote "origin"', "remote.origin")
            continue
        if in_origin and "=" in line:
            key, _, value = line.partition("=")
            if key.strip().lower() == "url":
                url = value.strip()
                if len(url) >= 2 and url[0] == '"' and url[-1] == '"':
                    url = url[1:-1]
                return strip_url_credentials(url) or None
    return None


def read_git_branch(project_path: Path) -> str | None:
    """Return the current git branch by reading ``.git/HEAD`` as plain text.

    Like :func:`_read_git_remote_origin_url`, this deliberately does **not**
    shell out to ``git``. Running ``git`` (even ``git rev-parse`` /
    ``symbolic-ref``) on a possibly-untrusted working tree lets a malicious
    ``.git/config`` (``core.fsmonitor`` / ``core.sshCommand`` / ``core.pager``
    / ``core.hookspath``) execute arbitrary commands — the CVE-2026-45033 /
    git config-exec class. Reading the file as text cannot execute code: the
    worst case is returning ``None``.

    Walks up from ``project_path`` (bounded by ``_GIT_WALK_UP_MAX``) to the
    nearest ``.git`` so a project whose ``.pm/`` is not at the repo root still
    resolves the branch — and so this write-path detector agrees with the
    plugin SessionStart hook, which walks up the same way. Resolution stops at
    the FIRST ``.git`` found.

    ``.git/HEAD`` on a normal branch checkout contains ``ref: refs/heads/<name>``.

    Returns ``None`` when the branch cannot be determined safely:

    - no ``.git`` within the walk-up bound,
    - the first ``.git`` is a *file* (worktree / submodule ``gitdir:`` pointer —
      not followed, to avoid an attacker-influenced redirect; worktree-based
      continuity relies on per-directory ``.pm`` isolation instead). The walk
      stops there rather than crossing into an enclosing repo, so it never
      surfaces a parent repo's branch for a worktree.
    - a detached HEAD (``.git/HEAD`` holds a raw SHA, not a ``ref:`` line),
    - an unreadable / oversized HEAD, or one that is not a regular file.

    A symlinked ``.git`` is followed here, unlike for the remote URL: only a
    branch name can come out of it, and a project that keeps its ``.git``
    elsewhere would otherwise lose its track.
    """
    current = project_path
    for _ in range(_GIT_WALK_UP_MAX):
        git_dir = current / ".git"
        try:
            exists, is_dir = git_dir.exists(), git_dir.is_dir()
        except OSError:  # a link into a directory the user may not search
            return None
        if exists:
            # First .git wins. A .git *file* is a worktree/submodule pointer —
            # not followed; stop here (do not cross into an enclosing repo).
            if not is_dir:
                return None
            head_file = git_dir / "HEAD"
            try:
                info = head_file.stat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > _GIT_HEAD_MAX_BYTES:
                    return None
                text = head_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None
            first = text.strip().splitlines()[0].strip() if text.strip() else ""
            prefix = "ref: refs/heads/"
            if first.startswith(prefix):
                branch = first[len(prefix) :].strip()
                return branch or None
            return None  # detached HEAD (raw SHA) or unrecognized
        parent = current.parent
        if parent == current:  # filesystem root
            break
        current = parent
    return None


def _text(value: object, default: str) -> str:
    """``value`` if it is non-blank text, else ``default``.

    Config files are untrusted: a list, a table (Cargo's ``version.workspace =
    true``) or a number would fail Project validation in pm_init, and that
    error would quote the value (PMSERV-266). JSON may also hold half of a
    surrogate pair, which cannot be encoded, so no response could carry it.
    """
    if not isinstance(value, str) or not value.strip():
        return default
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return default
    return value


def detect_project_info(project_path: Path) -> dict:
    """Detect project metadata from common config files.

    Checks Cargo.toml, package.json, pyproject.toml, git remote, and README.md
    to infer project name, version, description, and repository URL. A file that
    is a symlink, is not a regular file or cannot be parsed counts as missing
    (see :func:`_read_project_file`).
    """
    info: dict = {
        "name": project_path.name,
        "display_name": project_path.name.replace("-", " ").replace("_", " ").title(),
        "version": "0.1.0",
        "repository": None,
        "description": "",
    }

    # Cargo.toml (Rust)
    raw = _read_project_file(project_path, "Cargo.toml", _TOML_MAX_BYTES)
    if raw is not None:
        try:
            cargo = _parse_toml(raw)
            pkg = cargo.get("package", cargo.get("workspace", {}).get("package", {}))
            if isinstance(pkg, dict) and pkg:
                info["name"] = _text(pkg.get("name"), info["name"])
                info["version"] = _text(pkg.get("version"), info["version"])
                info["description"] = _text(pkg.get("description"), "")
        except Exception:
            pass

    # package.json (Node.js)
    raw = _read_project_file(project_path, "package.json")
    if raw is not None:
        try:
            pkg = json.loads(raw.decode("utf-8"))
            if isinstance(pkg, dict):
                info["name"] = _text(pkg.get("name"), info["name"])
                info["version"] = _text(pkg.get("version"), info["version"])
                info["description"] = _text(pkg.get("description"), "")
        except (ValueError, RecursionError):  # ValueError: not UTF-8 or not JSON
            pass

    # pyproject.toml (Python)
    raw = _read_project_file(project_path, "pyproject.toml", _TOML_MAX_BYTES)
    if raw is not None:
        try:
            pyp = _parse_toml(raw)
            proj = pyp.get("project", {})
            if isinstance(proj, dict) and proj:
                info["name"] = _text(proj.get("name"), info["name"])
                info["version"] = _text(proj.get("version"), info["version"])
                info["description"] = _text(proj.get("description"), "")
        except Exception:
            pass

    # Git remote URL — parse .git/config as text; never shell out to ``git``
    # on a possibly-untrusted tree (CVE-2026-45033 / git config-exec class).
    repo_url = _read_git_remote_origin_url(project_path)
    if repo_url:
        info["repository"] = repo_url

    # README.md fallback for description
    raw = None if info["description"] else _read_project_file(project_path, "README.md")
    if raw is not None:
        try:
            lines = raw.decode("utf-8").splitlines()
            for line in lines:
                stripped = line.strip().lstrip("# ").strip()
                if stripped and not stripped.startswith("!") and len(stripped) > 10:
                    info["description"] = stripped[:200]
                    break
        except UnicodeDecodeError:
            pass

    return info


class DiscoveryResult(NamedTuple):
    """Outcome of a bounded project scan (:func:`scan_projects`).

    Attributes:
        projects: Discovered project roots, each ``{"path", "name"}``. This
            is the historical return value of :func:`discover_projects`.
        depth_capped: Directories that were *not* descended into solely
            because they sat at ``max_depth`` (after excluded-name and
            global-``~/.pm`` filtering). A non-empty list means projects
            deeper than the cap may have been missed — callers should warn
            the user rather than report "found nothing" silently
            (PMSERV-089, WF-026 FINDING-H).
        max_depth: The depth cap that was applied to this scan.
    """

    projects: list[dict]
    depth_capped: list[str]
    max_depth: int


def scan_projects(
    scan_path: Path,
    *,
    max_depth: int = _DISCOVERY_MAX_DEPTH,
) -> DiscoveryResult:
    """Recursively scan for projects with ``.pm/project.yaml``.

    The walk is bounded to defend against pathological inputs and to avoid
    visiting locations that are not project roots:

    * **max_depth** caps how deep we descend below ``scan_path``. Defaults
      to ``_DISCOVERY_MAX_DEPTH`` (5).
    * **Excluded directory names** (``.git``, ``node_modules``,
      virtualenv/cache dirs, IDE config dirs) are pruned from descent so we
      never walk through dependency trees or VCS internals.
    * The user's **global ``~/.pm/``** is explicitly skipped (ADR-016):
      its layout — registry.yaml + memory.db — is not a project root and
      must never be enumerated as one, especially under Desktop/Cowork.
    * **Symlinks** are not followed (``os.walk(followlinks=False)``) to
      prevent cycles and escapes via attacker-influenced links.

    Unlike :func:`discover_projects`, the returned :class:`DiscoveryResult`
    also reports the directories skipped *purely* because of ``max_depth``
    (``depth_capped``) so callers can surface that a deeper project may have
    gone undetected instead of failing silently.
    """
    found: list[dict] = []
    depth_capped: list[str] = []
    scan_path = scan_path.expanduser().resolve()

    if not scan_path.is_dir():
        return DiscoveryResult(projects=found, depth_capped=depth_capped, max_depth=max_depth)

    try:
        global_pm = (Path.home() / ".pm").resolve()
    except OSError:
        global_pm = None

    for current, dirnames, _filenames in os.walk(scan_path, followlinks=False):
        current_path = Path(current)
        try:
            rel = current_path.resolve().relative_to(scan_path)
        except (ValueError, OSError):
            dirnames[:] = []
            continue
        depth = 0 if rel == Path(".") else len(rel.parts)

        pm_subdir = current_path / ".pm"
        # os.path.exists: False, not an error, for a .pm that may not be entered.
        if ".pm" in dirnames and os.path.exists(pm_subdir / "project.yaml"):
            is_global = False
            if global_pm is not None:
                try:
                    is_global = pm_subdir.resolve() == global_pm
                except OSError:
                    is_global = False
            if not is_global:
                found.append({"path": str(current_path), "name": current_path.name})

        pruned: list[str] = []
        for d in dirnames:
            if d in _DISCOVERY_EXCLUDED_DIRS or d == ".pm":
                continue
            if global_pm is not None:
                try:
                    if (current_path / d).resolve() == global_pm:
                        continue
                except OSError:
                    continue
            # Depth-capping is the *last* filter so that only directories we
            # would otherwise have descended into are recorded — never an
            # excluded-name dir or the global ~/.pm (PMSERV-089).
            if depth + 1 > max_depth:
                depth_capped.append(str(current_path / d))
                continue
            pruned.append(d)
        dirnames[:] = pruned

    return DiscoveryResult(projects=found, depth_capped=depth_capped, max_depth=max_depth)


def discover_projects(
    scan_path: Path,
    *,
    max_depth: int = _DISCOVERY_MAX_DEPTH,
) -> list[dict]:
    """Recursively scan for projects with ``.pm/project.yaml``.

    Backward-compatible convenience wrapper that returns only the list of
    discovered project roots. Use :func:`scan_projects` when you also need
    the depth-cap diagnostic (``DiscoveryResult.depth_capped``) to warn the
    user that deeper projects may have been skipped.
    """
    return scan_projects(scan_path, max_depth=max_depth).projects
