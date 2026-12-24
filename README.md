# Loom

**Weave your branches.** A local-first web dashboard for Git & GitHub: stage, commit, branch and push from one screen, see any repo as a tree or a commit graph, and read its files in a built-in viewer.

Loom is a single Python file plus a single HTML page. It runs on your own machine, listens only on `127.0.0.1`, and shells out to the `git` you already have installed.

<!-- Add a screenshot or GIF here, e.g. ![Loom](docs/loom.png) -->

## Features

**Everyday Git, one screen**
- Stage and unstage files with a click, or drag a file onto the staging area
- Write a message and commit, then push
- One-click **Init, Add all, Fetch, Pull, Push, Sync, Stash, Pop**
- **Hunk and line staging**: in the Diff tab, stage, unstage or discard a single hunk, or click individual `+`/`-` lines and stage just those
- Switch branches or create a new one from the sidebar
- **Command bar** for any git command, e.g. `git log --oneline -10`
- **Command feed** that records every command with its output and timing. Each card can be copied, re-run, pinned or deleted, and a **Clear** button wipes the unpinned ones. The feed scrolls on its own.

**See your repo**
- **Diff**: colour-coded diffs for working-tree and staged changes
- **Graph**: an animated commit graph with branch and tag labels
- **Tree**: your files as a collapsible tree, with sizes
- **Reflog**: browse recent history and click an entry to create a recovery branch there (nothing is overwritten)

**Sync, rebase and conflicts (no more "push rejected")**
- **⇅ Sync** fixes the classic first-push failure (`rejected … (fetch first)`, `divergent branches`, `unrelated histories`) in one click: it fetches, rebases your commits on top of GitHub's (or merges, if you prefer) and pushes. It stops safely on conflicts
- **Error doctor**: when a git command fails, the feed card explains the error in plain words and offers a one-click fix (sync, pull with rebase, set upstream, stash, set your name/email, enter a token, …)
- **Pull** now uses `--rebase --autostash`; the Sync tab also offers merge and fast-forward-only pulls, rebase-onto / merge-in another branch, and force push with lease
- **Conflict resolver**: a red banner shows any rebase, merge or cherry-pick in progress with **Continue / Skip / Abort**. The Conflicts tab shows each block side by side (and the base version on request), lets you take either side, both, or type the result, and labels the sides correctly during a rebase (where "ours" and "theirs" are swapped)
- **Interactive rebase**: load the last N commits (or the commits not in a branch), drag to reorder, and pick / reword / squash / fixup / drop each one. Loom previews the resulting history before it runs and warns if the commits are already on GitHub

**Pull requests**
- When your current branch is on GitHub and isn't the default branch, the footer offers **⇄ Open pull request**
- The Pull requests tab previews the commits and changed files, warns about unpushed commits, unrelated histories or a base that moved on (with one-click fixes), and creates the PR (optionally as a draft)
- Lists open PRs with **Merge** (merge commit, squash or rebase, optionally deleting the branch), **Close** and **View**
- Without a token, **Open on GitHub instead** opens GitHub's compare page

**Platform workflow: CI/CD, reviews and releases**
- **CI badges**: pass ✓, fail ✗ or running ● from GitHub Actions on every commit in the Graph and on every open pull request (one GitHub call per view, can be turned off in Settings)
- **Actions tab**: the list of workflow runs, filtered by workflow, branch or status. Open a run to see its jobs and steps. **Show error** downloads the job log and jumps straight to the failing line (the test or command that failed, not just "exit code 1"), with search and next-error
- **Re-run all jobs, Re-run failed jobs, Cancel**, and **▶ Run workflow** for workflows with `workflow_dispatch`, with a form built from the workflow's inputs (choices, booleans, text)
- **Workflow templates**: Tests (detects Python, Node, Go or Rust), Docker image (build on PRs, push to GitHub Container Registry on the default branch and `v*` tags), and Terraform (fmt, validate and plan on PRs; apply on the default branch behind an approval). Preview the YAML, then write it
- **Deployment approvals**: runs waiting on a protected environment show **Approve and deploy** or **Reject**, with a comment
- **Merge guard**: merging a PR whose checks failed (or are still running) stops with a warning listing the checks, and **Merge anyway** if you mean it
- **PR reviews**: open a PR in Loom to see its checks, files and conversation. Click any line to leave a comment on it, then **Comment**, **Approve** or **Request changes**
- **Issues tab**: list (by state and label), read, comment, close or reopen, and create issues. **Start branch** makes `issue-42-short-title` from the up-to-date default branch, and the PR from it is prefilled with `Closes #42`
- **Releases tab**: tags (annotated or lightweight, local or on GitHub) with push and delete, suggested next versions (patch, minor, major) from the latest tag, and GitHub releases with notes written from merged PRs, drafts and pre-releases

