# Write docs

**How-to guide** — steps for one task you already know you want to do.

How to add or change a page on this site so it fits the rest.

## Build and preview locally

```sh
uv run --group docs zensical serve
uv run --group docs zensical build --strict
```

The first is a live preview on <http://localhost:8000>, the second is what CI runs; warnings fail.

The site source is `docs/`, its configuration and navigation are in `mkdocs.yml`. A new page
must be added to `nav` there. Publishing the built site is a separate switch:
[Publish the docs site](publish-docs.md).

## Pick the quadrant

The site follows [Diátaxis](https://diataxis.fr). Every page is exactly one of:

| Quadrant | Folder | Answers | Voice |
|---|---|---|---|
| Tutorial | `tutorials/` | "Teach me" — a lesson for a beginner | "We …", one path, every step shows what you should see |
| How-to guide | `how-to/` | "How do I …?" — one task, reader knows the goal | Imperative steps, no background |
| Reference | `reference/` | "What exactly is …?" — facts | Dry, complete, structured like the code |
| Explanation | `explanation/` | "Why …?" — understanding | Prose, may discuss alternatives |

If a page starts doing two jobs, split it and link between the parts. Each page starts with its
quadrant line (copy it from a page in the same folder).

## Rules

- **English.**
- **Facts live in `reference/` once.** Command syntax, config keys, defaults, placeholders: other
  pages link to the reference instead of repeating them.
- **Behaviour changes update the docs.** A PR that changes something a user or operator notices
  updates the matching page in the same PR.
- **Include, don't copy, repo files.** `--8<-- "config.example.toml"` (pymdownx.snippets, paths
  relative to the repo root) keeps the page in sync with the file. A missing file fails the
  build.
- **Links are relative** (`../reference/cli.md`), so the strict build can check them.
- **Only what is specific to muninn.** Generic host setup (creating a VM, installing an OS,
  installing podman) is not documented here; pages start from a running machine and link to
  upstream docs where needed.
- **Any operator, not one deployment.** Name tools from a particular setup only as examples next to
  the general case. Setup-specific steps belong in the PR description.

## Shell snippets

Every snippet works when pasted into bash, zsh and fish. `tests/test_docs.py` checks the syntax with
each of these shells.

- **One snippet for all three, if possible**, marked `sh`. Write a short loop out, and use a program
  instead of a shell feature: `systemd-ask-password` instead of `read -s`, for example. Loops, `if`,
  heredocs and setting variables differ in fish.
- **No `#` comments.** An interactive zsh takes them for arguments. Say it in the text instead.
- **No placeholders in angle brackets.** Every shell takes `<branch>` for a redirection. Use an
  invented value and say what to replace.
- **Content tabs where one snippet is not enough.** Mark the snippets `bash` (for bash and zsh) and
  `fish`, and use exactly these titles, so that a reader's choice applies to all pages:

````md
=== "bash / zsh"

    ```bash
    export MUNINN_CONFIG=config.toml
    ```

=== "fish"

    ```fish
    set -x MUNINN_CONFIG config.toml
    ```
````

## Diagrams

Mermaid works in fenced code blocks:

````md
```mermaid
flowchart LR
  fetch[Fetch] --> merge[Merge] --> push[Push]
```
````
