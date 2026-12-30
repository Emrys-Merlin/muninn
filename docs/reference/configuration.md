# Configuration

**Reference** — facts to look up, not steps.

All jobs read one TOML file. Its path is taken from `MUNINN_CONFIG`; without that variable it is
`/config/config.toml`. A missing file, an unknown key or a wrong type is an error that names the
key, and every command that reads the config exits with code 1.
[`muninn check-config`](cli.md#check-config) shows what a file resolves to.

A job checks only what it needs itself: a container that lacks the settings or secrets of another
job still starts.

## Example

Every value shown is the default; a commented line has no default.

```toml
--8<-- "config.example.toml"
```

## `[vault]`

| Key | Type | Description |
|---|---|---|
| `path` | string | The vault folder, an absolute path |
| `settings_folder` | string | Name of Obsidian's settings folder, not a path |

## `[sync]`

Options of Obsidian Headless, applied before the client starts. The sync mode is always
`bidirectional`.

| Key | Type | Allowed | Description |
|---|---|---|---|
| `vault` | string | not empty | Remote vault (name or ID) for `sync setup`; asked if not set |
| `device_name` | string | not empty | Name of this client in the version history |
| `conflict_strategy` | string | `conflict`, `merge` | What happens to a note changed on both sides: keep both versions, or merge them |
| `file_types` | array of strings | `image`, `audio`, `video`, `pdf`, `unsupported` | Attachment types that are synced; `unsupported` is every other file |
| `config_categories` | array of strings | `app`, `appearance`, `appearance-data`, `hotkey`, `core-plugin`, `core-plugin-data`, `community-plugin`, `community-plugin-data` | Setting categories that are synced; empty for none |
| `interval` | integer | ≥ 5 | Seconds between checks of the client, and first pause before a restart |
| `stable_after` | integer | ≥ 1 | Seconds the client must keep running to count as working |

The default categories are the settings that are in scope for Git, without plugin data. Plugin data
can contain API keys.

## `[git]`

| Key | Type | Allowed | Description |
|---|---|---|---|
| `remote` | string | no credentials in the URL | Repository to sync with; required by `git` |
| `branch` | string | not empty | Branch to sync |
| `known_hosts` | string | absolute path | File with the SSH host keys to trust, see [below](#ssh-host-keys) |
| `author_name`, `author_email` | string | not empty | Author of muninn's commits |
| `interval` | integer | ≥ 1 | Seconds between rounds |
| `quiet_time` | integer | ≥ 0 | Seconds without a file change before a round |
| `deletion_limit` | integer | ≥ 0 | Most files one side may delete in a round |
| `max_file_size_mib` | integer | ≥ 1 | Largest file that is committed, or downloaded from Git LFS, in MiB |
| `ignore` | array of strings | | Patterns for paths Git leaves alone |
| `conflict_copy_name` | string | uses `{stem}`, `{time}`, `{suffix}`; no `/` | Name of a conflict copy |
| `conflict_mode` | string | `copy`, `branch` | What becomes of the remote's version in a [conflict](../explanation/git-sync.md#conflicts): a copy in the vault, or a branch on the remote. The remote must support atomic pushes for `branch` |
| `conflict_branch_prefix` | string | beginning of a branch name; `branch` must not start with it | The time of the conflict in UTC follows it |
| `settings_files` | array of strings | inside the settings folder | Settings files that are synced |

In `conflict_copy_name`, `{stem}` is the file name without its extension, `{suffix}` the extension
with its dot, and `{time}` the time of the conflict in UTC, such as `2026-01-31T12-00-00`. An open
conflict is recognised by this name, so settle open conflicts before you change the setting. The same
goes for `conflict_branch_prefix`. `conflict_mode` can be changed at any time.

`ignore` applies to files that are in scope anyway (see
[Two-way Git sync](../explanation/git-sync.md#what-is-in-scope)); it cannot bring hidden files in.
If the repository tracks an ignored file, that file stays there as it is.

### SSH host keys

muninn takes the SSH host keys from the first of these that applies:

1. The file `known_hosts` names. If it cannot be read, `git` does not start.
2. A file called `known_hosts` in the folder of the config file.
3. SSH's usual files, `~/.ssh/known_hosts` and `/etc/ssh/ssh_known_hosts`.

In a container, all of these are paths inside the container. An unknown host key is never accepted.
[`muninn check-config`](cli.md#check-config) shows the file from 1 or 2; with 3 it says that
`known_hosts` is not set.

## `[import]`

| Key | Type | Description |
|---|---|---|
| `folder` | string | Folder in the vault for new notes; no hidden parts, no `..` |
| `name` | string | File name of a note without `.md`, a [template](templates.md) |
| `template` | string | Note [template](templates.md), relative to the config's folder; built-in if unset |
| `image_folder` | string | Folder in the vault for [images](templates.md#images); no hidden parts, `..` or `[ ] \| # ^` |
| `max_pdf_size_mib` | integer ≥ 1 | Largest PDF that is downloaded, in MiB |
| `tag` | string, one tag | Tag that makes [`import run`](cli.md#import-run) import an item |
| `interval` | integer ≥ 1 | Seconds between looks at the library, and the time an item must be unchanged |
| `libraries` | array of strings, each once | Libraries to watch: `"user"`, your own, and `"group:<id>"` |
| `webdav_url` | string, no credentials | [WebDAV server](../how-to/import-from-zotero.md#pdfs-on-a-webdav-server) holding the PDFs of your own library |
| `webdav_allow_http` | boolean | Accept an `http://` address |

## `[state]`

| Key | Type | Description |
|---|---|---|
| `folder` | string | Absolute path; each job uses its own subfolder |

## `[status]`

See [Monitoring](monitoring.md) for what these control.

| Key | Type | Allowed | Description |
|---|---|---|---|
| `folder` | string | absolute path | Status files, shared by all jobs |
| `jobs` | array of strings | `sync`, `import`, `git` | Jobs that `/status` expects |
| `attempts` | integer | ≥ 1 | Failed attempts in a row before `/status` turns red |
| `retry_max` | integer | ≥ 1 | Longest pause between retries, in seconds |
| `round_limit` | integer | ≥ 1 | Seconds after which a round counts as hung |
| `sync_port`, `import_port`, `git_port` | integer | port numbers that differ | HTTP port of each job |

## Environment variables

| Variable | Description |
|---|---|
| `MUNINN_CONFIG` | Path of the config file |
| `MUNINN_GIT_SSH_KEY` | Secret: the private SSH key for the repository |
| `OBSIDIAN_AUTH_TOKEN` | Secret: an Obsidian auth token, used instead of the login of `sync setup` |
| `MUNINN_ZOTERO_API_KEY` | Secret: the Zotero API key; required by `import` |
| `MUNINN_WEBDAV_USER`, `MUNINN_WEBDAV_PASSWORD` | Secrets: the WebDAV login; required with `import.webdav_url` |

Every secret has a variant with the suffix `_FILE` that names a file holding the value, for mounted
secrets (`MUNINN_GIT_SSH_KEY_FILE`). Setting both is an error. An empty variable counts as unset.