**Security: secret scan before every commit**
- Every commit (the Commit button, Amend, and `git commit` typed in the command bar) scans the staged lines first. Loom stops the commit if it finds AWS keys, GitHub, GitLab, Slack, Stripe, Google, npm or OpenAI/Anthropic-style keys, private keys, JWTs, passwords in URLs or hard-coded `password = "…"` values, or files such as `.env`, `id_rsa`, `*.pem` and `*.tfstate`
- The dialog shows each finding (with the secret masked), unstages a file in one click, or lets you **Commit anyway**. Add `loom:allow-secret` in a comment on a line to mark a false alarm. Placeholders like `changeme` and `${API_KEY}` are ignored

**History and buttons for what you used to type**
- **History tab**: **Blame** shows who last changed each line and in which commit (older lines fade); **File history** lists every commit that touched a file, following renames, with its changes and blame at that commit
- Click a commit in the Graph (or in Blame) for **Revert**, **Cherry-pick**, **Branch here**, **Tag here**, **Copy hash** and its CI checks
- **⤓ Clone** (owner/repo, a GitHub link or any git URL), **Amend** (add staged changes or reword the last commit, with a warning if it is already pushed) and **Undo commit** (keeps the changes staged)
- **Stashes tab**: every stash with its message, branch and age; preview, apply, pop, drop, or turn it into a branch. New stashes can include untracked files or keep what is staged

**Branches and workspace**
- **Branches tab**: ahead/behind counts, last commit, *merged*, *stale* and *deleted on GitHub* badges, one-click **Delete N merged** cleanup, and delete locally or on GitHub
- **Repo rail**: every repo you open joins your workspace. Switch with one click; the status dot shows clean (green), changes (yellow), conflict (red) or missing (grey). Right-click for Fetch, Pull, Copy path, Remove
- **Workspace dashboard**: a card per repo with branch, ↑/↓, uncommitted count and last commit; filter (changes, behind, ahead, conflicts, problems) and sort; **Fetch all**, **Pull all clean** (fast-forward only) and batch fetch for selected repos
- Each repo remembers its tab, commit-message draft and open diff when you switch away and back
- The command palette (`Ctrl/Cmd + K`) also finds branches to switch to, repos to open and changed files

**Read-only file viewer**
- Click any file in the Tree tab to open it in a mini viewer
- Code and text get line numbers and basic syntax colouring (JS/TS, Python, shell, YAML, JSON, CSS, HTML and similar)
- Images (PNG, JPG, GIF, WebP, SVG, ICO, BMP, AVIF) are shown with their pixel size
- Binary and very large files get a short "no preview" message
- Works for both local folders and GitHub repos. Close with the button, a click outside, or `Esc`

**GitHub without cloning**
- Paste or drag a GitHub link (`https://github.com/owner/repo`, including `/tree/branch` links) to map the repo as a **tree**, a **commit graph**, and browse its **files**. Everything is read through the GitHub API.
- Private repos and higher rate limits work with a token

