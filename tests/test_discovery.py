"""Tests for project discovery and info detection."""

import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from pmlens.discovery import (
    detect_project_info,
    discover_projects,
    read_git_branch,
    scan_projects,
)
from pmlens.models import Project, has_url_credentials, strip_url_credentials
from pmlens.server import pm_init, pm_status
from pmlens.storage import load_project


class TestDetectProjectInfo:
    def test_bare_directory(self, tmp_path):
        info = detect_project_info(tmp_path)
        assert info["name"] == tmp_path.name
        assert info["version"] == "0.1.0"

    def test_pyproject_toml(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "my-pkg"\nversion = "2.0.0"\ndescription = "A package"\n'
        )
        info = detect_project_info(tmp_path)
        assert info["name"] == "my-pkg"
        assert info["version"] == "2.0.0"
        assert info["description"] == "A package"

    def test_package_json(self, tmp_path):
        (tmp_path / "package.json").write_text(
            json.dumps({"name": "my-app", "version": "3.1.0", "description": "A JS app"})
        )
        info = detect_project_info(tmp_path)
        assert info["name"] == "my-app"
        assert info["version"] == "3.1.0"

    def test_cargo_toml(self, tmp_path):
        (tmp_path / "Cargo.toml").write_bytes(b'[package]\nname = "rvim"\nversion = "0.2.0"\n')
        info = detect_project_info(tmp_path)
        assert info["name"] == "rvim"
        assert info["version"] == "0.2.0"

    def test_readme_fallback(self, tmp_path):
        (tmp_path / "README.md").write_text(
            "# My Project\n\nThis is a longer description of the project.\n"
        )
        info = detect_project_info(tmp_path)
        assert "longer description" in info["description"]

    def test_display_name_generated(self, tmp_path):
        info = detect_project_info(tmp_path)
        # tmp directories have random names, just check it's set
        assert info["display_name"]

    def test_git_remote_origin_parsed(self, tmp_path):
        # Tab-indented keys (how git actually writes config) must be handled.
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text(
            "[core]\n\trepositoryformatversion = 0\n"
            '[remote "origin"]\n\turl = https://github.com/acme/widget.git\n'
            "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
        )
        info = detect_project_info(tmp_path)
        assert info["repository"] == "https://github.com/acme/widget.git"

    def test_git_config_malicious_not_executed(self, tmp_path):
        # CVE-2026-45033 / git config-exec class: a hostile .git/config must
        # NOT lead to command execution. We never shell out to git, so the
        # sentinel file the gadget would create must be absent, while the
        # legitimate origin URL is still parsed.
        sentinel = tmp_path / "PWNED"
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text(
            "[core]\n"
            f"\tfsmonitor = touch {sentinel}\n"
            f"\tsshCommand = touch {sentinel}\n"
            f"\tpager = touch {sentinel}\n"
            f"\thooksPath = {tmp_path}\n"
            '[remote "origin"]\n'
            "\turl = https://github.com/acme/widget.git\n"
        )
        info = detect_project_info(tmp_path)
        assert not sentinel.exists(), "git config gadget must never execute"
        assert info["repository"] == "https://github.com/acme/widget.git"

    def test_git_dir_as_file_returns_none(self, tmp_path):
        # Worktree/submodule: .git is a file (``gitdir: ...``). We must not
        # follow an attacker-influenced pointer; degrade safely to None.
        (tmp_path / ".git").write_text("gitdir: /tmp/evil/.git/worktrees/x\n")
        info = detect_project_info(tmp_path)
        assert info["repository"] is None

    def test_no_git_dir_no_repository(self, tmp_path):
        info = detect_project_info(tmp_path)
        assert info["repository"] is None


