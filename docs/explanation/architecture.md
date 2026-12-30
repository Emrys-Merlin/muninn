# Architecture

**Explanation** — background and reasons, not steps.

This page describes the design. The parts are built one issue at a time.

## Three jobs, one image

| Job | What it does | Secrets |
|---|---|---|
| `muninn sync` | Runs the official Obsidian Headless client against the vault folder | Obsidian token, vault encryption password |
| `muninn import` | Turns tagged Zotero items into notes | Zotero API key |
| `muninn git` | Syncs the vault with a Git remote, both ways | SSH key for that one repository |

Each job is a container of its own, started from the same image with a different command. A job sees
only its own secrets, can restart alone, and can be left out. Whoever syncs the vault folder by other
means does not need `muninn sync`.

The jobs never call each other. They meet in the vault folder, and in a small shared status folder.

In the [deployment units](../reference/deployment.md) the three containers form one Podman pod. They
run the same image at the same version and are updated together: they share the status folder and the
config, so a mix of versions would have to understand each other's files and keys. All three therefore
follow one major tag, and going back to an earlier version means going back with all of them.

## Where data lives

| Path | Content |
|---|---|
| `/vault` | The vault, and nothing that is not part of it |
| `/state` | Per job and private to it: Git data, import records, the Obsidian client and its settings |
| `/status` | One small file per job, for the status endpoint |
| `/config` | The TOML config, read-only |

Git data stays out of `/vault` so that no other sync tool ever sees it.

## Monitoring

Two questions need two answers, so there are two endpoints.

- **`/health`: does this container work?** The container runtime asks this and restarts or rolls back
  on failure. A conflict in a note must not cause that, so conflicts do not show here.
- **`/status`: does anything need a person?** It covers all configured jobs. It answers `200` when
  everything is fine and `503` when a job failed, went silent or left an open conflict, with the
  reasons as JSON. A plain HTTP monitor such as Uptime Kuma can watch it without understanding the
  body.

Every job serves both, and `/status` reads the shared folder, so it still answers for a job whose
container is gone. A conflict counts as open for as long as its conflict copy is in the vault, or its
conflict branch is on the remote and not merged. Settling the conflict is all it takes to clear the
alert.
