"""Delivery package tests (operator-only). Real git + local bare repos + fake gh; no network,
no GitHub writes, no Docker/PostgreSQL.

Every scenario runs against BOTH runners: Windows PowerShell (teslim.ps1) and the macOS bash
runner (teslim.sh, executed here with Git Bash). The manual CLI guide is executed block by
block from the generated MANUEL_CLI_TALIMATLARI.md.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[2]
STAGE_REPO = WORKSPACE / "gitpulse-ai"
PKG_ID = os.environ.get("GITPULSE_TEST_PACKAGE", "GitPulse_WP-01")
WP_DIR = PKG_ID.removeprefix("GitPulse_")
PKG_SRC = WORKSPACE / "paketler" / WP_DIR / PKG_ID
FAKE_GH = HERE / "fake_gh.py"

IS_WINDOWS = sys.platform == "win32"
GIT_ROOT = Path(r"C:\Program Files\Git")
# On macOS the real system bash (3.2) and BSD tools are used; on Windows, Git Bash.
BASH = GIT_ROOT / "bin" / "bash.exe" if IS_WINDOWS else Path("/bin/bash")
WIN_SYS = [r"C:\Windows\System32", r"C:\Windows", r"C:\Windows\System32\WindowsPowerShell\v1.0"]
POSIX_SYS = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
PROD = "Yaman-A-E/gitpulse-ai"
PROD_ID = 1465726939
TEST_REPO = "Tester/test-repo"
USER = {"login": "Dev-One", "id": 1234567, "name": "Dev One"}

MANIFEST = json.loads((PKG_SRC / "manifest.json").read_text("utf-8"))
BASE_COMMIT = MANIFEST["source_commits"][0]["parent"]
STAGE_COMMIT = MANIFEST["source_commits"][0]["stage_commit"]
BASE_TREE = MANIFEST["base_tree"]
RESULT_TREE = MANIFEST["result_tree"]
COMMIT_MESSAGE = (PKG_SRC / "package" / "commit_message.txt").read_text("utf-8")
TITLE = MANIFEST["title"]
BRANCH_PREFIX = "delivery/" + MANIFEST["wp_id"].lower() + "-"

KINDS = ["ps", "sh"] if IS_WINDOWS else ["sh"]


def posix(p: Path | str) -> str:
    return str(p).replace("\\", "/")


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


@dataclass
class World:
    root: Path
    pkg: Path
    state_file: Path
    bares: dict[str, Path]
    fakebin: Path
    systemp: Path
    gitconfig: Path
    extra_path: list[Path] = field(default_factory=list)
    gh_available: bool = True

    # ---------------------------------------------------------------- state helpers
    def state(self) -> dict[str, Any]:
        return json.loads(self.state_file.read_text("utf-8"))

    def update(self, **changes: Any) -> None:
        s = self.state()
        s.update(changes)
        self.state_file.write_text(json.dumps(s, ensure_ascii=False, indent=2), "utf-8")

    def set_repo(self, name: str, **changes: Any) -> None:
        s = self.state()
        s["repos"][name].update(changes)
        self.state_file.write_text(json.dumps(s, ensure_ascii=False, indent=2), "utf-8")

    def delivery_branches(self, repo: str) -> list[str]:
        out = git("--git-dir", str(self.bares[repo]), "for-each-ref", "--format=%(refname:short)",
                  "refs/heads/delivery")
        return [line for line in out.splitlines() if line]

    def main_tree(self, repo: str) -> str:
        return git("--git-dir", str(self.bares[repo]), "rev-parse", "main^{tree}")

    # ---------------------------------------------------------------- running
    def env(self, kind: str) -> dict[str, str]:
        dirs = [str(self.fakebin)] if self.gh_available else []
        dirs += [str(p) for p in self.extra_path]
        if kind == "ps":
            dirs += [str(GIT_ROOT / "cmd"), *WIN_SYS]
        elif IS_WINDOWS:
            dirs += [str(GIT_ROOT / "usr" / "bin"), str(GIT_ROOT / "mingw64" / "bin"), *WIN_SYS]
        else:
            dirs += POSIX_SYS
        home = os.environ.get("USERPROFILE") or os.environ["HOME"]
        env = {
            "PATH": os.pathsep.join(dirs),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "USERPROFILE": home,
            "HOME": home,
            "TEMP": str(self.systemp),
            "TMP": str(self.systemp),
            "TMPDIR": posix(self.systemp),
            "GIT_CONFIG_GLOBAL": str(self.gitconfig),
            "FAKE_GH_STATE": str(self.state_file),
            "FAKE_PY": sys.executable,
            "FAKE_GH_SCRIPT": str(FAKE_GH),
            "FAKE_PY_POSIX": posix(sys.executable),
            "FAKE_GH_SCRIPT_POSIX": posix(FAKE_GH),
            "PSModulePath": os.environ.get("PSModulePath", ""),
            "PATHEXT": ".COM;.EXE;.BAT;.CMD",
            "LANG": "en_US.UTF-8",
        }
        return env

    def run(self, kind: str, mode: str, answers: list[str]) -> Result:
        stdin = ("\n".join(answers) + "\n").encode("utf-8")
        if kind == "ps":
            cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                   str(self.pkg / "runners" / "teslim.ps1"), "-Mode", mode]
        else:
            cmd = [str(BASH), posix(self.pkg / "runners" / "teslim.sh"), mode]
        p = subprocess.run(cmd, input=stdin, capture_output=True, env=self.env(kind), timeout=180)
        text = (p.stdout + p.stderr).decode("utf-8", errors="replace")
        leftovers = [d.name for d in self.systemp.iterdir() if d.name.startswith("gitpulse-teslim")]
        return Result(p.returncode, text, leftovers)


@dataclass
class Result:
    code: int
    output: str
    leftovers: list[str]

    @property
    def status(self) -> str:
        m = re.findall(r"SONUÇ: ([A-Z_]+)", self.output)
        return m[-1] if m else "NO_STATUS"


_SOURCE: dict[str, Any] = {}


def source_repo() -> tuple[Path, str, str]:
    """(repo, base_commit, result_commit). Uses the local stage repo when present; otherwise
    (e.g. on a macOS CI runner) clones the public release-base and applies the package patch,
    which yields a commit whose tree equals result_tree."""
    if _SOURCE:
        return _SOURCE["repo"], _SOURCE["base"], _SOURCE["result"]
    if (STAGE_REPO / ".git").exists():
        _SOURCE.update(repo=STAGE_REPO, base=BASE_COMMIT, result=STAGE_COMMIT)
    else:
        import tempfile

        repo = Path(tempfile.mkdtemp(prefix="gitpulse-src-")) / "repo"
        url = os.environ.get("GITPULSE_BASE_URL", f"https://github.com/{PROD}.git")
        git("clone", "-q", "-c", "core.autocrlf=false", url, str(repo))
        git("-C", str(repo), "checkout", "-q", BASE_COMMIT)
        git("-C", str(repo), "apply", "--index", "--binary", str(PKG_SRC / "package" / "commits.mbox"))
        git("-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "result")
        assert git("-C", str(repo), "rev-parse", "HEAD^{tree}") == RESULT_TREE
        _SOURCE.update(repo=repo, base=BASE_COMMIT, result=git("-C", str(repo), "rev-parse", "HEAD"))
    return _SOURCE["repo"], _SOURCE["base"], _SOURCE["result"]


def make_bare(root: Path, name: str, commit: str | None) -> Path:
    bare = root / "remotes" / f"{name.replace('/', '__')}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "--bare", "-b", "main", str(bare))
    if commit:
        repo, _, _ = source_repo()
        git("-C", str(repo), "push", "-q", str(bare), f"{commit}:refs/heads/main")
    return bare


@pytest.fixture
def world(tmp_path: Path) -> World:
    pkg = tmp_path / PKG_ID
    shutil.copytree(PKG_SRC, pkg)  # copytree keeps file modes (exec bits) on macOS
    systemp = tmp_path / "systemp"
    systemp.mkdir()
    bares = {PROD: make_bare(tmp_path, PROD, BASE_COMMIT), TEST_REPO: make_bare(tmp_path, TEST_REPO, BASE_COMMIT)}
    gitconfig = tmp_path / "gitconfig"
    lines = ["[protocol \"file\"]", "\tallow = always"]
    for name, bare in bares.items():
        lines += [f"[url \"file:///{posix(bare)}\"]", f"\tinsteadOf = https://github.com/{name}.git"]
    gitconfig.write_text("\n".join(lines) + "\n", "utf-8")

    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    (fakebin / "gh.cmd").write_text('@echo off\r\n"%FAKE_PY%" "%FAKE_GH_SCRIPT%" %*\r\nexit /b %ERRORLEVEL%\r\n',
                                    encoding="ascii")
    (fakebin / "gh").write_bytes(b'#!/bin/sh\nexec "$FAKE_PY_POSIX" "$FAKE_GH_SCRIPT_POSIX" "$@"\n')
    (fakebin / "gh").chmod(0o755)

    state = {
        "logged_in": True,
        "login_will_succeed": True,
        "user": USER,
        "repos": {
            PROD: {"id": PROD_ID, "full_name": PROD, "default_branch": "main", "push": True,
                   "bare": str(bares[PROD])},
            TEST_REPO: {"id": 42, "full_name": TEST_REPO, "default_branch": "main", "push": True,
                        "bare": str(bares[TEST_REPO])},
        },
        "open_prs": [],
        "created_prs": [],
    }
    state_file = tmp_path / "gh_state.json"
    state_file.write_text(json.dumps(state, indent=2), "utf-8")
    return World(tmp_path, pkg, state_file, bares, fakebin, systemp, gitconfig)


def assert_no_external_write(w: World, res: Result) -> None:
    assert w.delivery_branches(PROD) == [], res.output
    assert w.delivery_branches(TEST_REPO) == [], res.output
    assert w.state()["created_prs"] == [], res.output
    assert w.main_tree(PROD) in (BASE_TREE, RESULT_TREE)
    assert res.leftovers == [], res.output


def assert_delivered(w: World, repo: str, res: Result, platform_word: str) -> None:
    assert res.status == "PR_OPEN", res.output
    assert res.code == 0
    branches = w.delivery_branches(repo)
    assert len(branches) == 1, res.output
    branch = branches[0]
    assert branch.startswith(BRANCH_PREFIX + "dev-one-")
    bare = str(w.bares[repo])
    assert git("--git-dir", bare, "rev-parse", f"{branch}^{{tree}}") == RESULT_TREE
    assert git("--git-dir", bare, "rev-parse", f"{branch}^") == git("--git-dir", bare, "rev-parse", "main")
    author = git("--git-dir", bare, "log", "-1", "--format=%an|%ae|%cn|%ce", branch)
    assert author == "Dev One|1234567+Dev-One@users.noreply.github.com|Dev One|1234567+Dev-One@users.noreply.github.com"
    message = git("--git-dir", bare, "log", "-1", "--format=%B", branch)
    assert message.strip() == COMMIT_MESSAGE.strip()
    assert w.main_tree(repo) == BASE_TREE  # main never touched
    pr = w.state()["created_prs"][0]
    assert pr["title"] == TITLE
    assert pr["headRefName"] == branch
    expected_body = (w.pkg / "package" / "pr_body.md").read_text("utf-8")
    assert pr["body"].startswith(expected_body.rstrip("\n") + "\n\n---\nTeslim eden: @Dev-One\n")
    assert f"Teslim yöntemi: otomatik teslim scripti ({platform_word}" in pr["body"]
    assert res.leftovers == [], "temporary clone was not cleaned up"


def _platform_word(kind: str) -> str:
    if kind == "ps":
        return "Windows"
    return "MINGW" if IS_WINDOWS else "macOS"


# =============================================================================== happy paths
@pytest.mark.parametrize("kind", KINDS)
def test_prod_delivery_opens_pr_without_touching_main(world: World, kind: str) -> None:
    res = world.run(kind, "PROD", ["E"])
    assert_delivered(world, PROD, res, _platform_word(kind))
    assert world.delivery_branches(TEST_REPO) == []
    assert "auto" not in " ".join(" ".join(c) for c in world.state()["calls"]).lower()


@pytest.mark.parametrize("kind", KINDS)
def test_test_mode_delivers_only_to_entered_repo(world: World, kind: str) -> None:
    res = world.run(kind, "TEST", [f"https://github.com/{TEST_REPO}", "E"])
    assert_delivered(world, TEST_REPO, res, _platform_word(kind))
    assert world.delivery_branches(PROD) == []


@pytest.mark.skipif(not IS_WINDOWS, reason="needs both Windows PowerShell and bash")
def test_windows_and_mac_runners_produce_identical_result(world: World, tmp_path: Path) -> None:
    ps = world.run("ps", "PROD", ["E"])
    assert ps.status == "PR_OPEN", ps.output
    # second world state for the bash runner: drop the PR/branch created by PowerShell
    first_branch = world.delivery_branches(PROD)[0]
    git("--git-dir", str(world.bares[PROD]), "update-ref", "-d", f"refs/heads/{first_branch}")
    ps_pr = world.state()["created_prs"][0]
    world.update(open_prs=[], created_prs=[])
    sh = world.run("sh", "PROD", ["E"])
    assert sh.status == "PR_OPEN", sh.output
    sh_pr = world.state()["created_prs"][0]
    sh_branch = world.delivery_branches(PROD)[0]
    assert git("--git-dir", str(world.bares[PROD]), "rev-parse", f"{sh_branch}^{{tree}}") == RESULT_TREE
    assert ps_pr["title"] == sh_pr["title"]
    strip = lambda b: b.split("\nTeslim yöntemi:")[0]  # noqa: E731 - platform label differs only
    assert strip(ps_pr["body"]) == strip(sh_pr["body"])


@pytest.mark.skipif(IS_WINDOWS, reason="macOS/Unix only: executes the .command launcher directly")
def test_command_launcher_is_executable_and_delivers(world: World) -> None:
    """Runs TESLIM_ET.command itself (exec bit from the ZIP + `cd "$(dirname "$0")"`)."""
    launcher = world.pkg / "TESLIM_ET.command"
    assert os.access(launcher, os.X_OK), "launcher lost its executable bit"
    p = subprocess.run([str(launcher)], input=b"E\n\n", capture_output=True, env=world.env("sh"),
                       timeout=180)
    out = (p.stdout + p.stderr).decode("utf-8", errors="replace")
    assert "SONUÇ: PR_OPEN" in out, out
    assert len(world.delivery_branches(PROD)) == 1


# =============================================================================== idempotency
@pytest.mark.parametrize("kind", KINDS)
def test_second_run_does_not_create_duplicate_pr(world: World, kind: str) -> None:
    assert world.run(kind, "PROD", ["E"]).status == "PR_OPEN"
    res = world.run(kind, "PROD", ["E"])
    assert res.status == "PR_ALREADY_OPEN", res.output
    assert len(world.delivery_branches(PROD)) == 1
    assert len(world.state()["created_prs"]) == 1


@pytest.mark.parametrize("kind", KINDS)
def test_already_merged_package_does_nothing(world: World, kind: str) -> None:
    repo, _, result_commit = source_repo()
    git("-C", str(repo), "push", "-q", "-f", str(world.bares[PROD]), f"{result_commit}:refs/heads/main")
    res = world.run(kind, "PROD", ["E"])
    assert res.status == "ALREADY_MERGED", res.output
    assert res.code == 0
    assert_no_external_write(world, res)


# =============================================================================== target safety
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/Yaman-A-E/gitpulse-ai",
        "https://github.com/Yaman-A-E/gitpulse-ai.git",
        "https://github.com/yaman-a-e/GITPULSE-AI/",
        "  https://github.com/Yaman-A-E/gitpulse-ai  ",
    ],
)
def test_test_mode_rejects_prod_in_any_spelling(world: World, kind: str, url: str) -> None:
    res = world.run(kind, "TEST", [url, "E"])
    assert res.status == "BLOCKED", res.output
    assert "PROD" in res.output
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_test_mode_rejects_repo_that_resolves_to_prod(world: World, kind: str) -> None:
    s = world.state()
    s["repos"]["Old/renamed"] = dict(s["repos"][PROD])  # e.g. a redirect to the PROD repo
    world.state_file.write_text(json.dumps(s), "utf-8")
    res = world.run(kind, "TEST", ["https://github.com/Old/renamed", "E"])
    assert res.status == "BLOCKED", res.output
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:Tester/test-repo.git",
        "https://evil.example/Tester/test-repo",
        "https://github.com/Tester/test-repo/tree/main",
        "https://user:pw@github.com/Tester/test-repo",
        "https://github.com/Tester/test-repo?x=1",
        "https://github.com/Tester/test-repo#frag",
        "http://github.com/Tester/test-repo",
        "https://github.com/Tester/..",
        "C:\\repos\\test-repo",
        "$(whoami)",
        "",
    ],
)
def test_test_mode_rejects_invalid_urls(world: World, kind: str, url: str) -> None:
    res = world.run(kind, "TEST", [url, "E"])
    assert res.status == "BLOCKED", res.output
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_prod_identity_mismatch_blocks(world: World, kind: str) -> None:
    world.set_repo(PROD, id=999)
    res = world.run(kind, "PROD", ["E"])
    assert res.status == "BLOCKED" and "1465726939" in res.output, res.output
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_missing_push_permission_blocks(world: World, kind: str) -> None:
    world.set_repo(PROD, push=False)
    res = world.run(kind, "PROD", ["E"])
    assert res.status == "BLOCKED" and "collaborator" in res.output, res.output
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_out_of_order_delivery_blocks(world: World, kind: str, tmp_path: Path) -> None:
    clone = tmp_path / "other"
    git("clone", "-q", str(world.bares[PROD]), str(clone))
    (clone / "README.md").write_text("changed by someone else\n", "utf-8")
    git("-C", str(clone), "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qam", "other")
    git("-C", str(clone), "push", "-q", "origin", "HEAD:main")
    res = world.run(kind, "PROD", ["E"])
    assert res.status == "BLOCKED" and "sırayla" in res.output, res.output
    assert world.delivery_branches(PROD) == []
    assert world.state()["created_prs"] == []


@pytest.mark.parametrize("kind", KINDS)
def test_empty_test_repo_requires_bootstrap(world: World, kind: str, tmp_path: Path) -> None:
    empty = make_bare(tmp_path, "Tester/empty", None)
    s = world.state()
    s["repos"]["Tester/empty"] = {"id": 77, "full_name": "Tester/empty", "default_branch": "main",
                                  "push": True, "bare": str(empty)}
    world.state_file.write_text(json.dumps(s), "utf-8")
    res = world.run(kind, "TEST", ["https://github.com/Tester/empty", "E"])
    assert res.status == "BLOCKED" and "boş" in res.output, res.output


# =============================================================================== user consent
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("answer", ["H", "", "hayir", "x"])
def test_declining_final_confirmation_sends_nothing(world: World, kind: str, answer: str) -> None:
    res = world.run(kind, "PROD", [answer])
    assert res.status == "BLOCKED", res.output
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_login_flow_declined_and_accepted(world: World, kind: str) -> None:
    world.update(logged_in=False)
    res = world.run(kind, "PROD", ["H"])
    assert res.status == "BLOCKED" and "giriş" in res.output.lower(), res.output
    assert_no_external_write(world, res)
    res = world.run(kind, "PROD", ["E", "E"])
    assert res.status == "PR_OPEN", res.output


@pytest.mark.parametrize("kind", KINDS)
def test_failed_login_blocks(world: World, kind: str) -> None:
    world.update(logged_in=False, login_will_succeed=False)
    res = world.run(kind, "PROD", ["E", "E"])
    assert res.status == "BLOCKED", res.output
    assert_no_external_write(world, res)


# =============================================================================== package integrity
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("target", ["package/commits.mbox", "runners/package.conf", "package/commit_message.txt"])
def test_tampered_package_is_refused_before_any_github_call(world: World, kind: str, target: str) -> None:
    f = world.pkg / target
    f.write_bytes(f.read_bytes() + b"\n")
    res = world.run(kind, "PROD", ["E"])
    assert res.status == "BLOCKED" and "bozulmuş" in res.output, res.output
    assert world.state().get("calls", []) == []  # no gh call at all
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_unexpected_extra_file_is_refused(world: World, kind: str) -> None:
    (world.pkg / "package" / "extra.patch").write_text("x", "utf-8")
    res = world.run(kind, "PROD", ["E"])
    assert res.status == "BLOCKED" and "beklenmeyen" in res.output, res.output
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_finder_or_explorer_metadata_files_are_ignored(world: World, kind: str) -> None:
    (world.pkg / ".DS_Store").write_bytes(b"\x00\x01")
    (world.pkg / "package" / "Thumbs.db").write_bytes(b"\x00")
    assert world.run(kind, "PROD", ["E"]).status == "PR_OPEN"


# =============================================================================== tool installation
def _fake_pm(world: World, kind: str, succeed: bool) -> Path:
    """Fake winget/brew that 'installs' gh by copying the fake gh into an (initially empty)
    directory that is already on PATH."""
    target = world.root / "installed_bin"
    target.mkdir(exist_ok=True)
    pm = world.root / "pm_bin"
    pm.mkdir(exist_ok=True)
    log = world.root / "pm_calls.txt"
    if kind == "ps":
        copy = f'copy /Y "{world.fakebin}\\gh.cmd" "{target}\\gh.cmd" >nul\r\n' if succeed else ""
        rc = "0" if succeed else "1"
        (pm / "winget.cmd").write_text(f'@echo off\r\necho %* >> "{log}"\r\n{copy}exit /b {rc}\r\n',
                                       encoding="ascii")
    else:
        copy = f'cp "{posix(world.fakebin)}/gh" "{posix(target)}/gh"\n' if succeed else ""
        rc = "0" if succeed else "1"
        (pm / "brew").write_bytes(
            (f'#!/bin/sh\necho "$@" >> "{posix(log)}"\n'
             f'if [ "$1" = "--prefix" ]; then echo "{posix(world.root)}/nobrew"; exit 0; fi\n'
             f"{copy}exit {rc}\n").encode()
        )
        (pm / "brew").chmod(0o755)
    world.extra_path = [target, pm]
    world.gh_available = False
    return log


STANDARD_BREW = [Path("/opt/homebrew/bin/brew"), Path("/usr/local/bin/brew")]


@pytest.mark.parametrize("kind", KINDS)
def test_missing_gh_without_package_manager_stops_with_official_links(world: World, kind: str) -> None:
    # The runner deliberately also finds Homebrew at its standard install paths (not only via
    # PATH). Where a real Homebrew exists there (e.g. GitHub macOS runners) "no package
    # manager" cannot be simulated; answering E would perform a real install.
    if kind == "sh" and not IS_WINDOWS and any(p.exists() for p in STANDARD_BREW):
        pytest.skip("real Homebrew present at a standard path on this machine")
    world.gh_available = False
    res = world.run(kind, "PROD", ["H"])
    assert res.status == "BLOCKED", res.output
    assert "https://cli.github.com/" in res.output
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_missing_gh_install_declined_installs_nothing(world: World, kind: str) -> None:
    log = _fake_pm(world, kind, succeed=True)
    res = world.run(kind, "PROD", ["H"])
    assert res.status == "BLOCKED" and "NO INSTALL" in res.output, res.output
    assert not log.exists()
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_missing_gh_install_failure_stops(world: World, kind: str) -> None:
    log = _fake_pm(world, kind, succeed=False)
    res = world.run(kind, "PROD", ["E"])
    assert res.status == "BLOCKED", res.output
    assert log.exists()
    assert_no_external_write(world, res)


@pytest.mark.parametrize("kind", KINDS)
def test_missing_gh_installed_with_consent_then_delivers(world: World, kind: str) -> None:
    log = _fake_pm(world, kind, succeed=True)
    res = world.run(kind, "PROD", ["E", "E"])
    assert res.status == "PR_OPEN", res.output
    calls = log.read_text("utf-8")
    if kind == "ps":
        assert "--id GitHub.cli --exact --source winget" in calls
        assert "Git.Git" not in calls  # only the missing tool is installed
    else:
        assert "install gh" in calls and "git" not in calls.split("install", 1)[1].split()


# =============================================================================== manual guide
def _manual_blocks(lang: str) -> list[str]:
    text = (PKG_SRC / "MANUEL_CLI_TALIMATLARI.md").read_text("utf-8")
    section = text.split("## A)")[1].split("## B)")[0] if lang == "powershell" else text.split("## B)")[1]
    return re.findall(rf"```{lang}\n(.*?)```", section, flags=re.S)


@pytest.mark.parametrize("kind", KINDS)
def test_manual_cli_guide_reaches_the_same_result_tree(world: World, kind: str) -> None:
    lang = "powershell" if kind == "ps" else "bash"
    blocks = _manual_blocks(lang)
    install_block = next(i for i, b in enumerate(blocks) if "winget install" in b or "brew install" in b)
    blocks = [b for i, b in enumerate(blocks) if i != install_block]
    script = "\n".join(blocks)
    if kind == "ps":
        script = re.sub(r'^\$PAKET = .*$', lambda _: f'$PAKET = "{world.pkg}"', script, flags=re.M)
        path = world.root / "manual.ps1"
        path.write_bytes(b"\xef\xbb\xbf" + script.encode("utf-8"))
        cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
    else:
        script = re.sub(r'^PAKET=.*$', lambda _: f'PAKET="{posix(world.pkg)}"', script, flags=re.M)
        path = world.root / "manual.sh"
        # macOS ships `shasum`; Git Bash (used to run this test on Windows) only has sha256sum.
        shim = 'if ! command -v shasum >/dev/null 2>&1; then shasum() { shift 2; sha256sum "$@"; }; fi\n'
        path.write_bytes(("set -e\n" + shim + script).encode("utf-8"))
        cmd = [str(BASH), posix(path)]
    p = subprocess.run(cmd, capture_output=True, env=world.env(kind), timeout=180)
    output = (p.stdout + p.stderr).decode("utf-8", errors="replace")
    branches = world.delivery_branches(PROD)
    assert branches == [BRANCH_PREFIX + "dev-one-manuel"], output
    bare = str(world.bares[PROD])
    assert git("--git-dir", bare, "rev-parse", f"{branches[0]}^{{tree}}") == RESULT_TREE
    assert git("--git-dir", bare, "log", "-1", "--format=%ae", branches[0]) == \
        "1234567+Dev-One@users.noreply.github.com"
    assert world.state()["created_prs"][0]["title"] == TITLE
    assert world.main_tree(PROD) == BASE_TREE
    assert MANIFEST["patch_sha256"] in output  # step 5 printed the expected digest