class TestReadGitBranch:
    """PMSERV-124 / ADR-028: branch detection by text-parsing .git/HEAD.

    Mirrors the no-shell-out policy of _read_git_remote_origin_url — never runs
    ``git``, so a hostile .git/config can never execute code.
    """

    @staticmethod
    def _mk_repo(tmp_path: Path, head: str) -> Path:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "HEAD").write_text(head)
        return tmp_path

    def test_normal_branch(self, tmp_path):
        self._mk_repo(tmp_path, "ref: refs/heads/main\n")
        assert read_git_branch(tmp_path) == "main"

    def test_branch_with_slashes(self, tmp_path):
        self._mk_repo(tmp_path, "ref: refs/heads/feature/paper\n")
        assert read_git_branch(tmp_path) == "feature/paper"

    def test_detached_head_returns_none(self, tmp_path):
        # Detached HEAD holds a raw SHA, not a ``ref:`` line.
        self._mk_repo(tmp_path, "9f1c2b3a4d5e6f7080910a1b2c3d4e5f60718293\n")
        assert read_git_branch(tmp_path) is None

    def test_no_git_dir_returns_none(self, tmp_path):
        assert read_git_branch(tmp_path) is None

    def test_git_dir_as_file_returns_none(self, tmp_path):
        # Worktree / submodule: .git is a FILE (``gitdir: ...``). We do not
        # follow an attacker-influenced pointer; worktree continuity relies on
        # per-directory .pm isolation instead.
        (tmp_path / ".git").write_text("gitdir: /tmp/evil/.git/worktrees/x\n")
        assert read_git_branch(tmp_path) is None

    def test_oversized_head_returns_none(self, tmp_path):
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "HEAD").write_text("ref: refs/heads/" + ("a" * 5000) + "\n")
        assert read_git_branch(tmp_path) is None

    def test_empty_head_returns_none(self, tmp_path):
        self._mk_repo(tmp_path, "")
        assert read_git_branch(tmp_path) is None

    def test_walks_up_to_parent_git(self, tmp_path):
        # .pm/ (and cwd) need not be at the repo root: walk up to the nearest .git.
        self._mk_repo(tmp_path, "ref: refs/heads/main\n")
        deep = tmp_path / "app" / "sub"
        deep.mkdir(parents=True)
        assert read_git_branch(deep) == "main"

    def test_worktree_file_stops_walk_up(self, tmp_path):
        # Parent is a real repo; child is a worktree (.git is a FILE). The walk
        # must STOP at the worktree boundary and return None — never surface the
        # parent repo's branch (matches the SessionStart hook).
        self._mk_repo(tmp_path, "ref: refs/heads/main\n")
        wt = tmp_path / "wt"
        wt.mkdir()
        (wt / ".git").write_text("gitdir: /somewhere/.git/worktrees/wt\n")
        assert read_git_branch(wt) is None

    def test_malicious_git_config_not_executed(self, tmp_path):
        # CVE-2026-45033 / git config-exec class: detecting the branch must not
        # execute a gadget planted in .git/config, because we read HEAD as text
        # and never invoke ``git``.
        sentinel = tmp_path / "PWNED"
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "HEAD").write_text("ref: refs/heads/paper\n")
        (git_dir / "config").write_text(
            "[core]\n"
            f"\tfsmonitor = touch {sentinel}\n"
            f"\tsshCommand = touch {sentinel}\n"
            f"\tpager = touch {sentinel}\n"
        )
        assert read_git_branch(tmp_path) == "paper"
        assert not sentinel.exists(), "git config gadget must never execute"


class TestDiscoverProjects:
    def test_finds_projects(self, tmp_path):
        # Create two projects
        for name in ["proj-a", "proj-b"]:
            p = tmp_path / name / ".pm"
            p.mkdir(parents=True)
            (p / "project.yaml").write_text("name: " + name)

        found = discover_projects(tmp_path)
        assert len(found) == 2
        names = {f["name"] for f in found}
        assert "proj-a" in names
        assert "proj-b" in names

    def test_skips_without_project_yaml(self, tmp_path):
        (tmp_path / "bad" / ".pm").mkdir(parents=True)
        # No project.yaml
        found = discover_projects(tmp_path)
        assert len(found) == 0

    def test_empty_directory(self, tmp_path):
        found = discover_projects(tmp_path)
        assert found == []

    def test_nonexistent_path(self, tmp_path):
        found = discover_projects(tmp_path / "nope")
        assert found == []


