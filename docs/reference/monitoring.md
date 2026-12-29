# Monitoring

**Reference** — facts to look up, not steps.

Every running job serves both endpoints on its own port (`sync_port`, `import_port`, `git_port` in
[`[status]`](configuration.md#status)), on all interfaces, without authentication. Why there are two is
explained in
[Architecture](../explanation/architecture.md#monitoring).

Paths other than these two answer 404.

## `/health`

Whether this container's own loop runs.

| Code | Body | When |
|---|---|---|
| 200 | `{"healthy": true}` | The loop runs, also while a job fails, waits to retry or needs a person |
| 503 | `{"healthy": false}` | A round has taken longer than `round_limit`, or the loop has stopped |

## `/status`

Whether anything needs a person, over all jobs listed in `status.jobs`. The answer comes from the
status folder, so any job answers for all of them.

| Code | Body |
|---|---|
| 200 | `{"ok": true, "reasons": []}` |
| 503 | `{"ok": false, "reasons": [{"job": "git", "reason": "…"}]}` |

A job is red when:

| Condition | `reason` |
|---|---|
| It never wrote a status file | `no status file: the job never started` |
| Its status file cannot be read | `damaged status file` |
| It cannot continue until a person acts (at once) | `needs a person: …` |
| It reports an open problem (at once) | the problem |
| `attempts` rounds in a row failed | `failed N times in a row: …` |
| It gave no sign of life when one was due | `overdue: no sign of life since …` |

What to do about the reasons of the `git` job is in
[Fix the Git sync](../how-to/fix-git-sync.md).

A waiting job gives a sign of life every 30 seconds and is overdue after 5 minutes without one;
during a round, after `round_limit`.

After a failure the pause before the next round doubles each time, from the job's interval up to
`retry_max`. A round that was cut off by a crash or a kill counts as a failed attempt.

Secret values and credentials in URLs are replaced by `***` in reasons and logs.

## Reasons of the sync job

| `reason` contains | Meaning |
|---|---|
| `not logged in` | No login yet: run [`muninn sync setup`](cli.md#sync-setup) |
| `sync is not set up` | No remote vault chosen yet: run setup |
| `rejected the login or the encryption key` | Run setup again |
| `the vault folder … does not exist` | The vault is not mounted |
| `Obsidian Headless is not installed` | The download or install failed; it is retried |
| `the client keeps exiting` | It exited `attempts` times in a row; see the log |

The job judges the client by its process and exit code only: a client that runs but cannot reach
Obsidian's servers shows in the log, not here.

## Status files

`<folder>/<job>.json`, replaced atomically.

| Key | Content |
|---|---|
| `updated` | Time of the last sign of life |
| `expected_by` | When the next one is due |
| `last_success` | Time of the last successful round, or null |
| `last_failure` | `{"at": …, "reason": …}`, or null |
| `failures` | Failed rounds in a row |
| `problems` | Open problems |
| `needs_person` | Why a person must act, or null |
| `running_since` | Start of the round in progress, or null |

Times are ISO 8601 with a time zone.
