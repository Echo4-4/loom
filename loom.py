#!/usr/bin/env python3
"""Loom - weave your branches. Local-first web UI for git."""
import argparse, base64, difflib, filecmp, hashlib, json, shutil, sys, os, re, secrets, shlex, subprocess, threading, time, webbrowser
import urllib.error, urllib.request
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlencode, urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe(24)

# Login with GitHub uses this GitHub App (device flow: no client secret, no private key).
# Point Loom at your own app with LOOM_GITHUB_CLIENT_ID and LOOM_GITHUB_APP_SLUG.
GITHUB_CLIENT_ID = os.environ.get("LOOM_GITHUB_CLIENT_ID") or "Iv23liKZ8eyQVXIi3l0g"
GITHUB_APP_SLUG = os.environ.get("LOOM_GITHUB_APP_SLUG") or "loom-by-echo404"
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    # Block DNS-rebinding (Host check) and require the token on every API call.
    host = request.headers.get("host", "").split(":")[0]
    if host not in ("127.0.0.1", "localhost"):
        return JSONResponse({"error": "bad host"}, status_code=403)
    if request.url.path.startswith("/api/"):
        sent = request.headers.get("x-loom-token", "")
        if not secrets.compare_digest(sent, TOKEN):
            return JSONResponse({"error": "bad token"}, status_code=401)
    return await call_next(request)


def run_git(args, cwd, timeout=60, extra_env=None, redact=(), stdin=None):
    t = time.time()
    # GIT_EDITOR=":" is a no-op in git's shell: commands that would open an editor
    # (rebase --continue, merge, squash) accept the default message instead of hanging.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_EDITOR": ":",
           "GIT_MERGE_AUTOEDIT": "no", **(extra_env or {})}
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, input=stdin,
                           text=True, timeout=timeout, env=env)
        out, err, code = p.stdout, p.stderr, p.returncode
    except subprocess.TimeoutExpired:
        out, err, code = "", "timed out after %ss" % timeout, 124
    except FileNotFoundError:
        out, err, code = "", "git is not installed (sudo apt install git)", 127
    for s in redact:
        if s:
            out, err = out.replace(s, "***"), err.replace(s, "***")
    r = {"command": "git " + shlex.join(args), "stdout": out, "stderr": err,
         "exit_code": code, "duration": round(time.time() - t, 3)}
    if code:
        h = explain(out + "\n" + err)
        if h:
            r["hint"] = h
    return r


