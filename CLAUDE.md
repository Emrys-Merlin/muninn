# CLAUDE.md

muninn looks after an Obsidian vault on a server without a desktop app. It has three jobs, each a
subcommand and its own container from one image: `sync` (Obsidian Sync through Obsidian Headless),
`import` (literature notes from Zotero) and `git` (two-way sync with a Git remote). Read
`docs/explanation/` (architecture, git-sync, decisions) before starting an issue: those pages are the
design the issues build towards.

The project is set up like its siblings [odin](https://github.com/Emrys-Merlin/odin) and
[kita-service](https://github.com/Emrys-Merlin/kita-service); when in doubt about a convention
(layout, release, docs, deployment), do what they do.

## Workflow

- Work is tracked in GitHub issues (`gh api repos/Emrys-Merlin/muninn/issues/<n>`; milestone **MVP**
  for the first usable version). One issue per vertical slice; each issue is self-contained so a cold
  Claude Code cloud session can pick it up. Work on exactly one issue per session.
- Changes land via PRs that the maintainer reviews; CI must be green.
- Branch from `main`; any branch name is fine (cloud sessions use `claude/<slug>`). Open a PR with
  `Closes #<n>`. Never push to `main`.
- When the work on an issue is done (tests, prek and the docs build green), open the PR yourself
  without asking: this is the maintainer's explicit, standing request. Then watch it for CI and
  review comments.
- Things found outside the issue's scope: note them in the PR description or open a new issue —
  do not fix them in the same PR.
- If an issue's description turns out wrong or incomplete, say so in the PR rather than silently
  deviating.
- Open questions marked in an issue are made configurable, not guessed: ship a sensible default
  and say in the PR which default you chose.

## Release

Every merge to `main` is a release `vX.Y.Z` (git tag, GitHub Release, image on GHCR); the tag is
the only source of the version. The bump comes from the PR's label — set at most one:

| Label | Bump |
|---|---|
| *(none)* | minor (default) |
| `release:major` | major — reserved for going live (`1.0.0`) and breaking changes after that |
| `release:patch` | patch — hotfixes |
| `release:none` | nothing released, no image pushed — docs-only, CI-only, … |

Never create `v*` tags or edit `version` by hand; `.github/workflows/release.yml` does it.

The visibility of the repository and of the image package is the maintainer's to handle. Don't raise
it in PRs, issues or summaries.

## Commands

Everything goes through uv; do not use pip or ad-hoc venvs.

- `uv sync` — install
- `uv run pytest` — tests
- `uv run prek run --all-files` — ruff (lint + format) and ty; the same check CI runs
- `uv run --group docs zensical build --strict` — build the docs site; CI runs it too
- `uv run muninn --help` — the CLI

Add a runtime dependency with `uv add <pkg>` (it updates `uv.lock`; commit both).

The prek hook is installed in cloud sessions by `scripts/session-start.sh`.

## Docs

The docs site (`docs/`, nav in `mkdocs.yml`) follows Diátaxis; the conventions are in
`docs/how-to/develop/write-docs.md`. CI builds it strictly. Publishing starts once the repository is
public (`docs/how-to/develop/publish-docs.md`).

- Every page is exactly one quadrant: `tutorials/`, `how-to/`, `reference/` or `explanation/`.
  Each page starts with its quadrant line.
- English. Facts (CLI options, config keys, env vars, defaults) live once in `reference/`; other
  pages link there. The reference lists only what already works.
- A PR that changes user-visible behaviour updates the matching docs page in the same PR.
- Include repo files instead of copying them (`--8<-- "config.example.toml"`).
- Every shell snippet works in bash, zsh and fish: one `sh` snippet for all three if possible, else
  content tabs with a `bash` and a `fish` one. No `#` comments and no `<placeholders>` in snippets.
  `tests/test_docs.py` checks it; details in `docs/how-to/develop/write-docs.md`.
- Write for any operator, not for one particular deployment. Name tools from a setup only as examples
  next to the general case. Deployment-specific steps belong in the PR description, not in `docs/`.
  No personal details (names, people, the maintainer's own devices, vault or infrastructure) in
  `docs/`, issues, tests or code. Use invented papers and notes in examples.

## Design rules

- **Never lose a user's words.** No code path overwrites or deletes a vault file unless its current
  content is already in a Git commit or is byte-identical to what replaces it. No force-push, no
  history rewrite. When unsure, stop and report.
- Vault files are written atomically: temporary file outside the vault's synced content or with a name
  that sync ignores, then rename.
- Nothing but vault content goes into `/vault`; state lives in `/state`.
- Behaviour lives in the TOML config (`config.example.toml`, where every value shown is the default);
  secrets come from env vars or files named by them, and never appear in logs.
- The clock, the Zotero API and the Obsidian client are interfaces. Tests use fakes and a fixed clock;
  no test touches the network, the real time or an account. Git is the exception: its behaviour is
  the feature, so tests run the real `git` on temporary local repositories.
- Jobs are reconcile loops over (config, state, now), safe to kill at any point. A test for each
  crash window is part of the job.
- Jobs do not call each other; they share only the vault and the status folder.
- `--dry-run` shows what would happen and changes nothing, locally or remotely.
- The image must not contain Obsidian Headless (`docs/explanation/decisions.md`).

## Environment

Cloud sessions have no Obsidian or Zotero account and no podman. Anything that needs them is written
as a tutorial or how-to in `docs/` for the maintainer to execute.

Pushing changes under `.github/workflows/` needs the `workflow` scope on the session's GitHub
connection. Try the push once. If GitHub refuses it ("without `workflow` scope"), do not retry:

1. Commit the workflow change as its own commit(s), separate from everything else.
2. Export it with `git format-patch` into a `.patch` file and hand that file to the maintainer
   (send it in the session and paste it into the PR description, so it survives the container).
3. Drop those commits from the branch before pushing, and push the rest as usual.
4. Say in the PR that it needs the patch; the maintainer applies it to the PR branch locally with
   `git am`.

Cloud sessions reach GitHub through `gh api` (REST) only; `gh pr` / `gh issue` (GraphQL) do not
work there.
