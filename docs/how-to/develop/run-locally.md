# Run locally

**How-to guide** — steps for one task you already know you want to do.

Install, run the tests and checks. Nothing here needs an Obsidian or Zotero account.

The rules for working on muninn (one issue per PR, branches, no pushes to `main`) are in
[`CLAUDE.md`](https://github.com/Emrys-Merlin/muninn/blob/main/CLAUDE.md), the entry point
for contributors.

## Install

You need [uv](https://docs.astral.sh/uv/) and git. Everything goes through uv; do not use pip or
an ad-hoc virtualenv.

```sh
git clone https://github.com/Emrys-Merlin/muninn.git
cd muninn
uv sync
uv run prek install
```

`uv sync` installs Python 3.14 (from `.python-version`) and the dev tools. The last line is optional:
it runs ruff and ty on every commit.

`uv run muninn --version` should now print a version. It is derived from the latest `vX.Y.Z` git
tag, so a clone without tags shows a `0.1.dev`-something version (see [Release](release.md)).

## Run the tests and checks

These are the same commands CI runs on every PR:

```sh
uv run pytest
uv run prek run --all-files
uv run --group docs zensical build --strict
```

They run all tests (offline), ruff (lint and format) and ty (types), and build the docs site, where
warnings fail. The tests also check the shell snippets of the docs, each with the shells that are
installed: bash, zsh and fish.

If `prek` reformatted files, look at the diff, stage it and run it again.

## Build the container image

```sh
podman build -f Containerfile -t muninn .
podman run --rm muninn --version
```

It prints `0.0.0+unknown` unless you build with `--build-arg VERSION=…`.