class TestDiscoverProjectsBounded:
    """PMSERV-081 (WF-025 R2, ADR-016): bounded walk hardening."""

    def _make_project(self, path):
        pm = path / ".pm"
        pm.mkdir(parents=True)
        (pm / "project.yaml").write_text("name: " + path.name)

    def test_depth_cap_excludes_deep_projects(self, tmp_path):
        # depth-5 project is included; depth-6 is excluded by the default cap.
        # depth here counts directory levels below scan_path until the
        # project's parent directory (the dir containing .pm).
        shallow = tmp_path / "a" / "b" / "c" / "d" / "shallow"
        deep = tmp_path / "a" / "b" / "c" / "d" / "e" / "f" / "deep"
        self._make_project(shallow)
        self._make_project(deep)

        found = discover_projects(tmp_path)
        names = {f["name"] for f in found}
        assert "shallow" in names
        assert "deep" not in names

    def test_custom_max_depth(self, tmp_path):
        nested = tmp_path / "a" / "b" / "c" / "d" / "e" / "f" / "g" / "p"
        self._make_project(nested)
        # default cap 5 excludes it
        assert discover_projects(tmp_path) == []
        # explicit larger cap includes it
        found = discover_projects(tmp_path, max_depth=10)
        assert any(f["name"] == "p" for f in found)

    def test_excluded_dirs_pruned(self, tmp_path):
        # Projects nested under common cache/dependency directories must not
        # be discovered — typical noise: a vendored copy of pm-server inside
        # node_modules, or a stray .pm inside .git from a botched merge.
        for excluded in ("node_modules", ".git", "__pycache__", ".venv", "target"):
            self._make_project(tmp_path / excluded / "vendored")

        # One legitimate project to confirm the walk still works overall
        self._make_project(tmp_path / "real-project")

        found = discover_projects(tmp_path)
        names = {f["name"] for f in found}
        assert names == {"real-project"}

    def test_global_pm_directory_skipped(self, tmp_path, monkeypatch):
        # ADR-016: even if scan_path lands at $HOME and a global ~/.pm
        # happens to contain project.yaml, it must not be enumerated.
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        global_pm = fake_home / ".pm"
        global_pm.mkdir()
        (global_pm / "project.yaml").write_text("name: global-pm")
        # Also a legitimate project sibling
        self._make_project(fake_home / "real")

        monkeypatch.setattr(Path, "home", lambda: fake_home)

        found = discover_projects(fake_home)
        names = {f["name"] for f in found}
        assert "real" in names
        assert "home" not in names  # the global ~/.pm parent is $HOME itself

    def test_global_pm_not_descended_for_subprojects(self, tmp_path, monkeypatch):
        # A nested project living *inside* ~/.pm/desktop (Desktop store
        # isolation) must not be reachable via discover. ADR-016 negative.
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        global_pm = fake_home / ".pm"
        nested = global_pm / "desktop" / "trapped"
        self._make_project(nested)
        # Legitimate project at $HOME level
        self._make_project(fake_home / "real")

        monkeypatch.setattr(Path, "home", lambda: fake_home)

        found = discover_projects(fake_home)
        names = {f["name"] for f in found}
        assert "real" in names
        assert "trapped" not in names

    def test_symlink_loops_do_not_hang(self, tmp_path):
        # A symlink pointing back to scan_path used to be an infinite-loop
        # hazard with naive rglob. With followlinks=False we must finish.
        self._make_project(tmp_path / "real")
        loop = tmp_path / "loop"
        try:
            loop.symlink_to(tmp_path)
        except OSError:
            # Filesystem may forbid symlinks; treat as skip.
            return

        found = discover_projects(tmp_path)
        names = {f["name"] for f in found}
        assert "real" in names

    def test_does_not_descend_into_pm(self, tmp_path):
        # A stray project.yaml deep inside another project's .pm/ must not
        # be misidentified — discovery records the .pm's parent then stops.
        self._make_project(tmp_path / "outer")
        nested_marker = tmp_path / "outer" / ".pm" / "ghost" / ".pm"
        nested_marker.mkdir(parents=True)
        (nested_marker / "project.yaml").write_text("name: ghost")

        found = discover_projects(tmp_path)
        names = {f["name"] for f in found}
        assert "outer" in names
        assert "ghost" not in names