def auth_env(token):
    """One-shot auth header for a network command. Never written to .git/config."""
    token = (token or "").strip()
    if not token:
        return {}, ()
    auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return ({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
             "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth}, (token, auth))


def git_net(args, cwd, token="", timeout=180):
    """A pasted token wins; otherwise the saved GitHub login (sent to github.com only)."""
    env, red = auth_env(token)
    if not env:
        env, red = login_git_env()
    return run_git(args, cwd, timeout, env, red)


# ---- Error doctor: turn git's errors into plain words and a one-click fix ----------
# Each rule: (regex, title, explanation, [fix ids]). The page maps fix ids to buttons.
DOCTOR = [
    (r"\(fetch first\)|non-fast-forward|Updates were rejected because the (tip of your current branch is behind|remote contains work)",
     "GitHub has commits you don't have",
     "The remote branch has commits that are not on your computer. This happens when you created the repo on GitHub "
     "with a README, licence or .gitignore, or pushed from somewhere else. Bring those commits in first, then push. "
     "Sync does it for you: it rebases your commits on top of the remote ones and pushes.",
     ["sync_rebase", "sync_merge"]),
    (r"Need to specify how to reconcile divergent branches|divergent branches",
     "Your branch and the remote have both moved on",
     "Git needs to know how to join them. Rebase puts your commits on top of the remote ones and keeps history "
     "straight. Merge keeps both histories and adds a merge commit. If you're not sure, pick rebase.",
     ["pull_rebase", "pull_merge"]),
    (r"refusing to merge unrelated histories",
     "The two histories have nothing in common",
     "Your local repo and the GitHub repo were started separately, for example a new GitHub repo with a README. "
     "Rebasing your commits on top of the remote ones joins them without a merge commit.",
     ["sync_rebase", "sync_merge"]),
    (r"has no upstream branch|no tracking information for the current branch|There is no tracking information",
     "This branch isn't linked to GitHub yet",
     "Push it once with 'set upstream' and later pushes and pulls will know where to go.",
     ["push_upstream"]),
    (r"src refspec .* does not match any",
     "Nothing to push on that branch",
     "Either you haven't made a commit yet, or the branch name differs from the one you're pushing "
     "(e.g. 'master' locally and 'main' on GitHub). Commit first, or check the branch name in the sidebar.",
     []),
    (r"Your local changes to the following files would be overwritten|You have unstaged changes|cannot (pull|rebase) with rebase|Please commit or stash them|contains uncommitted changes",
     "You have uncommitted changes in the way",
     "Commit them, or let Loom stash them for a moment while it rebases ('autostash'). They come back afterwards.",
     ["pull_rebase", "stash"]),
    (r"CONFLICT|could not apply|Merge conflict|fix conflicts and then commit|Resolve all conflicts|unmerged files|needs merge",
     "There are conflicts to resolve",
     "The same lines changed on both sides. Open the conflict resolver, pick a side for each block (or edit it), "
     "then Continue. Abort puts everything back the way it was.",
     ["open_conflicts", "abort_op"]),
    (r"Please tell me who you are|unable to auto-detect email address|empty ident name",
     "Git doesn't know your name yet",
     "Every commit records an author. Set your name and email once for this repo.",
     ["set_identity"]),
    (r"Authentication failed|could not read Username|terminal prompts disabled|Invalid username or password|HTTP Basic: Access denied",
     "GitHub needs you to sign in",
     "Log in with GitHub (top bar), or paste a personal access token in the token box (Help, then Push over HTTPS), "
     "and try again. A pasted token is only used for that command and is never saved.",
     ["login", "focus_token"]),
    (r"without .?workflows?.? (scope|permission)",
     "This push changes a GitHub Actions workflow",
     "GitHub needs extra permission to change files in .github/workflows. A classic token needs the 'workflow' "
     "scope; a fine-grained token needs 'Workflows: Read and write'; Login with GitHub needs the app to have "
     "'Workflows: Read and write'. Update it on GitHub and push again: your commit is safe.",
     ["focus_token"]),
    (r"Permission to .* denied|The requested URL returned error: 403|write access to repository not granted",
     "The token can't write to this repo",
     "Give the token 'Contents: Read and write' (and 'Pull requests: Read and write' for PRs) for this repository.",
     ["focus_token"]),
    (r"'origin' does not appear to be a git repository|No such remote 'origin'|No configured push destination",
     "There's no GitHub remote yet",
     "Paste your repo's https URL in the Remote box and click Set.",
     ["focus_remote"]),
    (r"not a git repository",
     "This folder isn't a git repo yet",
     "Click Init to start tracking it.",
     ["init"]),
    (r"No rebase in progress|There is no merge to abort|no cherry-pick or revert in progress",
     "Nothing to continue",
     "There isn't an operation in progress any more.",
     []),
    (r"nothing to commit|no changes added to commit",
     "Nothing to commit",
     "Stage some files first (+ next to a file, or Add all).",
     []),
    (r"GH001|exceeds GitHub's file size limit|this exceeds .* file size limit",
     "A file is too big for GitHub",
     "GitHub rejects files over 100 MB. Remove it from the commit (and add it to .gitignore) or use Git LFS.",
     []),
    (r"You are not currently on a branch|HEAD detached",
     "You're not on a branch (detached HEAD)",
     "Create a branch here with the + box in the sidebar to keep your work, or switch to an existing branch.",
     []),
]


def explain(text):
    for pat, title, body, fixes in DOCTOR:
        if re.search(pat, text):
            return {"title": title, "text": body, "fixes": fixes}
    return None


SIMPLE = {
    "status": ["status", "--porcelain=v1", "-b"],
    "log": ["log", "--graph", "--oneline", "--decorate", "--all", "-n", "60"],
    "branches": ["branch", "--format=%(HEAD)|%(refname:short)"],
    "remote_branches": ["for-each-ref", "--format=%(refname)", "refs/remotes"],
    "add_all": ["add", "-A"],
    "fetch": ["fetch", "--all", "--prune"],
    "pull": ["pull"],
    "stash": ["stash", "push", "-u"],
    "stash_pop": ["stash", "pop"],
    "origin": ["config", "--get", "remote.origin.url"],
    "ls": ["ls-files", "-z", "-co", "--exclude-standard"],
    "graphlog": ["log", "--all", "--date-order", "-n", "200", "--format=%H%x1f%P%x1f%D%x1f%s%x1f%an%x1f%ar"],
    "reflog": ["reflog", "-n", "60", "--format=%H%x1f%gd%x1f%gs%x1f%ar"],
}


def need(v, what):
    v = (v or "").strip()
    if not v or v.startswith("-"):
        raise HTTPException(400, f"invalid {what}")
    return v


def build(action, a):
    if action in SIMPLE:
        return SIMPLE[action]
    if action == "init":
        return ["init", "-b", (a.get("branch") or "main").strip()]
    if action == "add":
        return ["add", "--", need(a.get("file"), "file")]
    if action == "unstage":
        return ["restore", "--staged", "--", need(a.get("file"), "file")]
    if action == "commit":
        return ["commit", "-m", need(a.get("message"), "message")]
    if action == "diff":
        return ["diff", "--no-color"] + (["--staged"] if a.get("staged") else []) + ["--", need(a.get("file"), "file")]
    if action == "show":
        return ["show", "--stat", "--format=fuller", "--no-color", need(a.get("hash"), "hash")]
    if action == "switch":
        return ["switch", need(a.get("branch"), "branch")]
    if action == "new_branch":
        return ["switch", "-c", need(a.get("branch"), "branch")]
    if action == "push":
        if a.get("upstream"):
            return ["push", "-u", "origin", need(a.get("branch"), "branch")]
        return ["push"]
    # pull with an explicit strategy (no more "how to reconcile divergent branches")
    if action in ("pull_rebase", "pull_merge", "pull_ff"):
        mode = {"pull_rebase": ["--rebase", "--autostash"], "pull_merge": ["--no-rebase", "--no-edit"],
                "pull_ff": ["--ff-only"]}[action]
        tail = ["origin", need(a.get("branch"), "branch")] if a.get("branch") and not a.get("has_upstream") else []
        return ["pull", *mode, *tail]
    if action == "rebase":
        return ["rebase", "--autostash", need(a.get("onto"), "branch")]
    if action == "merge":
        extra = ["--allow-unrelated-histories"] if a.get("unrelated") else []
        return ["merge", "--no-edit", *extra, need(a.get("branch"), "branch")]
    if action == "push_force":   # after an interactive rebase rewrote already-pushed commits
        return ["push", "--force-with-lease"]
    if action == "delete_branch":
        return ["branch", "-D" if a.get("force") else "-d", need(a.get("branch"), "branch")]
    if action == "delete_remote_branch":
        return ["push", "origin", "--delete", need(a.get("branch"), "branch")]
    if action == "use_side":  # conflict: take one whole side of a file
        side = {"ours": "--ours", "theirs": "--theirs"}.get(a.get("side"))
        if not side:
            raise HTTPException(400, "side must be ours or theirs")
        return ["checkout", side, "--", need(a.get("file"), "file")]
    if action == "mark_resolved":
        return ["add", "--", need(a.get("file"), "file")]
    if action == "resolve_delete":
        return ["rm", "--", need(a.get("file"), "file")]
    if action == "show_base":   # rewrite conflict markers with the common-ancestor section
        return ["checkout", "--conflict=diff3", "--", need(a.get("file"), "file")]
    # ---- buttons for things you'd otherwise type --------------------------------
    if action == "amend":     # fold the staged changes (and/or a new message) into the last commit
        msg = (a.get("message") or "").strip()
        return ["commit", "--amend", *(["-m", msg] if msg else ["--no-edit"])]
    if action in ("revert", "cherry_pick"):
        h = commit_id(a.get("hash"))
        mainline = ["-m", "1"] if a.get("merge") else []
        return (["revert", "--no-edit"] if action == "revert" else ["cherry-pick"]) + mainline + [h]
    if action == "branch_at":
        return ["branch", need(a.get("branch"), "branch"), commit_id(a.get("hash"))]
    if action == "reset_soft":   # undo the last commit but keep its changes staged
        return ["reset", "--soft", "HEAD~1"]
    # ---- tags --------------------------------------------------------------------
    if action == "tag_create":
        t = tag_name(a.get("tag"))
        at = [commit_id(a["hash"])] if a.get("hash") else []
        msg = (a.get("message") or "").strip()
        return ["tag", *(["-a", t, "-m", msg] if msg else [t]), *at]
    if action == "tag_delete":
        return ["tag", "-d", tag_name(a.get("tag"))]
    if action == "tag_push":
        return ["push", "origin", "refs/tags/" + tag_name(a.get("tag"))]
    if action == "tag_push_all":
        return ["push", "origin", "--tags"]
    if action == "tag_delete_remote":
        return ["push", "origin", "--delete", "refs/tags/" + tag_name(a.get("tag"))]
    # ---- stashes -----------------------------------------------------------------
    if action == "stash_list":
        return ["stash", "list", "--format=%gd%x1f%gs%x1f%cr%x1f%H"]
    if action == "stash_push":
        msg = (a.get("message") or "").strip()
        return ["stash", "push", *(["-u"] if a.get("untracked", True) else []),
                *(["--keep-index"] if a.get("keep_index") else []), *(["-m", msg] if msg else [])]
    if action in ("stash_show", "stash_apply", "stash_pop_ref", "stash_drop"):
        ref = stash_ref(a.get("ref"))
        return {"stash_show": ["stash", "show", "-p", "--include-untracked", "--no-color", ref],
                "stash_apply": ["stash", "apply", ref], "stash_pop_ref": ["stash", "pop", ref],
                "stash_drop": ["stash", "drop", ref]}[action]
    if action == "stash_branch":
        return ["stash", "branch", need(a.get("branch"), "branch"), stash_ref(a.get("ref"))]
    if action == "raw":  # command bar: "git log --oneline -10"
        parts = shlex.split(a.get("cmd", ""))
        if parts and parts[0] == "git":
            parts = parts[1:]
        if not parts or parts[0].startswith("-"):
            raise HTTPException(400, "give me a git subcommand")
        return parts
    raise HTTPException(400, "unknown action")


def commit_id(v):
    v = (v or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{4,40}", v):
        raise HTTPException(400, "invalid commit")
    return v


def stash_ref(v):
    v = (v or "").strip()
    if not re.fullmatch(r"stash@\{\d+\}", v):
        raise HTTPException(400, "invalid stash")
    return v


class Req(BaseModel):
    path: str
    action: str
    args: dict = {}


NET = {"fetch", "pull", "pull_rebase", "pull_merge", "pull_ff", "push", "push_force", "delete_remote_branch",
       "tag_push", "tag_push_all", "tag_delete_remote"}


def repo_dir(path):
    p = Path(path).expanduser()
    if not p.is_dir():
        raise HTTPException(400, "not a directory: " + path)
    return str(p.resolve())


@app.post("/api/run")
def run(r: Req):
    cwd, a = repo_dir(r.path), r.args
    if r.action == "set_remote":
        url = need(a.get("url"), "url")
        if not url.startswith(("https://", "git@", "ssh://")):
            raise HTTPException(400, "use an https:// URL")
        has = run_git(["remote", "get-url", "origin"], cwd)["exit_code"] == 0
        return run_git(["remote", "set-url" if has else "add", "origin", url], cwd)
    if r.action == "set_identity":
        name, email = need(a.get("name"), "name"), need(a.get("email"), "email")
        res = run_git(["config", "user.name", name], cwd)
        return res if res["exit_code"] else run_git(["config", "user.email", email], cwd)
    if r.action == "push_https":       # kept for older pages: same as push with a token
        return git_net(build("push", a), cwd, need(a.get("token"), "token"))
    if r.action in ("op_continue", "op_skip", "op_abort"):
        op = repo_state(cwd)["op"]
        if not op:
            return {"command": "(nothing in progress)", "stdout": "", "exit_code": 1, "duration": 0,
                    "stderr": "No rebase, merge or cherry-pick is in progress.", "hint": explain("No rebase in progress")}
        verb = r.action[3:]
        if op == "merge" and verb == "continue":   # merge --continue needs git 2.12+, commit works everywhere
            return run_git(["commit", "--no-edit"], cwd)
        if verb == "skip" and op == "merge":
            raise HTTPException(400, "a merge can't skip; resolve or abort it")
        return run_git([op, "--" + verb], cwd)
    if r.action in ("stage_hunk", "unstage_hunk", "discard_hunk"):
        return hunk_apply(cwd, r.action, a)
    args = build(r.action, a)
    if args[0] == "commit" and not a.get("allow_secrets"):      # Commit, Amend, and `git commit` typed in the bar
        found = scan_staged(cwd)
        if found:
            return blocked(found, "git " + shlex.join(args))
    if r.action in NET:
        return git_net(args, cwd, a.get("token", ""))
    res = run_git(args, cwd)
    if r.action == "stash_show" and res["exit_code"] and "include-untracked" in res["stderr"]:
        res = run_git([x for x in args if x != "--include-untracked"], cwd)      # git older than 2.32
    return res


# ---- Repository state: rebase / merge / cherry-pick in progress, conflicts ----------
def git_path(cwd, name):
    r = run_git(["rev-parse", "--git-path", name], cwd)
    return (Path(cwd) / r["stdout"].strip()) if not r["exit_code"] else None


def rd(p):
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def short_ref(ref):
    return re.sub(r"^refs/(heads|remotes)/", "", ref or "")


def repo_state(cwd):
    """What is git in the middle of, and which files are conflicted?"""
    out = {"op": None, "step": None, "onto": None, "head_name": None, "conflicts": []}
    rm, ra = git_path(cwd, "rebase-merge"), git_path(cwd, "rebase-apply")
    if rm and rm.is_dir():
        out.update(op="rebase", head_name=short_ref(rd(rm / "head-name")), onto=rd(rm / "onto")[:7],
                   step=f"{rd(rm / 'msgnum')}/{rd(rm / 'end')}")
    elif ra and ra.is_dir() and not (ra / "applying").exists():
        out.update(op="rebase", head_name=short_ref(rd(ra / "head-name")), onto=rd(ra / "onto")[:7],
                   step=f"{rd(ra / 'next')}/{rd(ra / 'last')}")
    else:
        for f, op in (("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
            p = git_path(cwd, f)
            if p and p.exists():
                out["op"] = op
                if op == "merge":
                    m = re.search(r"(?:branch|commit) '([^']+)'", rd(git_path(cwd, "MERGE_MSG") or Path("/nonexistent")))
                    out["onto"] = m.group(1) if m else rd(p)[:7]
                break
    s = run_git(["status", "--porcelain=v1", "-z"], cwd)
    if not s["exit_code"]:
        it = iter(s["stdout"].split("\0"))
        for e in it:
            xy = e[:2]
            if xy[:1] in ("R", "C"):
                next(it, None)            # renames carry the old path as an extra field
            if xy in ("DD", "AU", "UD", "UA", "DU", "AA", "UU"):
                out["conflicts"].append({"file": e[3:], "kind": xy})
    return out


class PathReq(BaseModel):
    path: str


@app.post("/api/state")
def state(r: PathReq):
    return repo_state(repo_dir(r.path))


# ---- Hunk and line staging ---------------------------------------------------------
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def split_diff(text):
    """git diff for ONE file -> (header lines, [hunk line lists])."""
    head, hunks = [], []
    for line in text.split("\n"):
        if line.startswith("@@"):
            hunks.append([line])
        elif hunks:
            hunks[-1].append(line)
        elif line:
            head.append(line)
    for h in hunks:                       # drop the trailing "" left by split
        while len(h) > 1 and h[-1] == "":
            h.pop()
    return head, hunks


def pick_lines(hunk, keep, reverse):
    """Rebuild a hunk that only carries the selected +/- lines.
    Forward (stage):   unselected '+' are dropped, unselected '-' become context.
    Reverse (unstage / discard): unselected '+' become context, unselected '-' are dropped."""
    out, emitted = [hunk[0]], True
    for i, line in enumerate(hunk[1:], 1):
        t = line[:1]
        if t == "\\":
            if emitted:
                out.append(line)
            continue
        emitted = True
        if t in "+-" and line and i not in keep:
            if (t == "+") != reverse:     # forward '+'  or reverse '-'  -> drop
                emitted = False
                continue
            line = " " + line[1:]         # forward '-' or reverse '+' -> context
        out.append(line)
    return out


def hunk_apply(cwd, action, a):
    f = need(a.get("file"), "file")
    staged = action == "unstage_hunk"
    d = run_git(["diff", "--no-color", "--no-ext-diff", *(["--cached"] if staged else []), "--", f], cwd)
    if d["exit_code"]:
        return d
    head, hunks = split_diff(d["stdout"])
    try:
        idx = int(a.get("hunk"))
        hunk = hunks[idx]
    except (TypeError, ValueError, IndexError):
        raise HTTPException(409, "the diff changed - refresh it and try again")
    if a.get("expect") and a["expect"] != hunk[0]:
        raise HTTPException(409, "the diff changed - refresh it and try again")
    lines = a.get("lines")
    reverse = action != "stage_hunk"
    if lines is not None:
        keep = {int(x) for x in lines}
        if not any(hunk[i][:1] in "+-" for i in keep if 0 < i < len(hunk)):
            raise HTTPException(400, "select at least one changed (+/-) line")
        hunk = pick_lines(hunk, keep, reverse)
    patch = "\n".join(head + hunk) + "\n"
    args = ["apply", "--recount", "--whitespace=nowarn"]
    if action == "stage_hunk":
        args.append("--cached")
    elif action == "unstage_hunk":
        args += ["--cached", "--reverse"]
    else:
        args.append("--reverse")       # discard: undo the change in the working tree
    res = run_git(args + ["-"], cwd, stdin=patch)
    res["command"] = f"git {' '.join(args)}  ({'line selection of ' if lines is not None else ''}hunk {idx + 1} of {f})"
    return res


# ---- Conflict resolver --------------------------------------------------------------
class CFileReq(BaseModel):
    path: str
    file: str


def inside(cwd, rel):
    root = Path(cwd)
    f = (root / (rel or "")).resolve()
    if not rel or not f.is_relative_to(root) or ".git" in Path(rel).parts:
        raise HTTPException(400, "file is outside the repo")
    return f


def parse_conflicts(text):
    """Split a file with <<<<<<< / ||||||| / ======= / >>>>>>> markers into parts."""
    parts, cur, blk, mode = [], [], None, None
    for line in text.splitlines(True):
        s = line.rstrip("\r\n")
        if mode is None and s.startswith("<<<<<<<"):
            if cur:
                parts.append({"t": "text", "text": "".join(cur)})
            cur, blk, mode = [], {"t": "conflict", "ours": "", "base": None, "theirs": "",
                                  "ours_label": s[7:].strip(), "theirs_label": ""}, "ours"
        elif mode == "ours" and s.startswith("|||||||"):
            blk["base"], mode = "", "base"
        elif mode in ("ours", "base") and s.startswith("=======") and s.strip("=") == "":
            mode = "theirs"
        elif mode == "theirs" and s.startswith(">>>>>>>"):
            blk["theirs_label"] = s[7:].strip()
            parts.append(blk)
            blk, mode = None, None
        elif mode:
            blk[mode] += line
        else:
            cur.append(line)
    if mode:  # unterminated marker: treat the rest as plain text
        return [{"t": "text", "text": text}]
    if cur:
        parts.append({"t": "text", "text": "".join(cur)})
    return parts


@app.post("/api/conflict_file")
def conflict_file(r: CFileReq):
    cwd = repo_dir(r.path)
    f = inside(cwd, r.file)
    st = repo_state(cwd)
    if not f.is_file():
        return {"kind": "missing", "state": st}
    data = f.read_bytes()
    if b"\0" in data[:8000] or len(data) > MAX_DIFF:
        return {"kind": "binary", "state": st}
    text = data.decode("utf-8", "replace")
    return {"kind": "text", "parts": parse_conflicts(text), "base": hashlib.sha1(data).hexdigest(), "state": st}


class Resolve(BaseModel):
    path: str
    file: str
    content: str
    base: str


@app.post("/api/resolve")
def resolve(r: Resolve):
    """Write the resolved text and stage it (marks the conflict as resolved)."""
    cwd = repo_dir(r.path)
    f = inside(cwd, r.file)
    cur = f.read_bytes() if f.is_file() else b""
    if hashlib.sha1(cur).hexdigest() != r.base:
        raise HTTPException(409, "the file changed on disk since you opened it - reopen it")
    f.write_bytes(r.content.encode("utf-8"))
    return run_git(["add", "--", r.file], cwd)


GH = re.compile(r"^(?:(?:https?://)?(?:www\.)?github\.com[/:]|git@github\.com:)?([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/tree/([^/?#]+))?(?:[/?#].*)?$")


class Remote(BaseModel):
    url: str
    token: str = ""


def gh(path, token, method="GET", body=None, _retry=True):
    """GitHub REST call. A pasted token wins; otherwise the saved login is used."""
    pasted = (token or "").strip()
    token = pasted or GH_LOGIN.access_token()
    h = {"User-Agent": "loom", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        h["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    try:
        req = urllib.request.Request("https://api.github.com" + path, headers=h, data=data, method=method)
        with urllib.request.urlopen(req, timeout=20) as f:
            raw = f.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        if e.code == 401 and token and not pasted and _retry and GH_LOGIN.refresh(force=True):
            return gh(path, "", method, body, _retry=False)
        raise gh_error(e, from_login=bool(token and not pasted))
    except Exception as e:
        raise HTTPException(400, f"cannot reach GitHub: {e}")


def gh_error(e, from_login=False):
    """Turn GitHub's HTTP error into a short, plain message."""
    msg = ""
    try:
        j = json.load(e)
        msg = j.get("message", "")
        errs = [x.get("message") or x.get("code", "") for x in j.get("errors", []) if isinstance(x, dict)]
        if errs:
            msg += ": " + "; ".join(e2 for e2 in errs if e2)
    except Exception:
        pass
    base = {404: ("not found: Loom's GitHub App may not have access to this repo (Choose repositories to add it)"
                  if from_login else "not found (private repo? log in with GitHub or add a token with access to it)"),
            403: "GitHub refused (rate limit, or the token lacks permission)",
            401: "GitHub rejected the token",
            405: "GitHub can't do that right now",
            409: "conflict on GitHub",
            422: "GitHub couldn't process it"}.get(e.code, f"GitHub error {e.code}")
    return HTTPException(400, base + (" - " + msg if msg else ""))


# ---- Login with GitHub: GitHub App device flow --------------------------------------
# Plain functions and a class with no FastAPI in them, so other tools (Orcastrator)
# can import loom and reuse `GitHubLogin`. The routes further down are a thin layer.
#
# Tokens live in the system keychain (the `keyring` package), or in memory when there
# is no keychain. They are never written to settings.json, .git/config or a log, and
# never sent to the page. No client secret or private key is needed or used.
LOGIN_DEVICE_URL = "https://github.com/login/device/code"
LOGIN_TOKEN_URL = "https://github.com/login/oauth/access_token"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
TOKEN_HOSTS = {"github.com", "api.github.com"}      # the only hosts a login token is sent to


class LoginError(Exception):
    """code: offline | not_logged_in | unauthorized | not_found | forbidden | github | <GitHub's error code>."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


OFFLINE = "Can't reach GitHub. Check your internet connection and try again."


def login_post(url, fields, timeout=20):
    """POST a form to GitHub's login endpoints and return the JSON answer."""
    if urlsplit(url).hostname != "github.com":
        raise LoginError("github", "refusing to send login data outside github.com")
    req = urllib.request.Request(url, data=urlencode(fields).encode(), method="POST",
                                 headers={"Accept": "application/json", "User-Agent": "loom",
                                          "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            return json.loads(f.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)          # GitHub answers errors as JSON too
        except Exception:
            raise LoginError("github", f"GitHub answered {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise LoginError("offline", OFFLINE) from None


def login_api_get(path, token, timeout=20):
    """GET api.github.com with a login token. Errors become LoginError, never the token."""
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "User-Agent": "loom", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            return json.loads(f.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("message", "")
        except Exception:
            msg = ""
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found"}.get(e.code, "github")
        raise LoginError(code, msg or f"GitHub answered {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise LoginError("offline", OFFLINE) from None


class MemoryStore:
    kind = "memory"

    def __init__(self, note=""):
        self.note, self._v = note, None

    def get(self):
        return self._v

    def set(self, value):
        self._v = value

    def delete(self):
        self._v = None


NO_KEYCHAIN = ("No system keychain was found, so your GitHub login is kept in memory only. "
               "You'll need to log in again the next time Loom starts.")


class KeyringStore:
    """One JSON entry in the system keychain (macOS Keychain, Windows Credential Manager,
    Secret Service / KWallet on Linux)."""
    kind = "keychain"
    SERVICE, USER = "loom", "github-login"

    def __init__(self, kr):
        self.kr, self.note = kr, ""

    def get(self):
        return self.kr.get_password(self.SERVICE, self.USER)

    def set(self, value):
        self.kr.set_password(self.SERVICE, self.USER, value)

    def delete(self):
        try:
            self.kr.delete_password(self.SERVICE, self.USER)
        except Exception:
            pass                                     # nothing saved: fine


def make_store():
    """The keychain if there is a real one, else memory (with a note to show the user)."""
    try:
        import keyring
    except Exception:
        return MemoryStore("The keyring package isn't installed (pip install keyring), so your GitHub login "
                           "is kept in memory only. You'll need to log in again the next time Loom starts.")
    try:
        kr = keyring.get_keyring()
        backs = getattr(kr, "backends", None) or [kr]
        real = [b for b in backs if (getattr(b, "priority", 0) or 0) >= 1
                and not re.search(r"fail|null|plaintext|uncrypted", type(b).__module__ + type(b).__name__, re.I)]
    except Exception:
        real = []
    return KeyringStore(keyring) if real else MemoryStore(NO_KEYCHAIN)


class GitHubLogin:
    """GitHub App device flow: start() -> show user_code -> poll() until done.
    access_token() hands out a fresh token, refreshing it shortly before it expires."""
    REFRESH_EARLY = 300              # refresh this many seconds before expiry

    def __init__(self, client_id, app_slug="", store=None, post=login_post, api=login_api_get, clock=time.time):
        self.client_id, self.app_slug = client_id, app_slug
        self.store = store if store is not None else make_store()
        self.post, self.api, self.clock = post, api, clock
        self._lock = threading.RLock()            # guards _data / _flow
        self._refresh_lock = threading.Lock()     # one refresh at a time
        self._data, self._loaded, self._flow = None, False, None
        self.problem = ""                         # e.g. "your login expired, log in again"

    # -- storage ------------------------------------------------------------------
    def _load(self):
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = self.store.get()
            d = json.loads(raw) if raw else None
        except Exception:
            d = None
        if isinstance(d, dict) and d.get("access_token") and d.get("client_id") == self.client_id:
            self._data = d

    def _save(self, d):
        self._data = d
        try:
            self.store.set(json.dumps(d))
        except Exception:                          # keychain locked, missing or refused
            self.store = MemoryStore(NO_KEYCHAIN)
            self.store.set(json.dumps(d))

    def _drop(self, problem=""):
        self._data, self.problem = None, problem
        try:
            self.store.delete()
        except Exception:
            pass

    @property
    def install_url(self):
        return f"https://github.com/apps/{self.app_slug}/installations/new" if self.app_slug else ""

    # -- status (safe to show: no tokens) -------------------------------------------
    def status(self):
        with self._lock:
            self._load()
            d = self._data or {}
            return {"connected": bool(d), "login": d.get("login", ""), "name": d.get("name", ""),
                    "avatar_url": d.get("avatar_url", ""), "storage": self.store.kind,
                    "storage_note": getattr(self.store, "note", ""), "problem": self.problem,
                    "pending": self._flow is not None, "app_slug": self.app_slug,
                    "install_url": self.install_url, "configured": bool(self.client_id)}

    # -- device flow ------------------------------------------------------------------
    def start(self):
        """Ask GitHub for a code. Returns only what the page needs; device_code stays here."""
        if not self.client_id:
            raise LoginError("not_configured", "Login with GitHub isn't set up: no GitHub App client ID.")
        r = self.post(LOGIN_DEVICE_URL, {"client_id": self.client_id})
        if r.get("error") or not r.get("device_code"):
            raise LoginError(r.get("error") or "github", self._explain(r.get("error"), r.get("error_description")))
        now, interval = self.clock(), max(int(r.get("interval") or 5), 1)
        with self._lock:
            self._flow = {"device_code": r["device_code"], "expires_at": now + int(r.get("expires_in") or 900),
                          "interval": interval, "next_poll": now + interval}
        return {"user_code": r["user_code"], "verification_uri": r.get("verification_uri") or "https://github.com/login/device",
                "expires_in": int(r.get("expires_in") or 900), "interval": interval}

    def poll(self):
        """One step of the flow. status: idle | pending | ok | expired | denied | disabled | offline | error."""
        with self._lock:
            f, now = self._flow, self.clock()
            if not f:
                return {"status": "idle"}
            if now >= f["expires_at"]:
                self._flow = None
                return {"status": "expired", "message": self._explain("expired_token")}
            if now < f["next_poll"]:                    # respect GitHub's interval
                return {"status": "pending", "retry_in": round(f["next_poll"] - now, 1)}
            try:
                r = self.post(LOGIN_TOKEN_URL, {"client_id": self.client_id, "device_code": f["device_code"],
                                                "grant_type": DEVICE_GRANT})
            except LoginError as e:                     # keep the flow: the page retries
                f["next_poll"] = self.clock() + f["interval"]
                return {"status": "offline" if e.code == "offline" else "pending", "message": e.message,
                        "retry_in": f["interval"]}
            f["next_poll"] = self.clock() + f["interval"]
            if r.get("access_token"):
                self._flow = None
                self._finish(r)
                return {"status": "ok", **self._public_user()}
            err = r.get("error", "")
            if err == "authorization_pending":
                return {"status": "pending", "retry_in": f["interval"]}
            if err == "slow_down":
                f["interval"] = max(f["interval"] + 5, int(r.get("interval") or 0))
                f["next_poll"] = self.clock() + f["interval"]
                return {"status": "pending", "retry_in": f["interval"], "slowed": True}
            self._flow = None
            status = {"expired_token": "expired", "access_denied": "denied", "device_flow_disabled": "disabled"}.get(err, "error")
            return {"status": status, "message": self._explain(err, r.get("error_description"))}

    def cancel(self):
        with self._lock:
            had, self._flow = self._flow is not None, None
        return had

    def _finish(self, r):
        now, d = self.clock(), {"client_id": self.client_id}
        self._fill_tokens(d, r, now)
        try:
            u = self.api("/user", d["access_token"])
            d.update(login=u.get("login", ""), name=u.get("name") or "", avatar_url=u.get("avatar_url", ""), id=u.get("id"))
        except LoginError:
            pass                                       # logged in; the name shows up later
        self.problem = ""
        self._save(d)

    @staticmethod
    def _fill_tokens(d, r, now):
        d["access_token"] = r["access_token"]
        d["refresh_token"] = r.get("refresh_token") or ""
        d["expires_at"] = now + int(r["expires_in"]) if r.get("expires_in") else 0
        d["refresh_expires_at"] = now + int(r["refresh_token_expires_in"]) if r.get("refresh_token_expires_in") else 0

    def _public_user(self):
        d = self._data or {}
        return {"login": d.get("login", ""), "name": d.get("name", ""), "avatar_url": d.get("avatar_url", ""),
                "storage": self.store.kind, "storage_note": getattr(self.store, "note", "")}

    @staticmethod
    def _explain(err, desc=None):
        return {"expired_token": "The code expired before it was entered. Get a new code and try again.",
                "access_denied": "The login was cancelled on GitHub.",
                "device_flow_disabled": "Device login is turned off for this GitHub App. Its owner must tick "
                                        "'Enable Device Flow' in the app's settings on GitHub.",
                "incorrect_client_credentials": "GitHub doesn't know this app's client ID. Check LOOM_GITHUB_CLIENT_ID.",
                "unauthorized_client": "GitHub doesn't know this app's client ID. Check LOOM_GITHUB_CLIENT_ID.",
                }.get(err) or desc or f"GitHub refused the login ({err or 'unknown error'})."

    # -- tokens -----------------------------------------------------------------------
    def logout(self):
        with self._lock:
            self._flow = None
            self._load()
            self._drop()

    def access_token(self):
        """A usable token, or "" when not logged in. Never raises."""
        try:
            with self._lock:
                self._load()
                d = self._data
            if not d:
                return ""
            now = self.clock()
            if d.get("expires_at") and now >= d["expires_at"] - self.REFRESH_EARLY:
                if not self.refresh():
                    d = self._data
                    return d["access_token"] if d and now < d["expires_at"] else ""
                d = self._data
            return d["access_token"] if d else ""
        except Exception:
            return ""

    def refresh(self, force=False):
        """Swap the refresh token for new tokens. True if a usable token is saved."""
        with self._refresh_lock:
            with self._lock:
                self._load()
                d = self._data
            if not d:
                return False
            now = self.clock()
            if not force and (not d.get("expires_at") or now < d["expires_at"] - self.REFRESH_EARLY):
                return True                            # another request refreshed it already
            if not d.get("refresh_token") or (d.get("refresh_expires_at") and now >= d["refresh_expires_at"]):
                if force or (d.get("expires_at") and now >= d["expires_at"]):
                    with self._lock:
                        self._drop("Your GitHub login has expired. Log in again.")
                return False
            try:
                r = self.post(LOGIN_TOKEN_URL, {"client_id": self.client_id, "grant_type": "refresh_token",
                                                "refresh_token": d["refresh_token"]})
            except LoginError:
                return False                           # offline: keep the tokens and try later
            with self._lock:
                if r.get("access_token"):
                    nd = dict(d)
                    self._fill_tokens(nd, r, self.clock())
                    self._save(nd)                     # the new refresh token replaces the old one
                    self.problem = ""
                    return True
                self._drop("Your GitHub login has expired or was revoked. Log in again.")
                return False

    def call(self, path):
        """GET the API as the logged-in user, refreshing once on 401."""
        t = self.access_token()
        if not t:
            raise LoginError("not_logged_in", "Log in with GitHub first.")
        try:
            return self.api(path, t)
        except LoginError as e:
            if e.code == "unauthorized" and self.refresh(force=True):
                return self.api(path, self.access_token())
            if e.code == "unauthorized":
                with self._lock:
                    self._drop("GitHub no longer accepts your login. Log in again.")
            raise

    def repos(self, max_pages=20):
        """Every repo the user gave the app access to, across all installations."""
        insts, page = [], 1
        while page <= max_pages:
            j = self.call(f"/user/installations?per_page=100&page={page}")
            got = j.get("installations") or []
            insts += got
            if len(got) < 100:
                break
            page += 1
        repos, seen = [], set()
        for i in insts:
            page = 1
            while page <= max_pages:
                j = self.call(f"/user/installations/{int(i['id'])}/repositories?per_page=100&page={page}")
                got = j.get("repositories") or []
                for r in got:
                    if r.get("full_name") and r["full_name"] not in seen:
                        seen.add(r["full_name"])
                        repos.append({"full_name": r["full_name"], "private": bool(r.get("private")),
                                      "description": r.get("description") or "", "default_branch": r.get("default_branch", ""),
                                      "url": r.get("html_url", ""), "clone_url": r.get("clone_url", ""),
                                      "updated": r.get("pushed_at") or r.get("updated_at") or "",
                                      "owner": (r.get("owner") or {}).get("login", "")})
                if len(got) < 100:
                    break
                page += 1
        repos.sort(key=lambda r: r["updated"], reverse=True)
        return {"installations": [{"id": i["id"], "account": (i.get("account") or {}).get("login", ""),
                                   "selection": i.get("repository_selection", "")} for i in insts],
                "repos": repos, "install_url": self.install_url}


GH_LOGIN = GitHubLogin(GITHUB_CLIENT_ID, GITHUB_APP_SLUG)


def login_git_env():
    """Auth for git from the saved login, scoped to https://github.com/ so git never
    sends it to another host (git matches the remote URL against the config key)."""
    t = GH_LOGIN.access_token()
    if not t:
        return {}, ()
    auth = base64.b64encode(f"x-access-token:{t}".encode()).decode()
    return ({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
             "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth}, (t, auth))


# routes: thin wrappers around GH_LOGIN
def _login_http(e):
    return HTTPException(400, e.message)


@app.get("/api/gh/login/status")
def gh_login_status():
    return GH_LOGIN.status()


@app.post("/api/gh/login/start")
def gh_login_start():
    try:
        return GH_LOGIN.start()
    except LoginError as e:
        raise _login_http(e)


@app.post("/api/gh/login/poll")
def gh_login_poll():
    return GH_LOGIN.poll()


@app.post("/api/gh/login/cancel")
def gh_login_cancel():
    return {"cancelled": GH_LOGIN.cancel()}


@app.post("/api/gh/login/logout")
def gh_login_logout():
    GH_LOGIN.logout()
    return {"ok": True, "revoke_url": "https://github.com/settings/apps/authorizations"}


@app.get("/api/gh/login/repos")
def gh_login_repos():
    try:
        return GH_LOGIN.repos()
    except LoginError as e:
        raise _login_http(e)


@app.post("/api/remote")
def remote(r: Remote):
    m = GH.match(r.url.strip())
    if not m:
        raise HTTPException(400, "that doesn't look like a GitHub repo link")
    o, n, br = m.groups()
    info = gh(f"/repos/{o}/{n}", r.token)
    br = br or info["default_branch"]
    t = gh(f"/repos/{o}/{n}/git/trees/{quote(br)}?recursive=1", r.token)
    return {"repo": info["full_name"], "branch": br, "description": info.get("description"),
            "truncated": t.get("truncated", False),
            "files": [{"p": x["path"], "s": x.get("size", 0), "h": x["sha"]} for x in t["tree"] if x["type"] == "blob"]}


class RGraph(BaseModel):
    repo: str
    branch: str
    token: str = ""


@app.post("/api/remote_graph")
def remote_graph(r: RGraph):
    """Commit graph for a GitHub repo (read via the API, no clone)."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", r.repo):
        raise HTTPException(400, "invalid repo")
    base = f"/repos/{r.repo}"
    cm = gh(f"{base}/commits?sha={quote(r.branch)}&per_page=100", r.token)
    refs = {}
    for path, pre in ((f"{base}/branches?per_page=100", ""), (f"{base}/tags?per_page=100", "tag: ")):
        try:
            for x in gh(path, r.token):
                refs.setdefault(x["commit"]["sha"], []).append(pre + x["name"])
        except HTTPException:
            pass  # decorations are optional
    out = []
    for c in cm:
        d = [("HEAD -> " + n if n == r.branch else n) for n in refs.get(c["sha"], [])]
        au = c["commit"]["author"] or {}
        out.append({"h": c["sha"], "p": [x["sha"] for x in c["parents"]], "d": ", ".join(d),
                    "s": c["commit"]["message"].split("\n")[0], "a": au.get("name", ""),
                    "t": au.get("date", "")})
    return {"commits": out}


IMG = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
       "svg": "image/svg+xml", "ico": "image/x-icon", "bmp": "image/bmp", "avif": "image/avif"}
MAX_TEXT, MAX_IMG = 1_500_000, 8_000_000


def payload(name, data):
    """Turn raw bytes into something the read-only viewer can show."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    n = len(data)
    if ext in IMG:
        if n > MAX_IMG:
            return {"kind": "big", "size": n}
        return {"kind": "image", "mime": IMG[ext], "data": base64.b64encode(data).decode(), "size": n}
    if b"\0" in data[:8000]:
        return {"kind": "binary", "size": n}
    if n > MAX_TEXT:
        return {"kind": "big", "size": n}
    return {"kind": "text", "text": data.decode("utf-8", "replace"), "size": n}


class FileReq(BaseModel):
    path: str
    file: str


@app.post("/api/file")
def read_file(r: FileReq):
    """Read one file from a local repo (read-only, must stay inside the repo folder)."""
    root = Path(r.path).expanduser().resolve()
    f = (root / r.file).resolve()
    if not root.is_dir() or not f.is_relative_to(root):
        raise HTTPException(400, "file is outside the repo")
    if not f.is_file():
        raise HTTPException(404, "file not found (deleted or moved?)")
    size = f.stat().st_size
    if size > MAX_IMG:
        return {"kind": "big", "size": size}
    return payload(f.name, f.read_bytes())


class RFile(BaseModel):
    repo: str
    sha: str
    name: str
    size: int = 0
    token: str = ""


@app.post("/api/remote_file")
def remote_file(r: RFile):
    """Read one file of a GitHub repo through the blobs API (read-only)."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", r.repo) or not re.fullmatch(r"[0-9a-f]{40}", r.sha):
        raise HTTPException(400, "invalid file reference")
    if r.size > MAX_IMG:
        return {"kind": "big", "size": r.size}
    b = gh(f"/repos/{r.repo}/git/blobs/{r.sha}", r.token)
    return payload(r.name, base64.b64decode(b.get("content", "")))


# ---- Sync: the "my first push was rejected" fixer ----------------------------------
class Sync(BaseModel):
    path: str
    token: str = ""
    mode: str = "rebase"     # rebase | merge
    target: str = ""         # remote branch to push to (default: same name as the local branch)


def okr(res):
    return not res["exit_code"]


def has_ref(cwd, ref):
    return okr(run_git(["rev-parse", "--verify", "-q", ref + "^{commit}"], cwd))


def count(cwd, rng):
    r = run_git(["rev-list", "--count", rng], cwd)
    return int(r["stdout"].strip() or 0) if okr(r) else 0


def remote_default(cwd, token=""):
    """origin's default branch (e.g. 'main'), from the local ref or by asking the remote."""
    d = run_git(["symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], cwd)["stdout"].strip()
    if d.startswith("origin/"):
        return d[7:]
    r = git_net(["ls-remote", "--symref", "origin", "HEAD"], cwd, token, 60)
    m = re.search(r"^ref: refs/heads/(\S+)\s+HEAD", r["stdout"], re.M)
    return m.group(1) if m else ""


@app.post("/api/sync")
def sync(r: Sync):
    """Fetch, bring in GitHub's commits (rebase or merge), then push. Stops cleanly on conflicts."""
    cwd, steps = repo_dir(r.path), []

    def step(res):
        steps.append(res)
        return res

    def done(ok, msg, **kw):
        return {"ok": ok, "message": msg, "steps": steps, **kw}

    if not okr(run_git(["rev-parse", "--verify", "-q", "HEAD"], cwd)):
        return done(False, "Make your first commit before syncing (stage files, write a message, Commit).")
    br = run_git(["symbolic-ref", "--short", "-q", "HEAD"], cwd)["stdout"].strip()
    if not br:
        return done(False, "You're not on a branch (detached HEAD). Create a branch with the + box first.")
    if repo_state(cwd)["op"]:
        return done(False, "A rebase or merge is still in progress. Resolve it (or abort) first.", conflict=True)
    if not okr(run_git(["remote", "get-url", "origin"], cwd)):
        return done(False, "There's no GitHub remote yet. Paste the repo URL in the Remote box and click Set.",
                    fix="focus_remote")
    target = (r.target or br).strip()
    if not okr(run_git(["check-ref-format", "--branch", target], cwd)) or target.startswith("-"):
        raise HTTPException(400, "invalid branch name")
    if not okr(step(git_net(["fetch", "origin", "--prune"], cwd, r.token))):
        return done(False, "Couldn't fetch from GitHub.")
    base, note = None, ""
    if has_ref(cwd, f"refs/remotes/origin/{target}"):
        base = f"origin/{target}"
    else:
        d = remote_default(cwd, r.token)
        if d and has_ref(cwd, f"refs/remotes/origin/{d}") and \
                not okr(run_git(["merge-base", "HEAD", f"origin/{d}"], cwd)):
            # Brand-new branch whose history has nothing in common with GitHub's: put it on top of the
            # default branch first, otherwise GitHub can never open a pull request for it.
            base = f"origin/{d}"
            note = f" Your commits were placed on top of {d} first, so you can open a pull request into it."
    if base:
        unrelated = not okr(run_git(["merge-base", "HEAD", base], cwd))
        if unrelated or count(cwd, f"HEAD..{base}"):
            if r.mode == "merge":
                res = step(run_git(["merge", "--no-edit", *(["--allow-unrelated-histories"] if unrelated else []), base], cwd))
            else:
                res = step(run_git(["rebase", "--autostash", base], cwd, 180))
            if not okr(res):
                if repo_state(cwd)["op"]:
                    return done(False, "Conflicts while combining your work with GitHub's. Resolve each file, "
                                       "click Continue, then Sync again to push.", conflict=True)
                return done(False, "Couldn't combine your commits with GitHub's.")
        if base == f"origin/{target}" and not count(cwd, f"{base}..HEAD"):
            return done(True, f"Up to date with origin/{target}. Nothing to push.")
    if not okr(step(git_net(["push", "-u", "origin", f"HEAD:refs/heads/{target}"], cwd, r.token))):
        return done(False, "The push failed. See the step output.")
    return done(True, f"Synced and pushed to origin/{target}." + note)


# ---- Branch health ---------------------------------------------------------------
class BInfo(BaseModel):
    path: str
    stale_days: int = 30


def default_branch(cwd):
    """Best local guess (no network): origin/HEAD if known, else main/master, else the current branch."""
    d = run_git(["symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], cwd)["stdout"].strip()
    d = d[7:] if d.startswith("origin/") else ""
    for c in filter(None, (d, "main", "master")):
        if has_ref(cwd, "refs/heads/" + c) or has_ref(cwd, "refs/remotes/origin/" + c):
            return c
    return run_git(["symbolic-ref", "--short", "-q", "HEAD"], cwd)["stdout"].strip()


@app.post("/api/branches_info")
def branches_info(r: BInfo):
    cwd = repo_dir(r.path)
    fmt = "%(refname:short)%1f%(upstream:short)%1f%(upstream:track)%1f%(committerdate:unix)%1f%(committerdate:relative)%1f%(contents:subject)%1f%(HEAD)"
    res = run_git(["for-each-ref", "--sort=-committerdate", "--format=" + fmt, "refs/heads"], cwd)
    if res["exit_code"]:
        raise HTTPException(400, res["stderr"].strip() or "not a git repo")
    dflt = default_branch(cwd)
    merged = set()
    for ref in (dflt, "origin/" + dflt):
        if dflt and has_ref(cwd, ref):
            m = run_git(["branch", "--merged", ref, "--format=%(refname:short)"], cwd)
            merged |= set(m["stdout"].split())
    now, out = time.time(), []
    for line in filter(None, res["stdout"].split("\n")):
        n, up, track, ts, rel, subj, head = (line.split("\x1f") + [""] * 7)[:7]
        a = re.search(r"ahead (\d+)", track)
        b = re.search(r"behind (\d+)", track)
        age = (now - int(ts or 0)) / 86400
        out.append({"name": n, "upstream": up, "gone": "gone" in track, "ahead": int(a.group(1)) if a else 0,
                    "behind": int(b.group(1)) if b else 0, "when": rel, "subject": subj, "current": head == "*",
                    "merged": n in merged and n != dflt, "stale": age > r.stale_days, "default": n == dflt})
    rem = run_git(["for-each-ref", "--format=%(refname:short)", "refs/remotes/origin"], cwd)["stdout"].split()
    return {"default": dflt, "branches": out,
            "remote": [x[7:] for x in rem if x.startswith("origin/") and x != "origin/HEAD"],
            "remote_only": remote_only_branches(cwd, dflt, {b["name"] for b in out}, merged_base(cwd, dflt))}


def merged_base(cwd, dflt):
    """What 'already in the default branch' is measured against: GitHub's copy
    if we have it (it's what collaborators see), else the local branch."""
    if dflt and has_ref(cwd, "origin/" + dflt):
        return "origin/" + dflt
    return dflt if dflt and has_ref(cwd, dflt) else ""


def remote_only_branches(cwd, dflt, local, base):
    """Branches that exist on a remote (e.g. a collaborator pushed them) but
    have no local branch yet. Run Fetch to discover new ones."""
    fmt = "%(refname)%1f%(committerdate:unix)%1f%(committerdate:relative)%1f%(authorname)%1f%(contents:subject)"
    res = run_git(["for-each-ref", "--sort=-committerdate", "--format=" + fmt, "refs/remotes"], cwd)
    out = []
    for line in filter(None, res["stdout"].split("\n")):
        ref, ts, rel, who, subj = (line.split("\x1f") + [""] * 5)[:5]
        short = ref[len("refs/remotes/"):]
        remote, _, name = short.partition("/")
        if not name or name == "HEAD" or name in local or (remote == "origin" and name == dflt):
            continue
        ahead = behind = 0
        if base:
            c = run_git(["rev-list", "--left-right", "--count", f"{base}...{short}"], cwd)["stdout"].split()
            if len(c) == 2:
                behind, ahead = int(c[0]), int(c[1])
        out.append({"name": name, "ref": short, "remote": remote, "when": rel, "author": who, "subject": subj,
                    "ahead": ahead, "behind": behind, "merged": bool(base) and ahead == 0, "base": base})
    return out


class Review(BaseModel):
    path: str
    ref: str


@app.post("/api/branch_review")
def branch_review(r: Review):
    """Everything a branch adds compared with the default branch: its commits
    and the combined change (three-dot diff from where it forked)."""
    cwd = repo_dir(r.path)
    if not re.match(r"^[\w./-]+$", r.ref) or r.ref.startswith("-") or ".." in r.ref:
        raise HTTPException(400, "bad branch name")
    if not has_ref(cwd, r.ref):
        raise HTTPException(404, f"{r.ref} not found. Try Fetch first.")
    dflt = default_branch(cwd)
    base = merged_base(cwd, dflt)
    if not base:
        raise HTTPException(400, "no default branch to compare with")
    log = run_git(["log", "--format=%h%x1f%an%x1f%ar%x1f%s", f"{base}..{r.ref}"], cwd)["stdout"]
    commits = [dict(zip(("h", "a", "t", "s"), l.split("\x1f"))) for l in log.split("\n") if l]
    stat = run_git(["diff", "--numstat", f"{base}...{r.ref}"], cwd)["stdout"]
    files = []
    for l in filter(None, stat.split("\n")):
        a, d, f = (l.split("\t") + ["", "", ""])[:3]
        files.append({"file": f, "add": int(a) if a.isdigit() else None, "del": int(d) if d.isdigit() else None})
    diff = run_git(["diff", "--no-color", f"{base}...{r.ref}"], cwd, 60)["stdout"]
    cut = len(diff) > 600_000
    behind = run_git(["rev-list", "--count", f"{r.ref}..{base}"], cwd)["stdout"].strip()
    return {"ref": r.ref, "base": base, "commits": commits, "files": files,
            "diff": diff[:600_000], "truncated": cut, "behind": int(behind or 0)}


# ---- Workspace: many repos at a glance -------------------------------------------
class Paths(BaseModel):
    paths: list[str]


def quick_status(p):
    out = {"path": p, "name": Path(p).name or p, "state": "missing"}
    d = Path(p).expanduser()
    if not d.is_dir():
        return out
    cwd = str(d.resolve())
    s = run_git(["status", "--porcelain=v1", "-b"], cwd, 20)
    if s["exit_code"]:
        out["state"] = "notrepo"
        return out
    lines = s["stdout"].split("\n")
    h = lines[0] if lines else ""
    m = re.match(r"^## (?:No commits yet on |Initial commit on )?(\S+?)(?:\.\.\.(\S+))?(?: \[(.+)\])?$", h)
    files = [x for x in lines[1:] if x]
    conflicts = [x for x in files if x[:2] in ("DD", "AU", "UD", "UA", "DU", "AA", "UU")]
    track = (m.group(3) if m else "") or ""
    lg = run_git(["log", "-1", "--format=%ct%x1f%cr%x1f%s"], cwd, 20)["stdout"].strip().split("\x1f")
    st = repo_state(cwd)
    out.update(branch=m.group(1) if m else "?", upstream=(m.group(2) if m else None) or "",
               ahead=int((re.search(r"ahead (\d+)", track) or [0, 0])[1]),
               behind=int((re.search(r"behind (\d+)", track) or [0, 0])[1]),
               changed=len(files), conflicts=len(conflicts), op=st["op"],
               last_ts=int(lg[0]) if lg and lg[0].isdigit() else 0, last=lg[1] if len(lg) > 1 else "",
               subject=lg[2] if len(lg) > 2 else "")
    out["state"] = "conflict" if (conflicts or st["op"]) else "dirty" if files else "clean"
    return out


@app.post("/api/repos_status")
def repos_status(r: Paths):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as ex:
        return {"repos": list(ex.map(quick_status, r.paths[:100]))}


# ---- Interactive rebase -----------------------------------------------------------
class Plan(BaseModel):
    path: str
    base: str = ""     # a branch/commit; empty = upstream, else the default branch
    count: int = 0     # or: the last N commits


@app.post("/api/rebase_plan")
def rebase_plan(r: Plan):
    cwd = repo_dir(r.path)
    if repo_state(cwd)["op"]:
        raise HTTPException(400, "finish the rebase or merge in progress first")
    total = count(cwd, "HEAD")
    if not total:
        raise HTTPException(400, "no commits yet")
    root, label = False, ""
    if r.count > 0:
        if r.count >= total:
            root, base, label = True, "", "the very first commit (all %d commits)" % total
        else:
            base, label = f"HEAD~{r.count}", f"the last {r.count} commits"
    else:
        base = (r.base or "").strip()
        if not base:
            up = run_git(["rev-parse", "--abbrev-ref", "-q", "@{u}"], cwd)
            base = up["stdout"].strip() if okr(up) else default_branch(cwd)
        if base.startswith("-") or not has_ref(cwd, base):
            raise HTTPException(400, f"unknown branch or commit: {base}")
        label = base
    sha = "" if root else run_git(["rev-parse", base], cwd)["stdout"].strip()
    rng = "HEAD" if root else f"{sha}..HEAD"
    lg = run_git(["log", "--reverse", "--format=%H%x1f%s%x1f%an%x1f%ar%x1f%P", rng], cwd)
    cs = []
    for line in filter(None, lg["stdout"].split("\n")):
        h, s, a, t, p = (line.split("\x1f") + [""] * 5)[:5]
        cs.append({"h": h, "s": s, "a": a, "t": t, "merge": len(p.split()) > 1})
    unpushed = set(run_git(["rev-list", rng, "--not", "--remotes"], cwd)["stdout"].split())
    for c in cs:
        c["pushed"] = c["h"] not in unpushed
    return {"base": sha, "root": root, "label": label, "commits": cs}


class RItem(BaseModel):
    h: str
    action: str        # pick | reword | squash | fixup | drop
    msg: str = ""


class RebaseRun(BaseModel):
    path: str
    base: str = ""
    root: bool = False
    items: list[RItem]


@app.post("/api/rebase_run")
def rebase_run(r: RebaseRun):
    cwd = repo_dir(r.path)
    if repo_state(cwd)["op"]:
        raise HTTPException(400, "finish the rebase or merge in progress first")
    if not r.root and not re.fullmatch(r"[0-9a-f]{40}", r.base or ""):
        raise HTTPException(400, "invalid base")
    rng = "HEAD" if r.root else f"{r.base}..HEAD"
    have = set(run_git(["rev-list", rng], cwd)["stdout"].split())
    if have != {i.h for i in r.items} or len(r.items) != len(have):
        raise HTTPException(409, "the branch changed since the plan was loaded - reload it")
    kept = [i for i in r.items if i.action != "drop"]
    if not kept:
        raise HTTPException(400, "you dropped every commit; keep at least one (or use reset)")
    if kept[0].action in ("squash", "fixup"):
        raise HTTPException(400, "the first commit can't be squashed or fixed up into nothing above it")
    gd = git_path(cwd, "loom")
    gd.mkdir(parents=True, exist_ok=True)
    todo = []
    for n, i in enumerate(r.items):
        if i.action not in ("pick", "reword", "squash", "fixup", "drop"):
            raise HTTPException(400, "unknown action " + i.action)
        if i.action == "reword":
            if not i.msg.strip():
                raise HTTPException(400, "a reworded commit needs a message")
            mf = gd / f"msg-{n}.txt"
            mf.write_text(i.msg.strip() + "\n", encoding="utf-8")
            todo += [f"pick {i.h}", "exec git commit --amend --allow-empty --no-verify -F " + shlex.quote(mf.as_posix())]
        else:
            todo.append(f"{i.action} {i.h}")
    tf, sf = gd / "todo", gd / "seq.py"
    tf.write_text("\n".join(todo) + "\n", encoding="utf-8")
    sf.write_text(f"import shutil, sys\nshutil.copyfile({str(tf)!r}, sys.argv[1])\n", encoding="utf-8")
    env = {"GIT_SEQUENCE_EDITOR": f'"{Path(sys.executable).as_posix()}" "{sf.as_posix()}"'}
    res = run_git(["rebase", "-i", "--autostash", *(["--root"] if r.root else [r.base])], cwd, 300, env)
    res["todo"] = todo
    return res


# ---- GitHub pull requests --------------------------------------------------------
class GhReq(BaseModel):
    path: str
    token: str = ""


def origin_repo(cwd):
    u = run_git(["remote", "get-url", "origin"], cwd)
    m = GH.match(u["stdout"].strip()) if okr(u) else None
    if not m or "github.com" not in u["stdout"]:
        raise HTTPException(400, "origin is not a GitHub repo - set the Remote first")
    return f"{m.group(1)}/{m.group(2)}"


def pr_json(p):
    return {"number": p["number"], "title": p["title"], "head": p["head"]["ref"], "base": p["base"]["ref"],
            "user": (p.get("user") or {}).get("login", ""), "draft": p.get("draft", False), "url": p["html_url"],
            "same_repo": ((p["head"].get("repo") or {}).get("full_name") == p["base"]["repo"]["full_name"]),
            "updated": p.get("updated_at", ""), "sha": p["head"].get("sha", "")}


@app.post("/api/gh/info")
def gh_info(r: GhReq):
    cwd = repo_dir(r.path)
    repo = origin_repo(cwd)
    info = gh(f"/repos/{repo}", r.token)
    br = run_git(["symbolic-ref", "--short", "-q", "HEAD"], cwd)["stdout"].strip()
    pulls = [pr_json(p) for p in gh(f"/repos/{repo}/pulls?state=open&per_page=50", r.token)]
    rem = run_git(["for-each-ref", "--format=%(refname:short)", "refs/remotes/origin"], cwd)["stdout"].split()
    return {"repo": repo, "url": info["html_url"], "default": info["default_branch"], "branch": br,
            "can_push": (info.get("permissions") or {}).get("push"), "private": info.get("private"),
            "pulls": pulls, "remote_branches": [x[7:] for x in rem if x.startswith("origin/") and x != "origin/HEAD"]}


class PRPreview(BaseModel):
    path: str
    base: str
    head: str = ""


@app.post("/api/gh/pr_preview")
def pr_preview(r: PRPreview):
    """What would this PR contain? Uses the local copy of origin (Fetch to refresh)."""
    cwd = repo_dir(r.path)
    base, head = need(r.base, "base"), (r.head or "HEAD").strip()
    rb = f"origin/{base}"
    if not has_ref(cwd, rb):
        raise HTTPException(400, f"origin/{base} isn't known locally - Fetch first")
    lh = head if head == "HEAD" else (head if has_ref(cwd, "refs/heads/" + head) else "origin/" + head)
    if not has_ref(cwd, lh):
        raise HTTPException(400, f"unknown branch {head}")
    related = okr(run_git(["merge-base", rb, lh], cwd))
    lg = run_git(["log", "--format=%h%x1f%s%x1f%an", f"{rb}..{lh}"], cwd)["stdout"]
    stat = run_git(["diff", "--stat", "--no-color", f"{rb}...{lh}"], cwd)["stdout"] if related else ""
    name = head if head != "HEAD" else run_git(["symbolic-ref", "--short", "-q", "HEAD"], cwd)["stdout"].strip()
    pushed = has_ref(cwd, f"refs/remotes/origin/{name}")
    unpushed = count(cwd, f"origin/{name}..{lh}") if pushed else count(cwd, f"{rb}..{lh}")
    behind = count(cwd, f"{lh}..{rb}") if related else 0
    return {"head": name, "related": related, "pushed": pushed, "unpushed": unpushed, "behind": behind,
            "commits": [dict(zip("hsa", x.split("\x1f"))) for x in lg.split("\n") if x], "stat": stat}


class PRCreate(BaseModel):
    path: str
    token: str = ""
    title: str
    body: str = ""
    base: str
    head: str
    draft: bool = False


@app.post("/api/gh/pr_create")
def pr_create(r: PRCreate):
    repo = origin_repo(repo_dir(r.path))
    if not r.token:
        raise HTTPException(400, "creating a pull request needs a GitHub token (Pull requests: Read and write)")
    p = gh(f"/repos/{repo}/pulls", r.token, "POST", {"title": need(r.title, "title"), "body": r.body,
                                                       "base": need(r.base, "base"), "head": need(r.head, "head"),
                                                       "draft": r.draft})
    return pr_json(p)


class PRMerge(BaseModel):
    path: str
    token: str = ""
    number: int
    method: str = "merge"          # merge | squash | rebase
    delete_branch: bool = False
    allow_failing: bool = False    # the person saw the failing/unfinished checks and merges anyway


@app.post("/api/gh/pr_merge")
def pr_merge(r: PRMerge):
    repo = origin_repo(repo_dir(r.path))
    if r.method not in ("merge", "squash", "rebase"):
        raise HTTPException(400, "method must be merge, squash or rebase")
    p = gh(f"/repos/{repo}/pulls/{r.number}", r.token)
    ck = commit_checks(repo, p["head"]["sha"], r.token)
    if ck["state"] in ("failure", "pending") and not r.allow_failing:
        bad = [i["name"] for i in ck["items"] if i.get("conclusion") in FAILED or i.get("status") != "completed"]
        raise HTTPException(400, ("CHECKS_FAILED: " if ck["state"] == "failure" else "CHECKS_PENDING: ")
                            + ", ".join(bad[:8]))
    if p.get("mergeable") is False:
        raise HTTPException(400, "GitHub says this PR has conflicts with its base. Pull the base into the branch "
                                 "(Sync tab: Rebase onto / Merge in), resolve, push, then try again.")
    res = gh(f"/repos/{repo}/pulls/{r.number}/merge", r.token, "PUT", {"merge_method": r.method})
    deleted = False
    if r.delete_branch and res.get("merged") and pr_json(p)["same_repo"]:
        try:
            gh(f"/repos/{repo}/git/refs/heads/{quote(p['head']['ref'], safe='')}", r.token, "DELETE")
            deleted = True
        except HTTPException:
            pass
    return {"merged": bool(res.get("merged")), "message": res.get("message", ""), "sha": res.get("sha", ""),
            "deleted": deleted}


class PRClose(BaseModel):
    path: str
    token: str = ""
    number: int


@app.post("/api/gh/pr_close")
def pr_close(r: PRClose):
    repo = origin_repo(repo_dir(r.path))
    return pr_json(gh(f"/repos/{repo}/pulls/{r.number}", r.token, "PATCH", {"state": "closed"}))


# ---- GitHub Actions: checks, runs, job logs, re-run / cancel / start, approvals ----------
class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Job logs redirect to a storage host: never send the GitHub token there."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlsplit(newurl).hostname != urlsplit(req.full_url).hostname:
            new.remove_header("Authorization")
        return new


def gh_raw(path, token):
    """GET a GitHub API path that answers with text (job logs), following redirects.
    The token goes to api.github.com only: it is dropped on the redirect to log storage."""
    pasted = (token or "").strip()
    token = pasted or GH_LOGIN.access_token()
    h = {"User-Agent": "loom", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        h["Authorization"] = "Bearer " + token
    try:
        op = urllib.request.build_opener(_DropAuthOnRedirect)
        with op.open(urllib.request.Request("https://api.github.com" + path, headers=h), timeout=30) as f:
            return f.read(LOG_MAX).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise gh_error(e, from_login=bool(token and not pasted))
    except Exception as e:
        raise HTTPException(400, f"cannot reach GitHub: {e}")


LOG_MAX = 8 * 1024 * 1024
FAILED = {"failure", "timed_out", "startup_failure", "cancelled", "action_required"}
RUNNING = {"queued", "in_progress", "waiting", "requested", "pending"}


def check_state(items):
    """items: [{status, conclusion}] -> overall badge: failure | pending | success | none."""
    if not items:
        return "none"
    if any(i.get("conclusion") in FAILED for i in items):
        return "failure"
    if any(i.get("status") in RUNNING or (i.get("status") != "completed" and not i.get("conclusion")) for i in items):
        return "pending"
    return "success"


def summary(items):
    return {"state": check_state(items), "total": len(items),
            "passed": sum(i.get("conclusion") in ("success", "neutral", "skipped") for i in items),
            "failed": sum(i.get("conclusion") in FAILED for i in items),
            "pending": sum(i.get("status") != "completed" for i in items),
            "items": items}


_cache = {}


def cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    v = fn()
    _cache[key] = (time.time(), v)
    return v


def commit_checks(repo, sha, token):
    """Every check on one commit: GitHub check runs plus classic commit statuses."""
    def load():
        items = []
        try:
            for c in gh(f"/repos/{repo}/commits/{sha}/check-runs?per_page=100", token).get("check_runs", []):
                items.append({"name": c["name"], "status": c["status"], "conclusion": c.get("conclusion"),
                              "url": c.get("html_url") or c.get("details_url") or "", "kind": "check"})
            st = gh(f"/repos/{repo}/commits/{sha}/status", token)
            for s in st.get("statuses", []):
                state = s.get("state")
                items.append({"name": s.get("context", "status"), "kind": "status", "url": s.get("target_url") or "",
                              "status": "completed" if state in ("success", "failure", "error") else "pending",
                              "conclusion": {"success": "success", "failure": "failure", "error": "failure"}.get(state)})
        except HTTPException as e:
            if "not found" in str(e.detail) or "couldn't process" in str(e.detail):
                return summary([])          # the commit isn't on GitHub (yet)
            raise
        return summary(items)
    return cached(("cc", repo, sha, bool(token)), 15, load)


def recent_runs(repo, token, extra=""):
    return cached(("runs", repo, extra, bool(token)), 10,
                  lambda: gh(f"/repos/{repo}/actions/runs?per_page=100{extra}", token).get("workflow_runs", []))


def run_json(w):
    return {"id": w["id"], "name": w.get("name") or w.get("display_title") or "workflow",
            "title": w.get("display_title") or (w.get("head_commit") or {}).get("message", "").split("\n")[0],
            "number": w.get("run_number"), "attempt": w.get("run_attempt", 1), "event": w.get("event"),
            "branch": w.get("head_branch"), "sha": w.get("head_sha", ""), "status": w.get("status"),
            "conclusion": w.get("conclusion"), "url": w.get("html_url"), "created": w.get("created_at", ""),
            "updated": w.get("updated_at", ""), "workflow_id": w.get("workflow_id"),
            "actor": (w.get("actor") or {}).get("login", ""), "path": w.get("path", "")}


class Checks(BaseModel):
    path: str
    token: str = ""
    shas: list[str] = []


@app.post("/api/gh/checks")
def gh_checks(r: Checks):
    """Badges for many commits from one call: the latest Actions run of each workflow per commit."""
    repo = origin_repo(repo_dir(r.path))
    want = {s for s in r.shas[:300] if re.fullmatch(r"[0-9a-f]{40}", s)}
    latest = {}
    for w in recent_runs(repo, r.token):
        if w.get("head_sha") in want:
            k = (w["head_sha"], w.get("workflow_id"))
            if k not in latest or (w.get("run_number") or 0) > (latest[k].get("run_number") or 0):
                latest[k] = w
    out = {}
    for (sha, _), w in latest.items():
        out.setdefault(sha, []).append({"name": w.get("name"), "status": w.get("status"),
                                        "conclusion": w.get("conclusion"), "url": w.get("html_url"), "id": w["id"]})
    return {"repo": repo, "checks": {s: summary(v) for s, v in out.items()}}


class Sha(BaseModel):
    path: str
    token: str = ""
    sha: str


@app.post("/api/gh/commit_checks")
def gh_commit_checks(r: Sha):
    repo = origin_repo(repo_dir(r.path))
    if not re.fullmatch(r"[0-9a-f]{7,40}", r.sha):
        raise HTTPException(400, "invalid commit")
    return commit_checks(repo, r.sha, r.token)


class Runs(BaseModel):
    path: str
    token: str = ""
    branch: str = ""
    workflow: int = 0
    status: str = ""


def local_workflows(cwd):
    d = Path(cwd) / ".github" / "workflows"
    return {f".github/workflows/{p.name}": p for p in d.glob("*.y*ml")} if d.is_dir() else {}


@app.post("/api/gh/runs")
def gh_runs(r: Runs):
    cwd = repo_dir(r.path)
    repo = origin_repo(cwd)
    q = ""
    if r.branch:
        q += "&branch=" + quote(r.branch, safe="")
    if r.status in ("failure", "success", "in_progress", "queued", "waiting", "completed", "cancelled"):
        q += "&status=" + r.status
    base = f"/repos/{repo}/actions/workflows/{r.workflow}/runs" if r.workflow else f"/repos/{repo}/actions/runs"
    runs = [run_json(w) for w in gh(f"{base}?per_page=40{q}", r.token).get("workflow_runs", [])]
    local = local_workflows(cwd)
    wfs = []
    for w in gh(f"/repos/{repo}/actions/workflows?per_page=100", r.token).get("workflows", []):
        f = local.get(w["path"])
        text = f.read_text(errors="replace") if f else ""
        wfs.append({"id": w["id"], "name": w["name"], "path": w["path"], "state": w["state"],
                    "local": bool(f), "dispatch": "workflow_dispatch" in text if f else None})
    for p in local:                     # committed here but not on GitHub yet (not pushed)
        if not any(w["path"] == p for w in wfs):
            wfs.append({"id": 0, "name": p.rsplit("/", 1)[-1], "path": p, "state": "not_pushed", "local": True,
                        "dispatch": "workflow_dispatch" in local[p].read_text(errors="replace")})
    return {"repo": repo, "runs": runs, "workflows": wfs,
            "branch": run_git(["symbolic-ref", "--short", "-q", "HEAD"], cwd)["stdout"].strip()}


class RunId(BaseModel):
    path: str
    token: str = ""
    run_id: int


@app.post("/api/gh/run_jobs")
def gh_run_jobs(r: RunId):
    repo = origin_repo(repo_dir(r.path))
    run = run_json(gh(f"/repos/{repo}/actions/runs/{r.run_id}", r.token))
    jobs = []
    for j in gh(f"/repos/{repo}/actions/runs/{r.run_id}/jobs?per_page=100", r.token).get("jobs", []):
        jobs.append({"id": j["id"], "name": j["name"], "status": j["status"], "conclusion": j.get("conclusion"),
                     "url": j.get("html_url"), "started": j.get("started_at"), "completed": j.get("completed_at"),
                     "steps": [{"n": s.get("number"), "name": s["name"], "status": s["status"],
                                "conclusion": s.get("conclusion")} for s in j.get("steps") or []]})
    pending = []
    if run["status"] == "waiting":
        for p in gh(f"/repos/{repo}/actions/runs/{r.run_id}/pending_deployments", r.token):
            env = p.get("environment") or {}
            pending.append({"env_id": env.get("id"), "env": env.get("name"), "can_approve": p.get("current_user_can_approve"),
                            "wait_timer": p.get("wait_timer", 0),
                            "reviewers": [(x.get("reviewer") or {}).get("login") or (x.get("reviewer") or {}).get("name", "")
                                          for x in p.get("reviewers") or []]})
    return {"run": run, "jobs": jobs, "pending": pending}


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
STAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?")
ERRISH = re.compile(r"(?i)(\berror\b(?!s? ?[:=]? ?0\b)|\bfailed\b|\bfailure\b|traceback \(most recent|\bexception\b|\bpanic:|"
                    r"\bFAIL\b|npm ERR!|\bfatal:|exit (?:code|status) [1-9]|assert(?:ion)?error)")


def parse_log(raw):
    """Strip timestamps/colours, find step groups and the line where things went wrong."""
    lines, groups, strong, weak = [], [], [], []
    for ln in raw.splitlines():
        t = ANSI.sub("", STAMP.sub("", ln))
        i = len(lines)
        if t.startswith("##[group]"):
            groups.append({"at": i, "title": t[9:]})
            t = "▸ " + t[9:]
        elif t.startswith("##[endgroup]"):
            continue
        elif t.startswith("##[error]"):
            strong.append(i)
            t = "✗ " + t[9:]
        elif t.startswith(("##[warning]", "##[notice]", "##[debug]", "##[command]", "##[section]")):
            t = t.split("]", 1)[1]
        elif ERRISH.search(t):
            weak.append(i)
        lines.append(t)
    target = None
    for s in strong:
        start = max([g["at"] for g in groups if g["at"] <= s], default=0)
        near = [w for w in weak if start <= w < s]
        target = near[0] if near else s
        break
    if target is None and weak:
        target = weak[0]
    keep = 40000
    cut = max(0, len(lines) - keep)
    if cut:
        lines = ["… (first %d lines cut)" % cut] + lines[cut:]
        fix = lambda v: v - cut + 1 if v is not None and v >= cut else None
        strong, weak = [fix(s) for s in strong if fix(s)], [fix(w) for w in weak if fix(w)]
        groups = [{"at": fix(g["at"]), "title": g["title"]} for g in groups if fix(g["at"])]
        target = fix(target)
    return {"lines": lines, "groups": groups, "errors": strong, "suspects": weak, "target": target}


class JobId(BaseModel):
    path: str
    token: str = ""
    job_id: int


@app.post("/api/gh/job_log")
def gh_job_log(r: JobId):
    repo = origin_repo(repo_dir(r.path))
    if not r.token:
        raise HTTPException(400, "GitHub only hands out job logs with a token (Actions: Read)")
    return parse_log(gh_raw(f"/repos/{repo}/actions/jobs/{r.job_id}/logs", r.token))


class RunAction(RunId):
    action: str


@app.post("/api/gh/run_action")
def gh_run_action(r: RunAction):
    repo = origin_repo(repo_dir(r.path))
    if not r.token:
        raise HTTPException(400, "re-running or cancelling needs a token (Actions: Read and write)")
    tail = {"rerun": "rerun", "rerun_failed": "rerun-failed-jobs", "cancel": "cancel",
            "force_cancel": "force-cancel"}.get(r.action)
    if not tail:
        raise HTTPException(400, "action must be rerun, rerun_failed, cancel or force_cancel")
    gh(f"/repos/{repo}/actions/runs/{r.run_id}/{tail}", r.token, "POST", {})
    _cache.clear()
    return {"ok": True}


def dispatch_inputs(text):
    """The workflow_dispatch inputs of a workflow file. A small, indentation-based reader
    (no YAML library): enough for the usual `inputs: name: {description, default, type, options}`."""
    lines = text.splitlines()
    ind = lambda s: len(s) - len(s.lstrip(" "))
    val = lambda s: s.split(":", 1)[1].strip().strip("'\"") if ":" in s else ""
    for i, l in enumerate(lines):
        if re.match(r"^\s*workflow_dispatch\s*:\s*$", l):
            base, j = ind(l), i + 1
            while j < len(lines) and (not lines[j].strip() or ind(lines[j]) > base):
                if re.match(r"^\s*inputs\s*:\s*$", lines[j]):
                    return _inputs_block(lines, j + 1, ind(lines[j]), ind, val)
                j += 1
            return []
    return []


def _inputs_block(lines, j, base, ind, val):
    out, cur, key_ind, opt_list = [], None, None, False
    while j < len(lines):
        l = lines[j]
        if l.strip() and not l.lstrip().startswith("#"):
            n = ind(l)
            if n <= base:
                break
            s = l.strip()
            if key_ind is None:
                key_ind = n
            if n == key_ind and s.endswith(":"):
                cur = {"name": s[:-1].strip("'\""), "description": "", "default": "", "type": "string",
                       "required": False, "options": []}
                out.append(cur)
                opt_list = False
            elif cur is not None:
                if s.startswith("- ") and opt_list:
                    cur["options"].append(s[2:].strip().strip("'\""))
                else:
                    k = s.split(":", 1)[0].strip()
                    opt_list = k == "options" and val(s) == ""
                    if k == "options" and val(s).startswith("["):
                        cur["options"] = [x.strip().strip("'\"") for x in val(s).strip("[]").split(",") if x.strip()]
                    elif k == "required":
                        cur["required"] = val(s).lower() == "true"
                    elif k in ("description", "default", "type"):
                        cur[k] = val(s)
        j += 1
    return out


class WfInputs(BaseModel):
    path: str
    token: str = ""
    workflow_path: str


@app.post("/api/gh/workflow_inputs")
def gh_workflow_inputs(r: WfInputs):
    cwd = repo_dir(r.path)
    if not re.fullmatch(r"\.github/workflows/[\w.-]+\.ya?ml", r.workflow_path):
        raise HTTPException(400, "not a workflow file")
    f = Path(cwd) / r.workflow_path
    if f.is_file():
        text = f.read_text(errors="replace")
    else:
        c = gh(f"/repos/{origin_repo(cwd)}/contents/{r.workflow_path}", r.token)
        text = base64.b64decode(c.get("content", "")).decode("utf-8", "replace")
    return {"dispatch": "workflow_dispatch" in text, "inputs": dispatch_inputs(text)}


class Dispatch(BaseModel):
    path: str
    token: str = ""
    workflow: str           # numeric id or file name, e.g. tests.yml
    ref: str
    inputs: dict = {}


@app.post("/api/gh/dispatch")
def gh_dispatch(r: Dispatch):
    repo = origin_repo(repo_dir(r.path))
    if not r.token:
        raise HTTPException(400, "starting a workflow needs a token (Actions: Read and write)")
    wf = r.workflow.rsplit("/", 1)[-1]
    if not re.fullmatch(r"\d+|[\w.-]+\.ya?ml", wf):
        raise HTTPException(400, "unknown workflow")
    gh(f"/repos/{repo}/actions/workflows/{quote(wf)}/dispatches", r.token, "POST",
       {"ref": need(r.ref, "branch"), "inputs": {str(k): str(v) for k, v in r.inputs.items()}})
    _cache.clear()
    return {"ok": True}


class Approve(RunId):
    env_ids: list[int]
    state: str              # approved | rejected
    comment: str = ""


@app.post("/api/gh/deployment_review")
def gh_deployment_review(r: Approve):
    repo = origin_repo(repo_dir(r.path))
    if r.state not in ("approved", "rejected"):
        raise HTTPException(400, "state must be approved or rejected")
    if not r.token:
        raise HTTPException(400, "approving a deployment needs a token from a required reviewer")
    gh(f"/repos/{repo}/actions/runs/{r.run_id}/pending_deployments", r.token, "POST",
       {"environment_ids": r.env_ids, "state": r.state,
        "comment": r.comment or ("Approved in Loom" if r.state == "approved" else "Rejected in Loom")})
    _cache.clear()
    return {"ok": True}


# ---- Workflow templates: tests, Docker, Terraform -----------------------------------
def detect_stack(cwd):
    p = Path(cwd)
    has = lambda *n: any((p / x).exists() for x in n)
    if has("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg"):
        return "python"
    if has("package.json"):
        return "node"
    if has("go.mod"):
        return "go"
    if has("Cargo.toml"):
        return "rust"
    return "generic"


def tf_dirs(cwd):
    root, out = Path(cwd), set()
    for f in root.rglob("*.tf"):
        rel = f.parent.relative_to(root)
        if not (set(rel.parts) & (SKIP | {".terraform"})):
            out.add(str(rel) if str(rel) != "." else ".")
    return sorted(out)


TEST_STEPS = {
    "python": """      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: pip
      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          if [ -f requirements.txt ]; then pip install -r requirements.txt; fi
          if [ -f requirements-dev.txt ]; then pip install -r requirements-dev.txt; fi
          if [ -f pyproject.toml ]; then pip install -e ".[test]" 2>/dev/null || pip install -e . 2>/dev/null || true; fi
          pip install pytest
      - name: Run tests
        run: python -m pytest -q
""",
    "node": """      - uses: actions/setup-node@v4
        with:
          node-version: 22
          cache: npm
      - run: npm ci
      - run: npm test
""",
    "go": """      - uses: actions/setup-go@v5
        with:
          go-version: stable
      - run: go vet ./...
      - run: go test ./...
""",
    "rust": """      - run: cargo test --all --locked
""",
    "generic": """      - name: Run tests
        run: echo "Replace this step with your test command" && exit 1
""",
}


def template_files(cwd, tid, o):
    default = default_branch(cwd) or "main"
    if tid == "tests":
        stack = o.get("stack") or detect_stack(cwd)
        if stack not in TEST_STEPS:
            raise HTTPException(400, "unknown stack")
        return "tests.yml", f"""name: Tests

on:
  push:
    branches: [{default}]
  pull_request:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
{TEST_STEPS[stack]}"""
    if tid == "docker":
        ctx = (o.get("context") or ".").strip("/") or "."
        if not re.fullmatch(r"[\w./-]+", ctx) or ".." in ctx.split("/"):
            raise HTTPException(400, "invalid build folder")
        return "docker.yml", f"""name: Docker image

on:
  push:
    branches: [{default}]
    tags: ["v*"]
  pull_request:
  workflow_dispatch:

permissions:
  contents: read
  packages: write

env:
  IMAGE: ghcr.io/${{{{ github.repository }}}}

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: docker/setup-buildx-action@v3
      - name: Log in to GitHub Container Registry
        if: github.event_name != 'pull_request'
        uses: docker/login-action@v3
        with:
          registry: ghcr.io
          username: ${{{{ github.actor }}}}
          password: ${{{{ secrets.GITHUB_TOKEN }}}}
      - id: meta
        uses: docker/metadata-action@v5
        with:
          images: ${{{{ env.IMAGE }}}}
          tags: |
            type=ref,event=branch
            type=ref,event=pr
            type=semver,pattern={{{{version}}}}
            type=sha
      - name: Build (and push, except for pull requests)
        uses: docker/build-push-action@v6
        with:
          context: {ctx}
          push: ${{{{ github.event_name != 'pull_request' }}}}
          tags: ${{{{ steps.meta.outputs.tags }}}}
          labels: ${{{{ steps.meta.outputs.labels }}}}
          cache-from: type=gha
          cache-to: type=gha,mode=max
"""
    if tid == "terraform":
        wd = (o.get("dir") or (tf_dirs(cwd) or ["."])[0]).strip("/") or "."
        env = (o.get("environment") or "production").strip()
        if not re.fullmatch(r"[\w./-]+", wd) or ".." in wd.split("/") or not re.fullmatch(r"[\w.-]+", env):
            raise HTTPException(400, "invalid folder or environment name")
        return "terraform.yml", f"""name: Terraform

on:
  push:
    branches: [{default}]
    paths: ["{'**' if wd == '.' else wd + '/**'}", ".github/workflows/terraform.yml"]
  pull_request:
    paths: ["{'**' if wd == '.' else wd + '/**'}", ".github/workflows/terraform.yml"]
  workflow_dispatch:

permissions:
  contents: read

defaults:
  run:
    working-directory: {wd}

jobs:
  plan:
    runs-on: ubuntu-latest
    # Cloud credentials: add them as repository secrets and pass them here, e.g.
    # env:
    #   AWS_ACCESS_KEY_ID: ${{{{ secrets.AWS_ACCESS_KEY_ID }}}}
    #   AWS_SECRET_ACCESS_KEY: ${{{{ secrets.AWS_SECRET_ACCESS_KEY }}}}
    steps:
      - uses: actions/checkout@v4
      - uses: hashicorp/setup-terraform@v3
      - run: terraform fmt -check -recursive
      - run: terraform init -input=false
      - run: terraform validate -no-color
      - run: terraform plan -input=false -no-color -out=tfplan
      - uses: actions/upload-artifact@v4
        with:
          name: tfplan
          path: {wd}/tfplan

  apply:
    # Runs only on the default branch, and waits in the "{env}" environment. Add required
    # reviewers to that environment on GitHub (Settings > Environments) and Loom's Actions
    # tab shows an Approve / Reject button before anything is applied.
    needs: plan
    if: github.ref == 'refs/heads/{default}' && github.event_name != 'pull_request'
    runs-on: ubuntu-latest
    environment: {env}
    steps:
      - uses: actions/checkout@v4
      - uses: hashicorp/setup-terraform@v3
      - uses: actions/download-artifact@v4
        with:
          name: tfplan
          path: {wd}
      - run: terraform init -input=false
      - run: terraform apply -input=false -no-color tfplan
"""
    raise HTTPException(400, "unknown template")


TEMPLATES = [
    {"id": "tests", "name": "Tests", "about": "Run the test suite on every push and pull request."},
    {"id": "docker", "name": "Docker image", "about": "Build the image on pull requests; build and push it to GitHub Container Registry on the default branch and v* tags."},
    {"id": "terraform", "name": "Terraform", "about": "fmt, validate and plan on pull requests; apply on the default branch after an approval in a protected environment."},
]


class Tpl(BaseModel):
    path: str
    id: str
    options: dict = {}
    write: bool = False
    overwrite: bool = False


@app.post("/api/ci/template")
def ci_template(r: Tpl):
    """Preview (write=False) or write a workflow template into .github/workflows."""
    cwd = repo_dir(r.path)
    name, text = template_files(cwd, r.id, r.options)
    dest = Path(cwd) / ".github" / "workflows" / name
    notes = []
    if r.id == "docker" and not (Path(cwd) / (r.options.get("context") or ".") / "Dockerfile").exists():
        notes.append("No Dockerfile found in that folder yet: add one before the workflow can build.")
    if r.id == "terraform" and not tf_dirs(cwd):
        notes.append("No .tf files found yet.")
    if r.id == "tests" and (r.options.get("stack") or detect_stack(cwd)) == "generic":
        notes.append("Couldn't tell the language: edit the 'Run tests' step.")
    if r.write:
        if dest.exists() and not r.overwrite:
            raise HTTPException(400, f".github/workflows/{name} already exists")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
    return {"file": f".github/workflows/{name}", "text": text, "exists": dest.exists(), "notes": notes,
            "stack": detect_stack(cwd), "tf_dirs": tf_dirs(cwd)}


@app.get("/api/ci/templates")
def ci_templates():
    return TEMPLATES


class PRChecks(BaseModel):
    path: str
    token: str = ""
    number: int


@app.post("/api/gh/pr_checks")
def gh_pr_checks(r: PRChecks):
    repo = origin_repo(repo_dir(r.path))
    p = gh(f"/repos/{repo}/pulls/{r.number}", r.token)
    return {"sha": p["head"]["sha"], **commit_checks(repo, p["head"]["sha"], r.token)}


# ---- Secret scan: block keys and passwords before they're committed --------------
SECRET_RULES = [
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("AWS secret key", re.compile(r"(?i)aws.{0,20}secret.{0,20}[:=]\s*['\"]?([A-Za-z0-9/+=]{40})\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{50,}\b")),
    ("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("Slack webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Stripe live key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b")),
    ("AI API key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}\b")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("Private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("Password in a URL", re.compile(r"\b[a-z][a-z0-9+.-]{1,15}://[^\s:/@'\"]+:([^\s:/@'\"$]{4,})@[\w.-]+")),
    ("Hard-coded password or secret", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|"
        r"private[_-]?key|db[_-]?pass(?:word)?)\b['\"]?\s*[:=]\s*['\"]([^'\"\s]{8,})['\"]")),
]
PLACEHOLDER = re.compile(r"(?i)^(?:x+|\*+|\.+|change[_-]?me|example[\w-]*|your[_-][\w-]*|dummy[\w-]*|placeholder[\w-]*|"
                         r"test[\w-]*|sample[\w-]*|fake[\w-]*|redacted|none|null|password\d*|secret\d*|<.*>|\$\{.*\}|\{\{.*\}\})$")
SECRET_FILES = re.compile(r"(?i)(?:^|/)(?:\.env(?:\.(?!example$|sample$|template$|dist$)[\w.-]+)?|id_(?:rsa|dsa|ecdsa|ed25519)|"
                          r"[\w.-]+\.(?:pem|key|p12|pfx|jks|keystore|tfstate|tfstate\.backup)|credentials\.json|"
                          r"\.pgpass|\.netrc|\.git-credentials|service[_-]?account[\w.-]*\.json)$")
ALLOW = re.compile(r"loom:allow-secret|gitleaks:allow|pragma: allowlist secret")


def mask(s):
    return s[:4] + "…" + "*" * 6 if len(s) > 8 else "****"


def scan_text(added, fname=""):
    """added: [(line_no, text)] -> findings."""
    out = []
    for n, t in added:
        if ALLOW.search(t):
            continue
        for rule, rx in SECRET_RULES:
            m = rx.search(t)
            if not m:
                continue
            val = m.group(1) if m.groups() and m.group(1) else m.group(0)
            if rule.startswith(("Hard-coded", "Password in")) and PLACEHOLDER.match(val.strip("'\"")):
                continue
            out.append({"file": fname, "line": n, "rule": rule, "preview": t.strip().replace(val, mask(val))[:160]})
            break
    return out


def scan_staged(cwd):
    findings = []
    names = run_git(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"], cwd)["stdout"].split("\0")
    for f in filter(None, names):
        if SECRET_FILES.search(f):
            findings.append({"file": f, "line": 0, "rule": "Secrets file", "preview": "This kind of file usually holds keys or passwords."})
    d = run_git(["diff", "--cached", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=ACMR"], cwd, timeout=120)["stdout"]
    cur, added, n = "", [], 0
    for ln in d.splitlines():
        if ln.startswith("+++ "):
            if added:
                findings += scan_text(added, cur)
            cur, added = (ln[6:] if ln.startswith("+++ b/") else ln[4:]), []
        elif ln.startswith("@@"):
            m = HUNK.match(ln)
            n = int(m.group(3)) if m else 0
        elif ln.startswith("+") and not ln.startswith("+++"):
            added.append((n, ln[1:]))
            n += 1
    if added:
        findings += scan_text(added, cur)
    return findings


def blocked(findings, command):
    files = sorted({f["file"] for f in findings})
    return {"command": command + "  (stopped by the secret scan)", "stdout": "", "exit_code": 1, "duration": 0,
            "stderr": "Loom found %d possible secret%s in the staged changes (%s). Nothing was committed.\n\n%s" % (
                len(findings), "" if len(findings) == 1 else "s", ", ".join(files),
                "\n".join(f"  {f['file']}{':' + str(f['line']) if f['line'] else ''}  {f['rule']}: {f['preview']}" for f in findings)),
            "secrets": findings,
            "hint": {"title": "Possible secret in your commit",
                     "text": "Keys and passwords pushed to GitHub are exposed even if you delete them later. Unstage the file, "
                             "move the value to an environment variable or a secret store, or, if it's a false alarm, "
                             "commit anyway. Add 'loom:allow-secret' in a comment on the line to skip it next time.",
                     "fixes": ["review_secrets"]}}


class ScanReq(BaseModel):
    path: str


@app.post("/api/secret_scan")
def secret_scan(r: ScanReq):
    return {"findings": scan_staged(repo_dir(r.path))}


# ---- Pull request reviews ----------------------------------------------------------
class Num(BaseModel):
    path: str
    token: str = ""
    number: int


def user(u):
    return (u or {}).get("login", "")


@app.post("/api/gh/pr_detail")
def gh_pr_detail(r: Num):
    repo = origin_repo(repo_dir(r.path))
    p = gh(f"/repos/{repo}/pulls/{r.number}", r.token)
    files = [{"file": f["filename"], "status": f["status"], "add": f.get("additions", 0), "del": f.get("deletions", 0),
              "patch": (f.get("patch") or "")[:60000], "prev": f.get("previous_filename", "")}
             for f in gh(f"/repos/{repo}/pulls/{r.number}/files?per_page=100", r.token)]
    reviews = [{"user": user(v.get("user")), "state": v.get("state"), "body": v.get("body") or "",
                "at": v.get("submitted_at") or ""} for v in gh(f"/repos/{repo}/pulls/{r.number}/reviews?per_page=100", r.token)]
    talk = [{"user": user(c.get("user")), "body": c.get("body") or "", "at": c.get("created_at", ""), "file": "", "line": None}
            for c in gh(f"/repos/{repo}/issues/{r.number}/comments?per_page=100", r.token)]
    talk += [{"user": user(c.get("user")), "body": c.get("body") or "", "at": c.get("created_at", ""),
              "file": c.get("path", ""), "line": c.get("line") or c.get("original_line")}
             for c in gh(f"/repos/{repo}/pulls/{r.number}/comments?per_page=100", r.token)]
    talk.sort(key=lambda c: c["at"])
    latest = {}
    for v in reviews:
        if v["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[v["user"]] = v["state"]
    return {**pr_json(p), "body": p.get("body") or "", "sha": p["head"]["sha"], "state": p.get("state"),
            "merged": p.get("merged", False), "mergeable": p.get("mergeable"), "mergeable_state": p.get("mergeable_state"),
            "files": files, "reviews": reviews, "verdicts": latest, "comments": talk,
            "checks": commit_checks(repo, p["head"]["sha"], r.token)}


class ReviewReq(Num):
    event: str              # APPROVE | REQUEST_CHANGES | COMMENT
    body: str = ""
    comments: list[dict] = []


@app.post("/api/gh/pr_review")
def gh_pr_review(r: ReviewReq):
    repo = origin_repo(repo_dir(r.path))
    if r.event not in ("APPROVE", "REQUEST_CHANGES", "COMMENT"):
        raise HTTPException(400, "event must be APPROVE, REQUEST_CHANGES or COMMENT")
    if not r.token:
        raise HTTPException(400, "reviewing needs a token (Pull requests: Read and write)")
    if r.event == "REQUEST_CHANGES" and not r.body.strip():
        raise HTTPException(400, "say what needs to change")
    if r.event == "COMMENT" and not r.body.strip() and not r.comments:
        raise HTTPException(400, "write a comment first")
    cs = []
    for c in r.comments[:100]:
        if not str(c.get("body", "")).strip() or not c.get("path") or not int(c.get("line") or 0):
            continue
        cs.append({"path": str(c["path"]), "line": int(c["line"]), "side": "LEFT" if c.get("side") == "LEFT" else "RIGHT",
                   "body": str(c["body"])})
    sha = gh(f"/repos/{repo}/pulls/{r.number}", r.token)["head"]["sha"]
    body = {"event": r.event, "commit_id": sha, "comments": cs}
    if r.body.strip():
        body["body"] = r.body
    v = gh(f"/repos/{repo}/pulls/{r.number}/reviews", r.token, "POST", body)
    return {"state": v.get("state"), "url": v.get("html_url", ""), "comments": len(cs)}


class Comment(Num):
    body: str


@app.post("/api/gh/comment")
def gh_comment(r: Comment):
    repo = origin_repo(repo_dir(r.path))
    if not r.token:
        raise HTTPException(400, "commenting needs a token")
    c = gh(f"/repos/{repo}/issues/{r.number}/comments", r.token, "POST", {"body": need(r.body, "comment")})
    return {"url": c.get("html_url", "")}


# ---- Issues ------------------------------------------------------------------------
def issue_json(i):
    return {"number": i["number"], "title": i["title"], "state": i["state"], "user": user(i.get("user")),
            "labels": [{"name": l["name"], "color": l.get("color", "888888")} for l in i.get("labels", [])
                       if isinstance(l, dict)],
            "assignees": [user(a) for a in i.get("assignees") or []], "comments": i.get("comments", 0),
            "url": i["html_url"], "updated": i.get("updated_at", ""), "created": i.get("created_at", "")}


class Issues(BaseModel):
    path: str
    token: str = ""
    state: str = "open"
    label: str = ""


@app.post("/api/gh/issues")
def gh_issues(r: Issues):
    repo = origin_repo(repo_dir(r.path))
    st = r.state if r.state in ("open", "closed", "all") else "open"
    q = f"?state={st}&per_page=60&sort=updated" + ("&labels=" + quote(r.label, safe="") if r.label else "")
    items = [issue_json(i) for i in gh(f"/repos/{repo}/issues{q}", r.token) if "pull_request" not in i]
    labels = [l["name"] for l in gh(f"/repos/{repo}/labels?per_page=100", r.token)]
    return {"repo": repo, "issues": items, "labels": labels}


@app.post("/api/gh/issue")
def gh_issue(r: Num):
    repo = origin_repo(repo_dir(r.path))
    i = gh(f"/repos/{repo}/issues/{r.number}", r.token)
    cs = [{"user": user(c.get("user")), "body": c.get("body") or "", "at": c.get("created_at", "")}
          for c in gh(f"/repos/{repo}/issues/{r.number}/comments?per_page=100", r.token)] if i.get("comments") else []
    return {**issue_json(i), "body": i.get("body") or "", "is_pr": "pull_request" in i, "talk": cs}


class NewIssue(BaseModel):
    path: str
    token: str = ""
    title: str
    body: str = ""
    labels: list[str] = []


@app.post("/api/gh/issue_create")
def gh_issue_create(r: NewIssue):
    repo = origin_repo(repo_dir(r.path))
    if not r.token:
        raise HTTPException(400, "creating an issue needs a token (Issues: Read and write)")
    body = {"title": need(r.title, "title"), "body": r.body}
    if r.labels:
        body["labels"] = r.labels
    return issue_json(gh(f"/repos/{repo}/issues", r.token, "POST", body))


class IssueState(Num):
    state: str
    reason: str = ""


@app.post("/api/gh/issue_state")
def gh_issue_state(r: IssueState):
    repo = origin_repo(repo_dir(r.path))
    if r.state not in ("open", "closed"):
        raise HTTPException(400, "state must be open or closed")
    body = {"state": r.state}
    if r.state == "closed" and r.reason in ("completed", "not_planned"):
        body["state_reason"] = r.reason
    return issue_json(gh(f"/repos/{repo}/issues/{r.number}", r.token, "PATCH", body))


def slug(s, n=40):
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", s.lower())).strip("-")[:n].strip("-") or "work"


class IssueBranch(BaseModel):
    path: str
    number: int
    title: str
    base: str = ""


@app.post("/api/issue_branch")
def issue_branch(r: IssueBranch):
    """A new local branch for an issue, started from the up-to-date default branch."""
    cwd = repo_dir(r.path)
    name = f"issue-{r.number}-{slug(r.title)}"
    base = (r.base or default_branch(cwd) or "").strip()
    if base.startswith("-"):
        raise HTTPException(400, "invalid base")
    start = f"origin/{base}" if base and has_ref(cwd, f"refs/remotes/origin/{base}") else (base or "HEAD")
    if has_ref(cwd, "refs/heads/" + name):
        return {**run_git(["switch", name], cwd), "branch": name, "existed": True}
    return {**run_git(["switch", "--no-track", "-c", name, start], cwd), "branch": name, "start": start}


# ---- Tags and releases -------------------------------------------------------------
class TagsReq(BaseModel):
    path: str
    token: str = ""
    remote: bool = False


@app.post("/api/tags")
def tags(r: TagsReq):
    cwd = repo_dir(r.path)
    fmt = "%(refname:short)%1f%(objecttype)%1f%(*objectname)%1f%(objectname)%1f%(creatordate:iso-strict)%1f%(creatordate:relative)%1f%(contents:subject)"
    out = []
    for ln in run_git(["for-each-ref", "refs/tags", "--sort=-creatordate", "--format=" + fmt.replace("%1f", "%1f")], cwd)["stdout"].splitlines():
        p = ln.split("\x1f")
        if len(p) < 7:
            continue
        out.append({"name": p[0], "annotated": p[1] == "tag", "commit": p[2] or p[3], "date": p[4], "ago": p[5],
                    "message": p[6] if p[1] == "tag" else ""})
    remote = None
    if r.remote:
        res = git_net(["ls-remote", "--tags", "origin"], cwd, r.token, timeout=60)
        if okr(res):
            remote = sorted({l.split("refs/tags/", 1)[1].removesuffix("^{}") for l in res["stdout"].splitlines() if "refs/tags/" in l})
    head = run_git(["describe", "--tags", "--abbrev=0"], cwd)
    return {"tags": out, "remote": remote, "latest": head["stdout"].strip() if okr(head) else "",
            "since": count(cwd, head["stdout"].strip() + "..HEAD") if okr(head) else None}


def tag_name(v):
    v = need(v, "tag name")
    if subprocess.run(["git", "check-ref-format", "refs/tags/" + v], capture_output=True).returncode:
        raise HTTPException(400, f"'{v}' isn't a valid tag name")
    return v


class Releases(BaseModel):
    path: str
    token: str = ""


@app.post("/api/gh/releases")
def gh_releases(r: Releases):
    repo = origin_repo(repo_dir(r.path))
    return {"repo": repo, "releases": [{"id": x["id"], "tag": x["tag_name"], "name": x.get("name") or x["tag_name"],
                                        "draft": x.get("draft"), "prerelease": x.get("prerelease"), "url": x["html_url"],
                                        "at": x.get("published_at") or x.get("created_at") or "",
                                        "author": user(x.get("author")), "body": (x.get("body") or "")[:4000],
                                        "assets": [{"name": a["name"], "url": a["browser_download_url"],
                                                    "size": a.get("size", 0), "downloads": a.get("download_count", 0)}
                                                   for a in x.get("assets") or []]}
                                       for x in gh(f"/repos/{repo}/releases?per_page=30", r.token)]}


class NewRelease(BaseModel):
    path: str
    token: str = ""
    tag: str
    target: str = ""
    name: str = ""
    body: str = ""
    draft: bool = False
    prerelease: bool = False
    generate_notes: bool = False


@app.post("/api/gh/release_create")
def gh_release_create(r: NewRelease):
    repo = origin_repo(repo_dir(r.path))
    if not r.token:
        raise HTTPException(400, "creating a release needs a token (Contents: Read and write)")
    body = {"tag_name": tag_name(r.tag), "name": r.name or r.tag, "body": r.body, "draft": r.draft,
            "prerelease": r.prerelease, "generate_release_notes": r.generate_notes and not r.body.strip()}
    if r.target:
        body["target_commitish"] = need(r.target, "target")
    x = gh(f"/repos/{repo}/releases", r.token, "POST", body)
    return {"id": x["id"], "url": x["html_url"], "tag": x["tag_name"]}


class Notes(BaseModel):
    path: str
    token: str = ""
    tag: str
    target: str = ""
    previous: str = ""


@app.post("/api/gh/release_notes")
def gh_release_notes(r: Notes):
    repo = origin_repo(repo_dir(r.path))
    body = {"tag_name": tag_name(r.tag)}
    if r.target:
        body["target_commitish"] = r.target
    if r.previous:
        body["previous_tag_name"] = r.previous
    return gh(f"/repos/{repo}/releases/generate-notes", r.token, "POST", body)


class RelId(BaseModel):
    path: str
    token: str = ""
    id: int


@app.post("/api/gh/release_delete")
def gh_release_delete(r: RelId):
    repo = origin_repo(repo_dir(r.path))
    gh(f"/repos/{repo}/releases/{r.id}", r.token, "DELETE")
    return {"ok": True}


# ---- Blame and file history --------------------------------------------------------
class BlameReq(BaseModel):
    path: str
    file: str
    rev: str = ""


@app.post("/api/blame")
def blame(r: BlameReq):
    cwd = repo_dir(r.path)
    if r.rev and not re.fullmatch(r"[0-9a-f]{7,40}", r.rev):
        raise HTTPException(400, "invalid revision")
    if not r.rev:
        inside(cwd, r.file)
    res = run_git(["blame", "--porcelain", *([r.rev] if r.rev else []), "--", r.file], cwd, timeout=120)
    if res["exit_code"]:
        raise HTTPException(400, (res["stderr"].strip() or "git blame failed").splitlines()[0])
    commits, lines, cur = {}, [], None
    it = iter(res["stdout"].split("\n"))
    for ln in it:
        m = re.match(r"^([0-9a-f]{40}) \d+ (\d+)", ln)
        if m:
            cur = m.group(1)
            commits.setdefault(cur, {})
            continue
        if ln.startswith("\t") and cur:
            lines.append({"n": len(lines) + 1, "h": cur, "t": ln[1:]})
        elif cur and " " in ln:
            k, v = ln.split(" ", 1)
            if k in ("author", "author-time", "summary", "author-mail"):
                commits[cur][k] = v
    if len(lines) > 20000:
        lines = lines[:20000]
    out = {h: {"author": c.get("author", ""), "time": int(c.get("author-time", 0) or 0), "summary": c.get("summary", ""),
               "uncommitted": h == "0" * 40} for h, c in commits.items()}
    return {"file": r.file, "lines": lines, "commits": out}


class HistReq(BaseModel):
    path: str
    file: str
    n: int = 100


@app.post("/api/file_history")
def file_history(r: HistReq):
    cwd = repo_dir(r.path)
    if not r.file or r.file.startswith("-") or ".." in Path(r.file).parts:
        raise HTTPException(400, "invalid file")
    res = run_git(["log", "--follow", "-n", str(max(1, min(r.n, 500))), "--no-color",
                   "--format=%x1e%H%x1f%h%x1f%an%x1f%ar%x1f%s", "--name-status", "--", r.file], cwd, timeout=120)
    out = []
    for block in res["stdout"].split("\x1e")[1:]:
        head, _, rest = block.partition("\n")
        h, short, a, ago, s = (head.split("\x1f") + [""] * 5)[:5]
        fp, change = r.file, ""
        for ln in rest.splitlines():
            parts = ln.split("\t")
            if len(parts) >= 2:
                change = parts[0][:1]
                fp = parts[-1]
        out.append({"h": h, "short": short, "author": a, "ago": ago, "subject": s, "file": fp, "change": change})
    return {"file": r.file, "commits": out}


class ShowFile(BaseModel):
    path: str
    hash: str
    file: str


@app.post("/api/show_file")
def show_file(r: ShowFile):
    cwd = repo_dir(r.path)
    if not re.fullmatch(r"[0-9a-f]{7,40}", r.hash) or not r.file or r.file.startswith("-"):
        raise HTTPException(400, "invalid commit or file")
    return run_git(["show", "--no-color", "--format=%H%n%an <%ae>, %ad%n%n%B", r.hash, "--", r.file], cwd)


# ---- Clone -------------------------------------------------------------------------
class CloneReq(BaseModel):
    url: str
    dest: str
    name: str = ""
    token: str = ""


def clone_url(u):
    u = (u or "").strip()
    if re.fullmatch(r"[\w.-]+/[\w.-]+", u):
        u = f"https://github.com/{u}.git"
    m = GH.match(u)
    if m and "github.com" in u and u.startswith(("http", "github.com", "www.")):
        u = f"https://github.com/{m.group(1)}/{m.group(2)}.git"
    if not u.startswith(("https://", "git@", "ssh://")):
        raise HTTPException(400, "use an https:// or git@ URL, or owner/repo")
    return u


@app.post("/api/clone")
def clone(r: CloneReq):
    url = clone_url(r.url)
    dest = Path(r.dest).expanduser()
    if not dest.is_dir():
        raise HTTPException(400, "pick an existing folder to clone into")
    name = (r.name or re.sub(r"\.git$", "", url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1])).strip()
    if not re.fullmatch(r"[\w.-]+", name) or name in (".", ".."):
        raise HTTPException(400, "invalid folder name")
    target = dest / name
    if target.exists():
        raise HTTPException(400, f"{target} already exists")
    res = git_net(["clone", "--progress", url, name], str(dest.resolve()), r.token, timeout=900)
    return {**res, "path": str(target.resolve()) if target.exists() else ""}


# ---- Compare: this repo vs another folder / file ---------------------------
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
MAX_FILES, MAX_DIFF = 20000, 600_000
BAK = Path.home() / ".loom-backups"


def sides(path, other):
    if not (other or "").strip():
        raise HTTPException(400, "enter the other folder or file path")
    a, b = Path(path).expanduser(), Path(other.strip()).expanduser()
    if not a.is_dir():
        raise HTTPException(400, "not a directory: " + path)
    if not b.exists():
        raise HTTPException(400, "not found: " + other)
    return a.resolve(), b.resolve()


def pair(path, other, rel):
    """Validate a repo-relative file and return (repo_root, repo_file, other_file). Only the repo side is ever written."""
    a, b = sides(path, other)
    rel = (rel or "").strip().strip("/")
    pa = (a / rel).resolve()
    if not rel or pa == a or not pa.is_relative_to(a) or ".git" in Path(rel).parts:
        raise HTTPException(400, "bad file path")
    if b.is_file():
        return a, pa, b
    pb = (b / rel).resolve()
    if not pb.is_relative_to(b):
        raise HTTPException(400, "bad file path")
    return a, pa, pb


def listing(root):
    """{relative path: absolute path}. Uses git's ignore rules when root is a repo."""
    if (root / ".git").exists():
        r = run_git(["ls-files", "-z", "-co", "--exclude-standard"], str(root))
        if not r["exit_code"]:
            names = [n for n in r["stdout"].split("\0") if n and ".git" not in n.split("/")]
            return {n: str(root / n) for n in names
                    if (root / n).is_file() and not (root / n).is_symlink()}
    out = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP and not os.path.islink(os.path.join(d, x))]
        for f in files:
            fp = os.path.join(d, f)
            if not os.path.islink(fp):
                out[os.path.relpath(fp, root).replace(os.sep, "/")] = fp
        if len(out) > MAX_FILES:
            raise HTTPException(400, f"too many files to compare (limit {MAX_FILES})")
    return out


def ignored(root, names):
    """Which of these names does the repo at root git-ignore?"""
    if not names or not (root / ".git").exists():
        return set()
    try:
        p = subprocess.run(["git", "check-ignore", "--no-index", "-z", "--stdin"], cwd=root,
                           input="\0".join(names) + "\0", capture_output=True, text=True, timeout=60)
        return {n for n in p.stdout.split("\0") if n}
    except Exception:
        return set()


def is_bin(p):
    try:
        if os.path.getsize(p) > MAX_DIFF:
            return True
        with open(p, "rb") as f:
            return b"\0" in f.read(8000)
    except OSError:
        return True


def same(pa, pb, eol):
    if os.path.getsize(pa) == os.path.getsize(pb) and filecmp.cmp(pa, pb, shallow=False):
        return True
    if not eol or is_bin(pa) or is_bin(pb):
        return False
    return Path(pa).read_bytes().replace(b"\r\n", b"\n") == Path(pb).read_bytes().replace(b"\r\n", b"\n")


def entry(rel, pa, pb):
    return {"p": rel, "sa": os.path.getsize(pa) if pa else 0, "sb": os.path.getsize(pb) if pb else 0,
            "bin": any(is_bin(x) for x in (pa, pb) if x)}


class Cmp(BaseModel):
    path: str
    other: str
    target: str = ""
    eol: bool = True


@app.post("/api/compare")
def compare(r: Cmp):
    a, b = sides(r.path, r.other)
    if b.is_file():
        rel = (r.target or b.name).strip().strip("/")
        pa = (a / rel).resolve()
        if not rel or not pa.is_relative_to(a) or ".git" in Path(rel).parts:
            raise HTTPException(400, "bad repo file name")
        fa, fb = ({rel: str(pa)} if pa.is_file() else {}), {rel: str(b)}
    else:
        if a == b or a.is_relative_to(b) or b.is_relative_to(a):
            raise HTTPException(400, "pick a folder that is not the repo itself or inside/around it")
        fa, fb = listing(a), listing(b)
        for n in ignored(a, list(fb)) - set(fa):   # skip build junk / secrets this repo ignores
            fb.pop(n, None)
    out = {"changed": [], "only_a": [], "only_b": [], "same": 0}
    for rel in sorted(fa.keys() | fb.keys()):
        x, y = fa.get(rel), fb.get(rel)
        if x and y:
            if same(x, y, r.eol):
                out["same"] += 1
            else:
                out["changed"].append(entry(rel, x, y))
        elif y:
            out["only_b"].append(entry(rel, None, y))
        else:
            out["only_a"].append(entry(rel, x, None))
    return out


def split(p):
    """(bytes, lines) of a UTF-8 text file; a missing file is empty."""
    b = p.read_bytes() if p.is_file() else b""
    if len(b) > MAX_DIFF or b"\0" in b[:8000]:
        raise ValueError("binary or too large to merge line by line")
    try:
        return b, b.decode("utf-8").splitlines(True)
    except UnicodeDecodeError:
        raise ValueError("not UTF-8 text")


def opcodes(la, lb):
    k = lambda L: [x.rstrip("\r\n") for x in L]   # line endings never count as a difference
    return difflib.SequenceMatcher(None, k(la), k(lb), autojunk=False).get_opcodes()


def glue(parts):
    s = ""
    for x in parts:
        s += ("\n" if s and x and not s.endswith("\n") else "") + x
    return s


class CFile(BaseModel):
    path: str
    other: str
    rel: str


@app.post("/api/compare_file")
def compare_file(r: CFile):
    a, pa, pb = pair(r.path, r.other, r.rel)
    try:
        ba, la = split(pa)
        _, lb = split(pb)
    except ValueError:
        return {"kind": "binary"}
    return {"kind": "text", "a": la, "b": lb, "ops": [list(o) for o in opcodes(la, lb)],
            "base": hashlib.sha1(ba).hexdigest()}


class Item(BaseModel):
    rel: str
    mode: str                      # take | join | merge | delete
    content: Optional[str] = None  # merge: the finished text
    base: Optional[str] = None     # merge: hash of the repo file when the review opened


class Apply(BaseModel):
    path: str
    other: str
    items: list[Item]


@app.post("/api/apply")
def apply(r: Apply):
    """Write results into the repo side only. Every overwritten/deleted file is backed up first."""
    stamp, used, res = time.strftime("%Y%m%d-%H%M%S"), None, []
    for it in r.items:
        try:
            a, pa, pb = pair(r.path, r.other, it.rel)
            data = None
            if it.mode == "take":
                if not pb.is_file():
                    raise ValueError("the other side has no such file")
            elif it.mode == "merge":
                cur = pa.read_bytes() if pa.is_file() else b""
                if it.content is None or it.base != hashlib.sha1(cur).hexdigest():
                    raise ValueError("file changed since the review opened - review it again")
                data = it.content
            elif it.mode == "join":
                la, lb = split(pa)[1], split(pb)[1]
                data = glue(["".join(la[i1:i2]) if t == "equal" else
                             glue(["".join(la[i1:i2]), "".join(lb[j1:j2])])
                             for t, i1, i2, j1, j2 in opcodes(la, lb)])
            elif it.mode != "delete":
                raise ValueError("unknown mode")
            if pa.is_file():
                bdir = BAK / hashlib.sha1(str(a).encode()).hexdigest()[:10] / stamp
                dst = bdir / pa.relative_to(a)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(pa, dst)
                used = bdir
            if it.mode == "delete":
                if pa.is_file():
                    pa.unlink()
            else:
                pa.parent.mkdir(parents=True, exist_ok=True)
                if it.mode == "take":
                    shutil.copyfile(pb, pa)
                else:
                    pa.write_bytes(data.encode("utf-8"))
            res.append({"p": it.rel, "ok": True})
        except (ValueError, OSError, HTTPException) as e:
            res.append({"p": it.rel, "ok": False, "err": str(getattr(e, "detail", e))})
    return {"results": res, "backup": str(used) if used else ""}


# ---- Folder picker: lets the page browse the machine instead of pasting paths ----
class Browse(BaseModel):
    path: str = ""
    files: bool = False     # also list files (compare can take a single file)
    hidden: bool = False    # include dot-folders / dot-files


def drives():
    return [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")]


@app.post("/api/browse")
def browse(r: Browse):
    """List the sub-folders (and optionally files) of one folder, for the in-page picker."""
    home, raw = str(Path.home()), (r.path or "").strip()
    if os.name == "nt" and raw == "@drives":
        return {"path": "@drives", "parent": None, "home": home, "git": False, "files": [],
                "dirs": [{"n": d, "git": False} for d in drives()]}
    p = Path(raw).expanduser() if raw else Path(home)
    if not p.is_absolute():
        p = Path(home)
    while not p.is_dir():          # a file or a vanished folder: fall back to the nearest folder
        if p.parent == p:
            p = Path(home)
            break
        p = p.parent
    p = p.resolve()
    dirs, files = [], []
    try:
        with os.scandir(p) as it:
            for e in it:
                if len(dirs) + len(files) >= 3000:
                    break
                if not r.hidden and e.name.startswith("."):
                    continue
                try:
                    if e.is_dir():
                        dirs.append({"n": e.name, "git": os.path.exists(os.path.join(e.path, ".git"))})
                    elif r.files and e.is_file():
                        files.append({"n": e.name, "s": e.stat().st_size})
                except OSError:
                    pass
    except OSError as ex:
        raise HTTPException(400, f"cannot open {p}: {ex.strerror or ex}")
    key = lambda x: x["n"].lower()
    parent = str(p.parent) if p.parent != p else ("@drives" if os.name == "nt" else None)
    return {"path": str(p), "parent": parent, "home": home, "git": (p / ".git").exists(),
            "dirs": sorted(dirs, key=key), "files": sorted(files, key=key)}


# ---------------------------------------------------------------- settings
# Appearance, animation, workspace and git preferences live in one JSON file:
# ~/.config/loom/settings.json (XDG_CONFIG_HOME respected, %APPDATA%\loom on Windows).
# Tokens are never written here: the token box is session-only by design.
def settings_path():
    if os.environ.get("LOOM_CONFIG"):
        return Path(os.environ["LOOM_CONFIG"])
    if os.name == "nt" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"])
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "loom" / "settings.json"


SECRET_KEYS = re.compile(r"token|password|secret", re.I)


def scrub(o):
    if isinstance(o, dict):
        return {k: scrub(v) for k, v in o.items() if not SECRET_KEYS.search(str(k))}
    if isinstance(o, list):
        return [scrub(v) for v in o]
    return o


@app.get("/api/settings")
def get_settings():
    p = settings_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("version") == 1:
            return data
    except (OSError, ValueError):
        pass
    return {}


@app.put("/api/settings")
async def put_settings(request: Request):
    raw = await request.body()
    if len(raw) > 256 * 1024:
        raise HTTPException(413, "settings too large")
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "settings must be JSON")
    if not isinstance(data, dict) or data.get("version") != 1:
        raise HTTPException(400, 'settings must be an object with "version": 1')
    p = settings_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(scrub(data), indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except OSError as e:
        raise HTTPException(500, f"could not write {p}: {e}")
    return {"ok": True, "path": str(p)}


@app.get("/", response_class=HTMLResponse)
def index():
    return (HERE / "index.html").read_text(encoding="utf-8")


GUIDE = """
LOOM - Git & GitHub, made easy.
A private dashboard on 127.0.0.1: stage, commit, branch and push from one
screen, and see any repo as a tree.

USAGE
  python loom.py                    start, then paste a repo path in the page
  python loom.py /path/to/repo      open a local repo straight away
  python loom.py help               show this guide
  python loom.py --port 9000        use another port
  python loom.py --no-browser       don't auto-open the browser

IN THE PAGE
  Repo tree     paste a folder path -> Open (Tree tab), or paste / drag a
                GitHub link (https://github.com/owner/repo) onto the page.
  Daily flow    + stage files -> write a message -> Commit -> Push.
  Push rejected ("fetch first", "divergent branches")? Press Sync: it pulls
                GitHub's commits under yours (rebase) and pushes. Conflicts
                open a resolver with Continue / Skip / Abort.
  Partial stage click a file, then Stage hunk, or click lines to stage them.
  GitHub login  Login with GitHub (top bar): enter the code on github.com and pick
                repos. Saved in your system keychain, never shown to the page.
                Set LOOM_GITHUB_CLIENT_ID / LOOM_GITHUB_APP_SLUG to use your own app.
  Pull requests push a branch, then the Pull requests tab: preview, create,
                merge (merge / squash / rebase) and close PRs. Review opens a PR's
                checks, files and comments: comment on lines, Approve or Request
                changes. Merging with failed checks asks first.
  Actions tab   workflow runs with pass / fail / running; Show error jumps to the
                failing line of the log. Re-run, cancel, Run workflow (with its
                inputs), approve deployments, and add a tests / Docker /
                Terraform workflow from a template.
  Secret scan   every commit is checked for keys and passwords first. Mark a
                false alarm with a 'loom:allow-secret' comment on the line.
  Issues        list, read, create and close issues; Start branch makes
                issue-<n>-<title> and its PR says "Closes #n".
  Releases      tags (create, push, delete) and GitHub releases with notes.
  History tab   blame and file history. Click a commit in the Graph for Revert,
                Cherry-pick, Branch here or Tag here.
  Stashes tab   every stash: preview, apply, pop, drop or make it a branch.
  Rebase tab    reorder, reword, squash, fixup or drop recent commits.
  Workspace     every repo you open joins the left rail; the Workspace tab
                shows them all with Fetch all / Pull all clean.
  Command bar   type any git command, e.g. git log --oneline -10
  Compare       Compare tab: pick another folder (or file) to see what differs,
                then merge hunks, join, replace or copy into the repo. The other
                side is never changed; overwritten files are backed up to
                ~/.loom-backups first.
  Browse        the Browse button next to any path box opens a mini file
                explorer: click folders to move around, then Select.
  Help          press ? or click Help for the full in-app guide.

PUSH OVER HTTPS
  1. GitHub > Settings > Developer settings > Personal access tokens.
     Create a fine-grained token with Contents: Read and write
     (and Pull requests: Read and write for PRs).
  2. In Loom's Remote box paste https://github.com/you/repo.git -> Set.
  3. Paste the token in the token box -> Push.
  The token is sent to git for that one push only. It is never written to
  .git/config or to disk (needs git 2.31+).
  To skip pasting it each time, run once in a terminal:
     git config --global credential.helper store
  then push once from the terminal; Loom's normal Push button works after.
"""

# Logo pixel art (from pxArt.png). One char per pixel:
#   ' ' transparent   '#' black   'o' dark grey   '+' light grey   '.' white
ART = [
    "            ############            ",
    "          ################          ",
    "        ####################        ",
    "       ######################       ",
    "     ##########################     ",
    "    ############################    ",
    "    #######+####################    ",
    "   #######..#####################   ",
    "  ########..o#############..o#####  ",
    "  ########...###########....######  ",
    " ########............#......####### ",
    " ########..................######## ",
    "#########..................#########",
    "########...................#########",
    "#######...................##########",
    "#######...................##########",
    "#######....................#########",
    "#######...###...###........#########",
    "#######...##....o#.........#########",
    "#######...................##########",
    "#######...................##########",
    "########.................###########",
    "##########..............####o#######",
    "############..........#####....#####",
    " #########.............###..####### ",
    " #########..............##..####### ",
    "  #######..................#######  ",
    "  ######...................#######  ",
    "   #####...................######   ",
    "    ###+...................#####    ",
    "    ###....................#####    ",
    "     ##....................####     ",
    "       ....................##       ",
    "        ...................#        ",
    "          ................          ",
    "            ............            ",
]
GREY = {"#": 16, "o": 238, "+": 249, ".": 231}  # xterm-256 colour per pixel type


def banner():
    """Print the pixel-art logo first, before anything else.
    Two pixel rows are packed into one text line with half-block characters.
    Colour only on a real terminal; otherwise dark pixels become plain blocks."""
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    for top, bot in zip(ART[::2], ART[1::2]):
        out = ""
        for t, b in zip(top, bot):
            if color:
                if t == " " and b == " ":
                    out += " "
                elif b == " ":
                    out += f"\033[38;5;{GREY[t]}m\u2580\033[0m"
                elif t == " ":
                    out += f"\033[38;5;{GREY[b]}m\u2584\033[0m"
                else:
                    out += f"\033[38;5;{GREY[t]};48;5;{GREY[b]}m\u2580\033[0m"
            else:
                td, bd = t in "#o", b in "#o"
                out += " \u2584\u2580\u2588"[bd * 1 + td * 2]
        print(("  " + out).rstrip())
    print("  Git & GitHub, made easy.\n")


if __name__ == "__main__":
    banner()
    ap = argparse.ArgumentParser(description="Loom - Git & GitHub, made easy. Local-first dashboard.",
                                 epilog="Run `python loom.py help` for the full guide.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--guide", action="store_true", help="print the full guide")
    ap.add_argument("path", nargs="?", help="repo folder to open")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    o = ap.parse_args()
    if o.guide or (o.path == "help" and not Path("help").is_dir()):
        print(GUIDE)
        raise SystemExit
    url = f"http://127.0.0.1:{o.port}/?token={TOKEN}"
    if o.path:
        url += "&path=" + quote(str(Path(o.path).expanduser().resolve()))
    print("\n  LOOM  ->", url, "\n  (localhost only, token changes every run)\n")
    if not o.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=o.port, log_level="warning")