**Push over HTTPS safely**
- Set `origin` from the page and paste a personal access token once per session
- The token is used for Fetch, Pull, Push, Sync and pull requests. It is passed to git for each command as a one-shot header, kept only in the page's memory, and never written to `.git/config` or to disk

**Folder picker**
- A **Browse** button sits next to every path box (open a repo, compare with another folder). It pops up a mini file explorer: click folders to move around, use **Up**, **⌂** (home) or type a path, tick **hidden** to see dot-folders, then press **Select**
- Compare also lets you pick a single file. Git repos are tagged in the list. `Esc` cancels

**Polish**
- **Themes**: 14 built in (Loom Noir, Plain, Tropical, Cyberpunk, Hacker, SOC Console, Cloud Console, Nord, Solarized, Dracula, Tokyo Night, High Contrast, Paper, Monochrome). Light and dark are modes, not separate themes. Every theme passes WCAG AA contrast for body text, and the check runs in code (`themeReport()` in the browser console)
- **Settings** (⚙ or `Ctrl/Cmd + ,`): theme previews, light/dark/system, accent colour with a contrast check, density, text size, background pattern; animation tiers; launch behaviour; default branch for Init; auto-fetch; confirmations. Changes apply instantly, are saved to `~/.config/loom/settings.json`, and can be searched, reset per section, exported and imported
- **Motion in three tiers**: essential feedback (always on, can be reduced), fluid transitions (on by default), ambient effects such as code rain, scanlines and a graph lane pulse (off until you turn them on). Loom follows your system's reduced-motion setting unless you override it in Settings
- Command palette (`Ctrl/Cmd + K`), keyboard shortcuts, and an in-app help guide (`?`)
- Zen mode

## Requirements

- Python 3.9+
- `git` on your PATH (2.31+ for token-based HTTPS push)
- Python packages: `fastapi`, `uvicorn` and `keyring` (keyring keeps your GitHub login in the system keychain; Loom works without it, but then the login lasts for one session)

## Install

Pick your system. You need Python 3.9+ and `git` first.

**Linux / macOS**

```bash
git clone https://github.com/Echo4-4/loom.git
cd loom
python3 -m pip install -r requirements.txt
```

**Windows (PowerShell)**

```powershell
git clone https://github.com/Echo4-4/loom.git
cd loom
python -m pip install -r requirements.txt
```

`loom.py` and `index.html` must stay in the same folder.

> On a newer macOS/Linux Python you may see `externally-managed-environment`. Fix it with a virtual environment: `python3 -m venv .venv && source .venv/bin/activate`, then run the install again.

## Run

```bash
python3 loom.py                    # start, then paste a repo path in the page
python3 loom.py /path/to/repo      # open a local repo straight away
python3 loom.py --port 9000        # use another port (default 8765)
python3 loom.py --no-browser       # don't auto-open the browser
python3 loom.py help               # print the usage guide
```

On Windows, use `python` instead of `python3`.

Loom prints a URL such as `http://127.0.0.1:8765/?token=...` and opens it in your browser. The token changes on every run.

### Run it from anywhere (optional)

This lets you type `loom` in any folder instead of `python3 loom.py`. Run these from inside the cloned `loom` folder.

**Linux / macOS**

```bash
chmod +x loom.py
mkdir -p ~/.local/bin
ln -sf "$PWD/loom.py" ~/.local/bin/loom
```

If `loom` isn't found afterwards, add `~/.local/bin` to your PATH, then open a new terminal:

```bash
# zsh (default on macOS)
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc

# bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
```

**Windows (PowerShell)**

