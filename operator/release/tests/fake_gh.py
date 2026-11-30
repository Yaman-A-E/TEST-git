"""Fake GitHub CLI for delivery-runner tests (no network).

Only the exact command shapes used by the runners and the manual guide are supported;
anything else fails loudly (exit 99) so the runners and this fake cannot drift apart.
State lives in the JSON file named by FAKE_GH_STATE; repository content comes from local
bare repositories (paths in the state), so tree checks are real Git checks.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

STATE = Path(os.environ["FAKE_GH_STATE"])


def out(text: str) -> None:
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))


def err(text: str) -> None:
    sys.stderr.buffer.write((text + "\n").encode("utf-8"))


def load() -> dict[str, Any]:
    return json.loads(STATE.read_text("utf-8"))


def save(state: dict[str, Any]) -> None:
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")


def find_repo(state: dict[str, Any], name: str) -> dict[str, Any] | None:
    for key, repo in state["repos"].items():
        if key.lower() == name.lower():
            return repo
    return None


def jq_path(obj: Any, expr: str) -> str:
    if not expr.startswith("."):
        raise SystemExit(f"fake gh: unsupported jq {expr!r}")
    for part in [p for p in expr.split(".") if p]:
        obj = obj.get(part) if isinstance(obj, dict) else None
    if obj is None:
        return "null"
    if isinstance(obj, bool):
        return "true" if obj else "false"
    return str(obj)


def main_tree(repo: dict[str, Any]) -> str | None:
    bare = repo.get("bare")
    if not bare:
        return None
    r = subprocess.run(["git", "--git-dir", bare, "rev-parse", "--verify", "-q", "refs/heads/main^{tree}"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def opt(args: list[str], name: str) -> str:
    i = args.index(name)
    return args[i + 1]


def main(argv: list[str]) -> int:
    state = load()
    state.setdefault("calls", []).append(argv)
    save(state)

    if argv == ["--version"]:
        out("gh version 2.106.0 (fake)")
        return 0
    if argv[:2] == ["auth", "status"] and argv[2:] == ["--hostname", "github.com"]:
        return 0 if state.get("logged_in") else 1
    if argv == ["auth", "login", "--hostname", "github.com", "--web", "--git-protocol", "https"]:
        if state.get("login_will_succeed"):
            state["logged_in"] = True
            save(state)
            out("Logged in (fake)")
            return 0
        err("login failed (fake)")
        return 1
    if not state.get("logged_in") and argv[:1] in (["api"], ["pr"]):
        err("not logged in (fake)")
        return 4

    if argv[:1] == ["api"] and len(argv) == 4 and argv[2] == "--jq":
        path, expr = argv[1], argv[3]
        if path == "user":
            out(jq_path(state["user"], expr))
            return 0
        parts = path.split("/")
        if parts[0] == "repos" and len(parts) in (3, 5):
            repo = find_repo(state, f"{parts[1]}/{parts[2]}")
            if repo is None:
                err("HTTP 404: Not Found (fake)")
                return 1
            if len(parts) == 3:
                obj = {"id": repo["id"], "full_name": repo["full_name"],
                       "default_branch": repo.get("default_branch", "main"),
                       "permissions": {"push": repo.get("push", True)}}
                out(jq_path(obj, expr))
                return 0
            if parts[3:] == ["branches", "main"]:
                tree = main_tree(repo)
                if tree is None:
                    err("HTTP 404: Branch not found (fake)")
                    return 1
                out(jq_path({"commit": {"commit": {"tree": {"sha": tree}}}}, expr))
                return 0

    if argv[:2] == ["pr", "list"]:
        expected_tail = ["--state", "open", "--limit", "100", "--json", "headRefName,url",
                         "--jq", ".[] | .headRefName, .url"]
        if argv[2] == "--repo" and argv[4:] == expected_tail:
            for pr in state.get("open_prs", []):
                if pr["repo"].lower() == argv[3].lower():
                    out(pr["headRefName"])
                    out(pr["url"])
            return 0
        if argv[2] == "--repo" and argv[4:] == ["--state", "open"]:
            for pr in state.get("open_prs", []):
                if pr["repo"].lower() == argv[3].lower():
                    out(f"{pr['number']}\t{pr['title']}\t{pr['headRefName']}\tOPEN")
            return 0

    if argv[:2] == ["pr", "create"]:
        repo_name, base, head = opt(argv, "--repo"), opt(argv, "--base"), opt(argv, "--head")
        title, body_file = opt(argv, "--title"), opt(argv, "--body-file")
        repo = find_repo(state, repo_name)
        if repo is None or base != "main":
            err("pr create: bad repo/base (fake)")
            return 1
        r = subprocess.run(["git", "--git-dir", repo["bare"], "rev-parse", "--verify", "-q",
                            f"refs/heads/{head}"], capture_output=True)
        if r.returncode != 0:
            err("pr create: head branch not pushed (fake)")
            return 1
        number = len(state.get("created_prs", [])) + 1
        url = f"https://github.com/{repo['full_name']}/pull/{number}"
        body = Path(body_file).read_bytes().decode("utf-8")
        pr = {"repo": repo["full_name"], "number": number, "headRefName": head,
              "title": title, "body": body, "url": url}
        state.setdefault("created_prs", []).append(pr)
        state.setdefault("open_prs", []).append(pr)
        save(state)
        out(url)
        return 0

    if argv[:2] == ["pr", "view"]:
        for pr in state.get("created_prs", []):
            if pr["headRefName"] == argv[2]:
                out(json.dumps({"url": pr["url"], "state": "OPEN"}))
                return 0
        return 1

    err(f"fake gh: unsupported command {argv!r}")
    return 99


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
