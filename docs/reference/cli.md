# CLI

**Reference** — facts to look up, not steps.

```text
muninn [-h] [--version] command
```

| Option | Description |
|---|---|
| `-h`, `--help` | Print the help and exit |
| `--version` | Print the version and exit |

Without a command, `muninn` prints its usage and exits with code 2. The commands that read the
config find it as described in [Configuration](configuration.md).

## check-config

```text
muninn check-config
```

Validates the [config](configuration.md) and prints the resolved settings as TOML. For each secret
it says only whether it is set, and it lists what a job still needs to start and warns of settings that
do not work together. Exits with code 1 on a
bad config; a job that lacks something does not make the config bad.

## import once

```text
muninn import once [--dry-run] [--library <library>] <item key>
```

Writes the [literature note](templates.md) of one item of a Zotero library: the personal one of the
API key's owner, or with `--library group:<id>` a group's. The note is created, never replaced. With `--dry-run` it is printed with its path and
nothing is written, and no PDF is downloaded. Exits with code 1, saying why, if the item cannot be imported.

## import run

```text
muninn import run
```

Every `import.interval` seconds, writes a note for each item of the `import.libraries` that has the tag
`import.tag` and then removes that tag. Runs until SIGTERM or SIGINT and serves
[`/health` and `/status`](monitoring.md) on `status.import_port`. Exits with code 1 at start on a bad
config or template; everything else is reported by `/status` while it keeps running.

- An item is imported once it, its PDFs and their annotations did not change for one interval.
- A tag on an attachment, child note or annotation counts for the item it belongs to. The tag is
  matched exactly, upper and lower case included.
- A tag added again after an import gives another note.
- An item that cannot be imported keeps the tag and is listed in `/status` with title and reason,
  also while it waits for the next attempt.
- The trigger tag is left out of the note's `tags`.
- A library that the key may not write to is listed in `/status`; the others are imported. If no
  library can be used, the job needs a person.

## health

```text
muninn health {sync,import,git}
```

Asks [`/health`](monitoring.md#health) of the job running on this host, on its configured port.
Exits with code 0 if it answers 200, else 1. Meant as the container's health check command.

## status

```text
muninn status
```

Prints the body of [`/status`](monitoring.md#status), computed from the status folder; no job needs
to be running. Exits with code 0 if all is well, else 1.

## sync setup

```text
muninn sync setup [--dry-run]
```

Installs the client if needed, logs in to Obsidian, asks for the remote vault and applies the
options of [`[sync]`](configuration.md#sync). Needs a terminal. A running `sync run` stops its
client meanwhile and starts it again afterwards. With `--dry-run` it prints what it would run.

## sync run

```text
muninn sync run [--dry-run]
```

Keeps `ob sync --continuous` running and serves [`/health` and `/status`](monitoring.md) on
`sync_port`. It installs the pinned version of Obsidian Headless into the state folder on first
start and after an update of the pin. The client's output goes to the log, with secrets removed. A
client that exits is restarted after `sync.interval` seconds, doubling each time up to
`status.retry_max`. With `--dry-run` it prints what it would run and exits.

## git adopt

```text
muninn git adopt [--base COMMIT | --keep-all] [--dry-run] [--allow-deletions N]
```

Connects the vault to the repository. It is needed once, before `git once` and `git run`; a second
time it is refused. How to choose is explained in
[Connect an existing repository](../how-to/connect-existing-repository.md).

| Option | Description |
|---|---|
| *(none)* | If the remote is empty, push the vault. Otherwise list the files that are only in the vault, only in the repository or different in both, and change nothing |
| `--base COMMIT` | The vault last matched this commit of the branch: merge what both sides changed since then |
| `--keep-all` | Keep the files of both sides. Where they differ, the vault's version keeps the name and the repository's becomes a conflict copy, whatever `conflict_mode` says; for settings files, the vault's version wins |
| `--dry-run` | Show what would happen; changes nothing |
| `--allow-deletions N` | As for `git once` |

Exits with code 0 if the two are connected or the differences were listed, else 1.

## git once

```text
muninn git once [--dry-run] [--allow-deletions N]
```

Needs [`git adopt`](#git-adopt) first. Runs one round of the [two-way sync](../explanation/git-sync.md): commits the vault's current files,
merges the remote branch, pushes, and brings the remote's changes into the vault. Before that it waits
until no file has changed for [`quiet_time`](configuration.md#git), for an hour at most, and for a
minute at most if another muninn process is working.

| Option | Description |
|---|---|
| `--dry-run` | List what would be committed (`commit:`) and what would change in the vault (`vault:`) and which conflict branch would be pushed (`branch:`); changes nothing and does not wait |
| `--allow-deletions N` | Raise the `deletion_limit` to N for this one round, for deletions on either side |

Prints open problems, such as conflicts or files that are too large. Exits with code 0 if the round worked, even
with open problems, and 1 if it failed or a guard stopped it.

## git run

```text
muninn git run
```

Runs a round like that of `git once` every [`interval`](configuration.md#git) seconds until it gets
SIGTERM or SIGINT, and serves [`/health` and `/status`](monitoring.md). A round in which the vault is
not quiet is skipped. After a failure the pause grows as described in [Monitoring](monitoring.md#status).

If the vault is not connected yet, is missing or a guard stops a round, it keeps running, reports that
in `/status` and tries again every `interval` seconds. `git adopt` and `git once` can be run in the same
container meanwhile; only one process works at a time.

On SIGTERM a fetch or push under way is cut off; otherwise the round is finished. Exits with code 0,
or 1 on a bad config.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Failure: a bad config, a failed round, an unhealthy job or a red status |
| 2 | Wrong usage |