```powershell
New-Item -ItemType Directory -Force "$HOME\bin" | Out-Null
Set-Content "$HOME\bin\loom.cmd" "@python `"$PWD\loom.py`" %*"
[Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";$HOME\bin", "User")
```

Open a new terminal and `loom` works. If you move the `loom` folder, run the commands again.

## Usage

### Daily flow
1. Open a repo: paste a folder path in the top box and press Open.
2. Click **+** next to files to stage them (or **Add all**).
3. Type a commit message and press **Commit**.
4. Press **Push**.

### "My push was rejected"
You made the repo on GitHub (with a README, licence or .gitignore), then tried to push your local project. Git refuses because GitHub has a commit you don't.

Press **⇅ Sync**. Loom fetches, replays your commits on top of GitHub's (`git rebase`), and pushes. If both sides changed the same lines, it stops and opens the **Conflicts** tab: pick a side for each block, **Save**, then **Continue**, then Sync again. **Abort** in the red banner always puts things back.

### Open and merge a pull request
1. Create a branch in the sidebar (`+`), commit, and push (or Sync).
2. Click **⇄ Open pull request** in the footer (or the **Pull requests** tab).
3. Check the preview, edit the title and description, and press **Create pull request**.
4. Merge it from the same tab when it's ready, or on GitHub.

The token needs **Contents: Read and write** and **Pull requests: Read and write** for the repository.

### Clean up commits before a PR
Open the **Rebase** tab, load the last few commits, then squash the "wip" ones, reword messages or drop experiments. If those commits were already pushed, use **Force push (with lease)** from the Sync tab afterwards.

### Map a GitHub repo
Paste a GitHub link into the top box, or drag the link onto the page. Then use the **Tree** tab to browse, click a file to read it, or open the **Graph** tab to see its recent commits.

The remote graph shows the history of one branch (the one in the link, or the default branch), up to 100 commits, with branch and tag labels. The local graph shows all branches.

### Login with GitHub

The easy way to use GitHub from Loom: no token to create or paste.

1. Click **Login with GitHub** in the top bar.
2. Click **Copy code and open GitHub**. Paste the code on the GitHub page that opens.
3. GitHub asks which repositories Loom may use. Pick them and approve. Loom finishes by itself and shows your avatar and name.

After that, Fetch, Pull, Push, Sync, Clone, pull requests, Actions, issues and releases use your login. Click your name for:

- **Your repositories**: search the repositories you gave Loom, then **Open** (see it as a tree without cloning) or **⤓ Clone**
- **Manage repositories**: add or remove repositories on GitHub (`https://github.com/apps/loom-by-echo404/installations/new`)
- **Switch account** and **Log out**

How it works and what's stored:

- Loom uses a GitHub App with the *device flow*: there's no client secret or private key in Loom, and you approve on github.com, not in Loom.
- Your login is saved in the system keychain (Keychain on macOS, Credential Manager on Windows, Secret Service / KWallet on Linux) through the `keyring` package. With no keychain (some minimal Linux setups, containers), Loom keeps it in memory only and tells you; you log in again next time.
- The tokens never reach the page, `settings.json`, `.git/config` or any log, and are only sent to `github.com` and `api.github.com`. For git, the login is passed per command and scoped to `https://github.com/`, so git never sends it to another remote.
- Loom renews the login shortly before it expires. If GitHub won't renew it, Loom asks you to log in again.
- **Log out** forgets the login on this computer. To remove Loom's access on GitHub too, revoke it in GitHub › Settings › Applications.
- A token pasted in the token box still works and wins over the login, for that tab.
- Login is optional: everything local works without it.

Use your own GitHub App by setting `LOOM_GITHUB_CLIENT_ID` and `LOOM_GITHUB_APP_SLUG` before starting Loom. The app needs **Enable Device Flow** ticked, and these repository permissions for all of Loom's features: Contents, Pull requests, Issues, Actions, Workflows and Deployments (Read and write), Checks and Commit statuses (Read), Metadata (Read). With *Expire user authorization tokens* on (GitHub's default), Loom refreshes tokens for you.

### Push over HTTPS with a token
1. On GitHub go to *Settings → Developer settings → Personal access tokens* and create a fine-grained token with **Contents: Read and write** (and **Pull requests: Read and write** for PRs) for your repo.
2. In Loom's **Remote** box paste `https://github.com/you/repo.git` and press **Set**.
3. Paste the token in the token box and press **Push** or **⇅ Sync**. The first push sets the upstream branch for you.

