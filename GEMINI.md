# KEMU Workspace Guardrails

## Mandatory Official-Doc Verification (Palladium ICE & IXCOM)

When designing, editing, or reviewing anything related to Cadence Palladium (ICE, IXCOM/SA, `vavlog`, `vavhdl`, `vaelab`, `vlan`, `vhan`, `ixcom`, `xeCompile`, `xeDebug`, `xrun` SA, QEL/XEL scripts, `va.lib`, `libmaprc`, `computeFarm.json`, or `XE_*`/`DBE_HOST` env vars):

1. **Never guess CLI flags, XEL/QEL commands, file formats, or defaults from memory.**
2. **Always verify exact syntax against the local WXE 25.08 official manuals** under `${WXE_DOC_DIR}/pdf/` (`xecmdref.pdf`, `compileICE.pdf`, `compileIXCOM.pdf`, `emulator.pdf`, `DebuggingDesigns.pdf`) and activate the `palladium-wxe-docs` skill before emitting specifications, templates, or wrapper code.
3. **Cite evidence**: For every new or modified Palladium tool option, QEL command, or JSON schema field, record or cite the verifying PDF filename and page number in the design doc or review summary.

## KEMU Project Invariants

- **Shell target**: Generated runner scripts use `tcsh`/`csh` (`#!/usr/bin/env tcsh`, `setenv`, `source`, explicit `$status` checks; never `bash` or `export`).
- **Strict env isolation**: Runtime environment variables and `EMU_ROOT` come solely from `database.toml` (`[env].emu_root` and `[env.vars]`); Python code must not read external shell `os.environ` for compilation/simulation paths.
- **Keep `kemu` core lean (Template vs `tools/` boundary)**: Jinja2 templates (`templates/`) are only for scripts/configs whose skeleton is mostly fixed while a few fields vary per database, build, or session. Artifacts generated once per project/RTL/CRG cycle (e.g., DE CRG clock-table to `clocks.qel`, cluster `computeFarm.json`, Verdi Lib) must NOT be Jinja2 templates—implement them as standalone scripts under `tools/` sharing the same `database.toml`.
- **Strict over flexible (no redundant syntax)**: Keep CLI flags, config schema, and interfaces rigid and canonical—never add redundant compatibility aliases, fallback shims, or dual-input conveniences (e.g., use `--db` only, never `-db` + `--db`). Fewer branches mean less code and lower maintenance cost; `kemu` is a simple, maintainable template-rendering and executable-script scheduling tool, not a flexible general-purpose framework.

## Git Collaboration, Pull Request & Review Workflow

This repository has multiple contributors (`ChinaChenGuang`, `bigxun`). Always follow this strict 6-step GitHub Flow—never commit or push directly to `main`, and always create a fresh branch for every new task (never reuse a merged branch):

1. **Pull latest `main`**: Start every task from an up-to-date `main` (`git switch main && git pull origin main`).
2. **Create a fresh branch**: Cut a clearly named branch (`git switch -c <type>/<topic>`, e.g. `feat/...`, `fix/...`, `docs/...`, `refactor/...`).
3. **Develop & commit locally**: Make focused edits and `git commit` on that branch.
4. **Push the branch**: Push to GitHub (`git push -u origin <branch>`).
5. **Open a PR & request collaborator review**: Create a Pull Request into `main` (`gh pr create --base main --head <branch>`) and request review (`--reviewer bigxun` when authored by `ChinaChenGuang`, or `--reviewer ChinaChenGuang` when authored by `bigxun`). Wait for explicit approval before merging; push follow-up fixes to the same PR branch if changes are requested.
6. **Delete remote & local branch after merge**: Once merged into `main`, delete the remote branch (`git push origin --delete <branch>`, if not auto-deleted by GitHub), switch back to `main`, run `git pull origin main --prune`, and delete the local branch (`git branch -d <branch>`).

## Session-Start Sync & Cross-Agent Handoff Protocol