class TestScanProjectsDepthCap:
    """PMSERV-089 (WF-026 FINDING-H): surface depth-cap exclusions.

    ``scan_projects`` returns a ``DiscoveryResult`` whose ``depth_capped``
    field lists directories skipped *purely* because of the depth cap, so
    ``pm_discover`` can warn instead of silently finding nothing.
    """

    def _make_project(self, path):
        pm = path / ".pm"
        pm.mkdir(parents=True)
        (pm / "project.yaml").write_text("name: " + path.name)

    def test_no_capped_dirs_for_shallow_tree(self, tmp_path):
        # A project well within the cap leaves depth_capped empty.
        self._make_project(tmp_path / "a" / "b" / "shallow")
        result = scan_projects(tmp_path)
        assert {p["name"] for p in result.projects} == {"shallow"}
        assert result.depth_capped == []
        assert result.max_depth == 5

    def test_records_boundary_dir_for_deep_project(self, tmp_path):
        # deep's parent sits at depth 6: the walk refuses to descend into the
        # depth-6 dir "f" from "e" (depth 5), so "f" is recorded and the
        # project itself is never found.
        self._make_project(tmp_path / "a" / "b" / "c" / "d" / "e" / "f" / "deep")
        result = scan_projects(tmp_path)
        assert result.projects == []
        capped_names = {Path(c).name for c in result.depth_capped}
        assert "f" in capped_names

    def test_excluded_dirs_not_counted_as_capped(self, tmp_path):
        # At depth 5 (dir "e"), a normal child is depth-capped but an
        # excluded-name child (node_modules) must be filtered *before* the
        # depth check and therefore never appear in depth_capped.
        base = tmp_path / "a" / "b" / "c" / "d" / "e"
        (base / "normal").mkdir(parents=True)
        (base / "node_modules").mkdir(parents=True)
        result = scan_projects(tmp_path)
        capped_names = {Path(c).name for c in result.depth_capped}
        assert "normal" in capped_names
        assert "node_modules" not in capped_names

    def test_custom_max_depth_clears_capped(self, tmp_path):
        # A larger cap that reaches the project leaves nothing capped and
        # echoes the cap that was applied.
        self._make_project(tmp_path / "a" / "b" / "c" / "d" / "e" / "f" / "g" / "p")
        result = scan_projects(tmp_path, max_depth=10)
        assert any(p["name"] == "p" for p in result.projects)
        assert result.depth_capped == []
        assert result.max_depth == 10

    def test_wrapper_matches_scan_projects(self, tmp_path):
        # discover_projects must stay a thin wrapper over scan_projects.
        self._make_project(tmp_path / "a" / "proj")
        assert discover_projects(tmp_path) == scan_projects(tmp_path).projects


# A made-up value in the shape of a token; it must never leave .git/config.
_TOKEN = "tok-EXAMPLE-0123456789"


def _origin(root: Path, url: str) -> None:
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text(f'[remote "origin"]\n\turl = {url}\n', encoding="utf-8")