To skip pasting the token each time, run this once in a terminal and push once from there. Loom's normal **Push** button then works:

```bash
git config --global credential.helper store
```

### Keyboard shortcuts

| Key | Action |
| --- | --- |
| `?` | Open help |
| `Ctrl/Cmd + K` | Command palette |
| `Ctrl/Cmd + ,` | Settings |
| `Alt + A` | Add all |
| `Alt + S` | Stash |
| `Alt + D` | Diff tab |
| `Alt + G` | Graph tab |
| `Alt + T` | Tree tab |
| `Alt + R` | Reflog tab |
| `Alt + Y` | Sync with GitHub |
| `Alt + U` | Pull requests tab |
| `Alt + B` | Branches tab |
| `Alt + I` | Interactive rebase tab |
| `Alt + X` | Conflicts tab |
| `Alt + W` | Workspace overview |
| `Alt + N` | Actions tab (runs and logs) |
| `Alt + J` | Issues tab |
| `Alt + E` | Releases tab |
| `Alt + V` | History tab (blame) |
| `Alt + Z` | Toggle Zen mode |
| `Alt + M` | Toggle light / dark |
| `Alt + H` | Help |
| `Esc` | Close settings, the file viewer, palette or help. Press twice to go back to the Diff tab |

The palette lists every available action.

## Security

Loom is meant for use on your own machine.

- It binds to `127.0.0.1` only.
- Requests with any other `Host` header are rejected, which blocks DNS-rebinding attacks.
- Every API call needs a random per-run token, sent in the `X-Loom-Token` header.
- The local file viewer only reads files inside the repo folder you opened. Paths that escape it are refused.
- The Browse picker only lists names of folders and files (never contents), and needs the same token.
- **Login with GitHub** keeps its tokens on the Loom server side, in the system keychain (or memory if there is none). They are never sent to the page, written to `settings.json`, `.git/config` or logs, or sent to any host but `github.com` and `api.github.com`. Redirects to other hosts (such as Actions log downloads) drop the token.
- Tokens you paste stay in the page's memory, are sent only with the request that needs them, and are never stored or logged. They are redacted from command output.
- The conflict resolver and hunk staging only write inside the opened repo, and the resolver refuses to save if the file changed on disk since you opened it.
- Every commit is scanned for keys and passwords first (see above). The scan runs locally; nothing is sent anywhere.
- Job logs are downloaded with your token from GitHub, which redirects to a storage link. Loom drops the token on that cross-host redirect so it is never sent anywhere but api.github.com.
- Clone only accepts `https://`, `git@` and `ssh://` URLs (no `file://` or `ext::` transports), and the token is not written into the clone's config.
- Commands that would open an editor (rebase continue, merges, squash) run with a no-op editor, so nothing hangs waiting for a terminal.

- Settings are saved to `~/.config/loom/settings.json` (`%APPDATA%\loom` on Windows, or the path in `LOOM_CONFIG`). Keys that look like tokens, passwords or secrets are stripped before writing.
- Loom has no LAN or Tailscale mode on purpose. For remote use, tunnel over SSH.

Keep in mind that the command bar runs git commands as you, with the same power as your terminal. Do not expose Loom to a network or put it behind a public proxy.

## Limits