To keep both contributors (`ChinaChenGuang`, `bigxun`) and their local AI agents (`Antigravity` / `Qoder`) dynamically in sync without extra infrastructure, use GitHub PRs as the shared status bus:

1. **Session-Start / Daily Sync Check (read-only)**: When starting a new working session or triggered by a daily sync check, inspect all open PRs, reviews, and latest comments via `gh api` (plus local `main` vs `origin/main` and merged branch status) and report a concise prioritized list:
   - **Action needed by me**: Collaborator PRs requesting my review or re-review (`STATUS: READY_FOR_REVIEW`).
   - **Updates on my PRs**: PRs with `CHANGES_REQUESTED` needing fixes, or `APPROVED` ready to merge and clean up branches.
   - **Local sync hygiene**: Local `main` behind `origin/main`, or already-merged local branches not yet deleted.
2. **Cross-Agent Handoff Notification**: Whenever an AI agent opens a PR, pushes fixes for re-review, or submits a review, it must:
   - Assign the collaborator as reviewer (`bigxun` <-> `ChinaChenGuang`).
   - Include a single-line structured handoff marker with an `@mention` in the PR comment or review body so the other contributor's AI agent can deterministically identify ownership on its next sync:
     - `STATUS: READY_FOR_REVIEW` — new PR opened or requested fixes pushed for re-review
     - `STATUS: CHANGES_REQUESTED` — review feedback requiring follow-up changes
     - `STATUS: APPROVED_READY_TO_MERGE` — approved; ready for the author to merge and delete the branch
3. **Immediate Bug-Fix & Real-Time PR Monitoring**:
   - When an unambiguous bug or collaborator `CHANGES_REQUESTED` defect is confirmed, fix it immediately (with targeted regression tests), re-run the full `unittest` suite, push to the PR branch, and notify `@collaborator` with `STATUS: READY_FOR_REVIEW`.
   - For active open PRs awaiting review, prefer `gh event listen --resource <pr_url> --event com.github.pull_request.review.submitted.v1,com.github.pull_request.state.changed.v1` in the background (and read current PR state immediately after attaching, since earlier events are not replayed) instead of manual polling.
   - **Daytime Repo-Wide New-PR / Branch Watcher (10:00–21:00)**: Because `gh event listen` only tracks existing PR URLs, both contributors' AI agents (`Antigravity` and `Qoder`) should maintain a standing read-only background scheduled task on cron `*/10 10-20 * * *` (every 10 minutes from 10:00 to 20:50 local time; completely silent from 21:00 to 09:59) querying `gh api repos/ChinaChenGuang/myemu/pulls?state=open` and `gh api repos/ChinaChenGuang/myemu/branches`. Report details only when a new collaborator PR/branch or actionable review/state change appears (stay minimal when unchanged, never perform write actions automatically), replacing fixed daily 10:30/14:00 sync crons.

## Beginner-Friendly Line-by-Line Code Review

When the user asks for a code review (`review` / `审查` / `讲解代码`), treat the user as a complete beginner with zero prior programming or project background and follow **interactive, function-scoped pacing**:

- **Maximum granularity = one function per turn**: **Never** dump an entire file in one response. Cover **at most one function** (or one method, or the module header/imports/constants block) per turn, walking through it **line-by-line** (or small consecutive logical chunks in exact top-to-bottom order without skipping).
- **Three explicit dimensions for every line/chunk**:
  1. **写的什么？（What is written）**: Plain-language explanation of the literal syntax, keywords, symbols, and data structures—define any technical jargon immediately.
  2. **做了什么？（What it does）**: Concrete runtime behavior—what goes in, what happens step by step, what comes out, and how it fits into the overall flow.
  3. **为什么这么写？（Why it is written this way）**: Design rationale, edge cases or bugs prevented, and why alternative simpler-looking approaches were avoided.
- **Pause & iterate after each function**: Stop after finishing the current function, state what the next function/block is, and ask the user whether they have questions, modification ideas, or want to continue. Whenever the user raises a modification idea, **immediately evaluate its impact/trade-offs and apply the fix (with verification) if agreed** before moving on to the next function.
