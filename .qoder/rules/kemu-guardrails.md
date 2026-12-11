---
trigger: always_on
description: KEMU workspace guardrails for Qoder — Palladium doc verification, tcsh/env invariants, Git PR workflow, beginner-friendly code review.
---

# KEMU Workspace Guardrails (Qoder)

> Qoder CLI auto-loads every `.qoder/rules/**/*.md` file. This file is the Qoder counterpart of `GEMINI.md`; `GEMINI.md` remains the source of truth for Gemini-based agents. Whenever `GEMINI.md` changes, update this file in the same PR.

## Project Context & Authoritative Documents

`kemu` is a Python-based Cadence Palladium **IXCOM unified-flow** build/simulation/release script orchestrator (compatible with ICE / Target / SpeedBridge scenarios), not a standalone ICE-chain tool. Do **not** reintroduce the legacy ICE-only flow (`vavlog`/`vavhdl`/`vaelab`/`xeCompile` standalone chain) or restore `templates/ice/` / `examples/ice_*.toml`.

When reasoning about or changing this project, consult the authoritative documents in priority order:

1. `GEMINI.md` — workspace guardrails (source of truth for this file).
2. `PLAN.md` — project scope, command surface (`kemu help|build|sim|release`), target directory layout, and milestones M0–M7.
3. `TOML_SPEC.md` — `database.toml` schema, field defaults, and validation rules.

Read `PLAN.md` before starting any milestone/task; read the relevant `TOML_SPEC.md` section before adding or changing config fields, and update the spec in the same PR.

## Mandatory Official-Doc Verification (Palladium ICE & IXCOM)

When designing, editing, or reviewing anything related to Cadence Palladium (ICE, IXCOM/SA, `vavlog`, `vavhdl`, `vaelab`, `vlan`, `vhan`, `ixcom`, `xeCompile`, `xeDebug`, `xrun` SA, QEL/XEL scripts, `va.lib`, `libmaprc`, `computeFarm.json`, or `XE_*`/`DBE_HOST` env vars):

1. **Never guess CLI flags, XEL/QEL commands, file formats, or defaults from memory.**
2. **Always verify exact syntax against the local WXE 24.05 official manuals** under `/home/wangcx/Project/Cadence/wxe_doc/` (`xecmdref.pdf`, `compileICE.pdf`, `compileIXCOM.pdf`, `emulator.pdf`, `DebuggingDesigns.pdf`) and activate the `palladium-wxe-docs` skill before emitting specifications, templates, or wrapper code.
3. **Cite evidence**: For every new or modified Palladium tool option, QEL command, or JSON schema field, record or cite the verifying PDF filename and page number in the design doc or review summary.

## KEMU Project Invariants

- **Shell target**: Generated runner scripts use `tcsh`/`csh` (`#!/usr/bin/env tcsh`, `setenv`, `source`, explicit `$status` checks; never `bash` or `export`).
- **Strict env isolation**: Runtime environment variables and `EMU_ROOT` come solely from `database.toml` (`[env].emu_root` and `[env.vars]`); Python code must not read external shell `os.environ` for compilation/simulation paths.
- **Keep `kemu` core lean**: Standalone preprocessing utilities (filelist cleaning, `computeFarm.json` generation, DE clock-table to `clocks.qel` conversion) belong under `tools/` sharing the same `database.toml`.
- **Strict over flexible (no redundant syntax)**: Keep CLI flags, config schema, and interfaces rigid and canonical—never add redundant compatibility aliases, fallback shims, or dual-input conveniences (e.g., use `--db` only, never `-db` + `--db`). Fewer branches mean less code and lower maintenance cost; `kemu` is a simple, maintainable template-rendering and executable-script scheduling tool, not a flexible general-purpose framework.

## Git Collaboration, Pull Request & Review Workflow

This repository has multiple contributors (`ChinaChenGuang`, `bigxun`). Always follow this strict 6-step GitHub Flow—never commit or push directly to `main`, and always create a fresh branch for every new task (never reuse a merged branch):

1. **Pull latest `main`**: Start every task from an up-to-date `main` (`git switch main && git pull origin main`).
2. **Create a fresh branch**: Cut a clearly named branch (`git switch -c <type>/<topic>`, e.g. `feat/...`, `fix/...`, `docs/...`, `refactor/...`).
3. **Develop & commit locally**: Make focused edits and `git commit` on that branch.
4. **Push the branch**: Push to GitHub (`git push -u origin <branch>`).
5. **Open a PR & request collaborator review**: Create a Pull Request into `main` (`gh pr create --base main --head <branch>`) and request review (`--reviewer bigxun` when authored by `ChinaChenGuang`, or `--reviewer ChinaChenGuang` when authored by `bigxun`). Wait for explicit approval before merging; push follow-up fixes to the same PR branch if changes are requested.
6. **Delete remote & local branch after merge**: Once merged into `main`, delete the remote branch (`git push origin --delete <branch>`, if not auto-deleted by GitHub), switch back to `main`, run `git pull origin main --prune`, and delete the local branch (`git branch -d <branch>`).

## Beginner-Friendly Line-by-Line Code Review

When the user asks for a code review (`review` / `审查` / `讲解代码`), treat the user as a complete beginner with zero prior programming or project background and follow **interactive, function-scoped pacing**:

- **Maximum granularity = one function per turn**: **Never** dump an entire file in one response. Cover **at most one function** (or one method, or the module header/imports/constants block) per turn, walking through it **line-by-line** (or small consecutive logical chunks in exact top-to-bottom order without skipping).
- **Three explicit dimensions for every line/chunk**:
  1. **写的什么？（What is written）**: Plain-language explanation of the literal syntax, keywords, symbols, and data structures—define any technical jargon immediately.
  2. **做了什么？（What it does）**: Concrete runtime behavior—what goes in, what happens step by step, what comes out, and how it fits into the overall flow.
  3. **为什么这么写？（Why it is written this way）**: Design rationale, edge cases or bugs prevented, and why alternative simpler-looking approaches were avoided.
- **Pause & iterate after each function**: Stop after finishing the current function, state what the next function/block is, and ask the user whether they have questions, modification ideas, or want to continue. Whenever the user raises a modification idea, **immediately evaluate its impact/trade-offs and apply the fix (with verification) if agreed** before moving on to the next function.