- GitHub allows 60 unauthenticated API requests per hour. Each repo mapping uses 2 requests, each remote graph about 3, and each remote file view 1. Add a token if you hit the limit.
- GitHub may truncate the file list of very large repos. Loom tells you when that happens.
- The file viewer previews text up to about 1.5 MB and images up to 8 MB.
- The viewer is read-only by design. Edit files in your usual editor.
- Reflog is only available for local repos.
- CI badges, Actions, reviews, issues and releases need the remote to be on GitHub. Reading job logs always needs a token (GitHub's rule, even for public repos). Re-running, cancelling, approving and starting workflows need *Actions: Read and write*; reviews need *Pull requests: Read and write*; issues need *Issues: Read and write*; releases need *Contents: Read and write*.
- Deployment approvals only appear for environments that have required reviewers (GitHub › Settings › Environments).


### API (internal)

All routes live under `/api/` and require the token header.

| Route | Purpose |
| --- | --- |
| `POST /api/run` | Run a git action in a local repo |
| `POST /api/file` | Read a local file for the viewer |
| `POST /api/browse` | List folders (and optionally files) for the Browse picker |
| `POST /api/remote` | Map a GitHub repo (file list) |
| `POST /api/remote_graph` | Commit graph of a GitHub repo |
| `POST /api/remote_file` | Read a GitHub file for the viewer |
| `POST /api/state` | Rebase / merge / cherry-pick in progress, and conflicted files |
| `POST /api/sync` | Fetch, rebase or merge onto the remote, then push |
| `POST /api/conflict_file`, `/api/resolve` | Read a conflicted file as blocks; save the result and stage it |
| `POST /api/branches_info` | Branch health (ahead/behind, merged, stale, gone) |
| `POST /api/repos_status` | Quick status of many repos for the workspace |
| `POST /api/rebase_plan`, `/api/rebase_run` | Interactive rebase |
| `POST /api/gh/info`, `/api/gh/pr_preview`, `/api/gh/pr_create`, `/api/gh/pr_merge`, `/api/gh/pr_close` | Pull requests (`pr_merge` refuses failing checks unless `allow_failing`) |
| `POST /api/gh/pr_detail`, `/api/gh/pr_review`, `/api/gh/comment` | PR files, checks and conversation; submit a review |
| `POST /api/gh/checks`, `/api/gh/commit_checks`, `/api/gh/pr_checks` | CI status for many commits (badges), one commit, or a PR |
| `POST /api/gh/runs`, `/api/gh/run_jobs`, `/api/gh/job_log` | Workflow runs, jobs and steps, pending deployments; a parsed job log with the error located |
| `POST /api/gh/run_action`, `/api/gh/dispatch`, `/api/gh/workflow_inputs`, `/api/gh/deployment_review` | Re-run, cancel, start a workflow, approve or reject a deployment |
| `GET /api/ci/templates`, `POST /api/ci/template` | Workflow templates: preview or write |
| `POST /api/gh/issues`, `/api/gh/issue`, `/api/gh/issue_create`, `/api/gh/issue_state`, `/api/issue_branch` | Issues, and a branch for one |
| `POST /api/tags`, `/api/gh/releases`, `/api/gh/release_create`, `/api/gh/release_notes`, `/api/gh/release_delete` | Tags and releases |
| `POST /api/blame`, `/api/file_history`, `/api/show_file` | Blame and file history |
| `POST /api/secret_scan`, `/api/clone` | Scan staged changes for secrets; clone a repo |
| `GET /api/gh/login/status`, `POST /api/gh/login/start`, `/poll`, `/cancel`, `/logout`, `GET /api/gh/login/repos` | Login with GitHub (device flow): status without tokens, start and poll the code, log out, list the repositories the app can use |
| `GET /api/settings`, `PUT /api/settings` | Read and save preferences (JSON with `"version": 1`) |

## Contributing

Issues and pull requests are welcome. There is no build step: edit `loom.py` or `index.html` and restart.

Other tools can reuse the GitHub login without the web UI: `import loom`, then use `loom.GH_LOGIN` (or build your own `loom.GitHubLogin(client_id, app_slug)`): `start()`, `poll()`, `access_token()`, `repos()`, `logout()`. Those functions don't depend on FastAPI.

Run the tests before sending a change. They use temporary git repos and a fake GitHub, so they need no network or token:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

GitHub Actions runs the same suite on Linux and macOS for every push and pull request (`.github/workflows/tests.yml`).

MADE BY ECHO404 - Twitter: @JeffreyPeter_