class TestRepositoryCredentials:
    """The origin URL's credentials stay out of project.yaml and responses (PMSERV-273)."""

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (f"https://user:{_TOKEN}@example.com/a/b.git", "https://example.com/a/b.git"),
            (f"https://{_TOKEN}@example.com/a/b.git", "https://example.com/a/b.git"),
            (f"HTTPS://user:{_TOKEN}@example.com:8443/a", "HTTPS://example.com:8443/a"),
            (f"https://user:x@{_TOKEN}@example.com/a", "https://example.com/a"),
            (f"https://user:{_TOKEN}@example.com", "https://example.com"),
            (f'"https://user:{_TOKEN}@example.com/a"', "https://example.com/a"),
            (f"ssh://git:{_TOKEN}@example.com/a", "ssh://git@example.com/a"),
            (f"hg::https://user:{_TOKEN}@example.com/a", "hg::https://example.com/a"),
            (
                f"https://proxy.example/https://user:{_TOKEN}@example.com/a",
                "https://proxy.example/https://example.com/a",
            ),
        ],
    )
    def test_pm_init_neither_stores_nor_returns_them(self, tmp_path, url, expected):
        _origin(tmp_path, url)

        result = pm_init(project_path=str(tmp_path))

        assert result["project"]["repository"] == expected
        assert _TOKEN not in json.dumps(result)
        assert _TOKEN not in (tmp_path / ".pm" / "project.yaml").read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        "url",
        [
            "https://example.com/a/b.git",
            "https://example.com:8443/a@v1/b?ref=x@y#z@w",
            "git@example.com:a/b.git",
            "host:a/b@v1.git",
            "ssh://git@example.com:2222/a/b.git",
            "git://example.com/a",
            "/srv/git/a@b.git",
            "file:///srv/git/a@b.git",
            "../sibling",
            "",
        ],
    )
    def test_a_url_without_credentials_is_unchanged(self, url):
        assert strip_url_credentials(url) == url

    def test_ones_already_saved_are_not_returned_and_are_reported(self, tmp_path):
        pm_init(project_path=str(tmp_path))
        project_yaml = tmp_path / ".pm" / "project.yaml"
        project_yaml.write_text(
            f"name: demo\nrepository: https://user:{_TOKEN}@example.com/a\n", encoding="utf-8"
        )

        again = pm_init(project_path=str(tmp_path))
        status = pm_status(project_path=str(tmp_path))

        assert again["project"]["repository"] == "https://example.com/a"
        assert _TOKEN not in json.dumps([again, status])
        assert load_project(tmp_path / ".pm").repository == "https://example.com/a"
        for result in (again, status):
            codes = [w["code"] for w in result["warnings"]]
            assert codes.count("repository_credentials_in_project_yaml") == 1

    def test_a_url_without_credentials_is_not_reported(self, tmp_path):
        _origin(tmp_path, f"https://user:{_TOKEN}@example.com/a")
        for result in (
            pm_init(project_path=str(tmp_path)),
            pm_status(project_path=str(tmp_path)),
        ):
            codes = [w["code"] for w in result.get("warnings", [])]
            assert "repository_credentials_in_project_yaml" not in codes

    @pytest.mark.parametrize(
        ("url", "reported"),
        [
            # The https clone URLs of Azure DevOps and Bitbucket hold a user name.
            ("https://contoso@dev.azure.com/contoso/p/_git/r", False),
            ("https://john.smith-2024%40example.com@bitbucket.org/team/repo.git", False),
            ("https://dynamics365solutions@dev.azure.com/dynamics365solutions/p/_git/r", False),
            ("https://me:@example.com/a", False),
            # An SSH key id names the user, and the URL is of no use without it.
            ("ssh://KEYIDEXAMPLE0123456789@git.example.com/a", False),
            ("git@example.com:a/b.git", False),
            # A token in the place of the user name, or a password.
            (f"https://ghp_{'a1' * 18}@github.com/a/b.git", True),
            (f"https://{'a2' * 26}@dev.azure.com/contoso/p/_git/r", True),
            (f"https://{'0f' * 20}:@github.com/a/b.git", True),
            (f"https://glpat-{'a3' * 10}@gitlab.com/a/b.git", True),
            ("https://:short@example.com/a", True),
            ("ssh://git:short@example.com/a", True),
            ("https://proxy.example/https://me:short@example.com/a", True),
        ],
    )
    def test_a_user_name_alone_is_left_out_but_not_reported(self, tmp_path, url, reported):
        """There is nothing to revoke in it, and pm_status would say so every time."""
        pm_init(project_path=str(tmp_path))
        (tmp_path / ".pm" / "project.yaml").write_text(
            f"name: demo\nrepository: {json.dumps(url)}\n", encoding="utf-8"
        )

        codes = [w["code"] for w in pm_status(project_path=str(tmp_path))["warnings"]]

        assert ("repository_credentials_in_project_yaml" in codes) is reported
        assert load_project(tmp_path / ".pm").repository == strip_url_credentials(url)

    def test_a_project_without_a_repository_still_loads(self):
        assert Project(name="demo").repository is None

    @pytest.mark.parametrize("unit", ["a", "a:", "://", "://a", "@", "https://a:b"])
    def test_a_long_value_takes_linear_time(self, unit):
        text = unit * (400_000 // len(unit))
        start = time.process_time()
        strip_url_credentials(text)
        has_url_credentials(text)
        assert time.process_time() - start < 2


_MARK = "text-only-in-the-target-4711"

# The files pm_init reads, each with _MARK where the result would show it.
_PROJECT_FILES = {
    "README.md": f"# {_MARK}\n",
    "package.json": json.dumps({"name": _MARK, "version": _MARK, "description": _MARK}),
    "pyproject.toml": f'[project]\nname = "{_MARK}"\ndescription = "{_MARK}"\n',
    "Cargo.toml": f'[package]\nname = "{_MARK}"\ndescription = "{_MARK}"\n',
    ".git/config": f'[remote "origin"]\n\turl = https://example.com/{_MARK}\n',
}


def _within(seconds: float, call: Callable[[], object]) -> object:
    """The result of ``call``, failing the test rather than hanging if it blocks."""
    results: list[object] = []
    thread = threading.Thread(target=lambda: results.append(call()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert results, f"no result within {seconds} s"
    return results[0]


class TestProjectFilesAreUntrusted:
    """A repository supplies the files pm_init reads (PMSERV-313)."""

    @pytest.fixture
    def project(self, tmp_path):
        root = tmp_path / "project"
        (root / ".git").mkdir(parents=True)
        return root

    @pytest.mark.parametrize("name", _PROJECT_FILES)
    def test_a_regular_file_is_read(self, project, name):
        (project / name).write_text(_PROJECT_FILES[name], encoding="utf-8")
        assert _MARK in json.dumps(pm_init(project_path=str(project)))

    @pytest.mark.parametrize("name", _PROJECT_FILES)
    def test_a_link_out_of_the_project_is_not_read(self, project, tmp_path, name):
        target = tmp_path / "outside"
        target.write_text(_PROJECT_FILES[name], encoding="utf-8")
        (project / name).symlink_to(target)

        result = pm_init(project_path=str(project))

        assert result["status"] == "initialized"
        assert _MARK not in json.dumps(result)
        assert _MARK not in (project / ".pm" / "project.yaml").read_text(encoding="utf-8")

    def test_a_linked_git_directory_is_not_read(self, project, tmp_path):
        outside = tmp_path / "outside.git"
        (project / ".git").rename(outside)
        (outside / "config").write_text(_PROJECT_FILES[".git/config"], encoding="utf-8")
        (project / ".git").symlink_to(outside)
        assert detect_project_info(project)["repository"] is None

    def test_a_link_within_the_project_is_not_read_either(self, project):
        """Its target may be a file the user added, not the repository."""
        (project / ".env").write_text(f"KEY={_MARK}\n", encoding="utf-8")
        (project / "README.md").symlink_to(".env")
        assert detect_project_info(project)["description"] == ""

    def test_a_linked_project_directory_is_still_read(self, project, tmp_path):
        """The project's own path is the user's choice."""
        for name, text in _PROJECT_FILES.items():
            (project / name).write_text(text, encoding="utf-8")
        link = tmp_path / "link"
        link.symlink_to(project)
        assert detect_project_info(link) == {
            **detect_project_info(project),
            "display_name": "Link",
        }

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
    @pytest.mark.parametrize("name", _PROJECT_FILES)
    def test_a_fifo_does_not_block(self, project, name):
        os.mkfifo(project / name)
        info = _within(20, lambda: detect_project_info(project))
        assert info["name"] == "project"

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
    def test_a_fifo_as_git_head_does_not_block(self, project):
        os.mkfifo(project / ".git" / "HEAD")
        assert _within(20, lambda: [read_git_branch(project)]) == [None]

    @pytest.mark.parametrize("name", _PROJECT_FILES)
    def test_a_directory_with_the_name_is_skipped(self, project, name):
        (project / name).mkdir()
        assert detect_project_info(project)["name"] == "project"

    @pytest.mark.parametrize("name", _PROJECT_FILES)
    def test_a_file_over_the_limit_is_not_read(self, project, name):
        text = _PROJECT_FILES[name] + " " * 1_048_576
        (project / name).write_text(text, encoding="utf-8")
        assert _MARK not in json.dumps(detect_project_info(project))

    @pytest.mark.parametrize("name", ["pyproject.toml", "Cargo.toml"])
    def test_a_toml_file_has_a_lower_limit(self, project, name):
        """tomllib may need about 1,000 times the file's size in memory."""
        text = _PROJECT_FILES[name] + "#"
        (project / name).write_text(text.ljust(262_144), encoding="utf-8")
        assert detect_project_info(project)["name"] == _MARK
        (project / name).write_text(text.ljust(262_145), encoding="utf-8")
        assert detect_project_info(project)["name"] == "project"

    @pytest.mark.parametrize("name", ["pyproject.toml", "Cargo.toml"])
    @pytest.mark.parametrize(
        "names",
        [
            "a." * 4_000 + "a = 1\n",
            "[" + "a." * 1_900 + "a]\n" + "".join(f"k{i}.b = 1\n" for i in range(4_000)),
            "[" + "a." * 1_900 + "a]\n" + "".join(f"k{i} = 1\n" for i in range(4_000)),
        ],
        ids=["one-key", "a-table-of-dotted-keys", "a-table-of-plain-keys"],
    )
    def test_names_with_thousands_of_parts_are_not_parsed(self, project, name, names):
        """tomllib takes time and memory in the square: 1.8 GB for 40 KB."""
        (project / name).write_text(_PROJECT_FILES[name] + names, encoding="utf-8")
        assert detect_project_info(project)["name"] == "project"

    def test_a_long_line_of_versions_is_still_parsed(self, project):
        pins = ", ".join(f'"package-{i}>=1.2.3"' for i in range(1_000))
        text = _PROJECT_FILES["pyproject.toml"] + f"dependencies = [{pins}]\n"
        (project / "pyproject.toml").write_text(text, encoding="utf-8")
        assert detect_project_info(project)["name"] == _MARK

    @pytest.mark.parametrize(
        "text",
        ["[" * 100_000, '{"name": ' + "1" * 5_000 + "}"],
        ids=["deeply-nested", "long-number"],
    )
    def test_a_package_json_the_parser_gives_up_on_is_skipped(self, project, text):
        (project / "package.json").write_text(text, encoding="utf-8")
        assert detect_project_info(project)["name"] == "project"

    def test_text_that_cannot_be_sent_counts_as_missing(self, project):
        """JSON may hold half of a surrogate pair, which no response can carry."""
        text = r'{"name": "\ud800x", "version": "\udc00", "description": "\ud83d\ude00 fine"}'
        (project / "package.json").write_text(text, encoding="utf-8")
        info = detect_project_info(project)
        assert (info["name"], info["version"]) == ("project", "0.1.0")
        assert info["description"] == "\U0001f600 fine"

    @pytest.mark.skipif(
        not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root may search any directory"
    )
    def test_a_git_link_into_a_closed_directory_has_no_branch(self, project, tmp_path):
        """It raised, so pm_session_summary could not save."""
        closed = tmp_path / "closed"
        closed.mkdir()
        (project / ".git").rename(closed / "repo.git")
        (project / ".git").symlink_to(closed / "repo.git")
        closed.chmod(0o000)
        try:
            assert read_git_branch(project) is None
        finally:
            closed.chmod(0o700)
