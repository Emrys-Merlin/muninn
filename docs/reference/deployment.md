# Deployment units

**Reference** — facts to look up, not steps.

[`deploy/quadlet/`](https://github.com/Emrys-Merlin/muninn/tree/main/deploy/quadlet) holds
[Quadlet](https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html) units that run muninn
with rootless Podman and systemd. Podman's generator of versions 5.4.2 and 5.7.0 accepts them in a
dry run; older versions were not tried.
[Deploy muninn](../tutorials/first-deployment.md) installs them.

## Units

| File | systemd unit | Podman name | What it is |
|---|---|---|---|
| `muninn.pod` | `muninn-pod.service` | pod `muninn` | The pod. Starting it starts the jobs |
| `muninn-sync.container` | `muninn-sync.service` | container `muninn-sync` | [`sync run`](cli.md#sync-run) |
| `muninn-import.container` | `muninn-import.service` | container `muninn-import` | [`import run`](cli.md#import-run) |
| `muninn-git.container` | `muninn-git.service` | container `muninn-git` | [`git run`](cli.md#git-run) |
| `muninn-vault.volume` | `muninn-vault-volume.service` | volume `muninn-vault` | The vault |
| `muninn-status.volume` | `muninn-status-volume.service` | volume `muninn-status` | The status files |
| `muninn-sync-state.volume` | `muninn-sync-state-volume.service` | volume `muninn-sync-state` | State of `sync` |
| `muninn-import-state.volume` | `muninn-import-state-volume.service` | volume `muninn-import-state` | State of `import` |
| `muninn-git-state.volume` | `muninn-git-state-volume.service` | volume `muninn-git-state` | State of `git` |

## Mounts

| In the container | Source | Containers | SELinux option |
|---|---|---|---|
| `/config` | the folder `~/.config/muninn`, read-only | all | `z`, shared |
| `/vault` | `muninn-vault` | all | `z`, shared |
| `/status` | `muninn-status` | all | `z`, shared |
| `/state` | the job's own state volume | one | `Z`, private |

Each job writes to `/state/<job>` in its volume.

## Files in `~/.config/muninn`

| File | Content |
|---|---|
| `config.toml` | The [configuration](configuration.md) of all jobs |
| `sync.env`, `import.env`, `git.env` | Environment of one job, copied from `deploy/quadlet/<job>.env.example`. Each must exist |
| `known_hosts` | SSH host key of the Git remote, [found by its name](configuration.md#ssh-host-keys) |

A [note template](templates.md) goes into the same folder.

## Secrets and variables

| Podman secret | Container | Mounted at | Variable | Set in |
|---|---|---|---|---|
| `muninn-git-ssh-key` | `muninn-git` | `/run/secrets/muninn-git-ssh-key` | `MUNINN_GIT_SSH_KEY_FILE` | the unit |
| `muninn-zotero-api-key` | `muninn-import` | `/run/secrets/muninn-zotero-api-key` | `MUNINN_ZOTERO_API_KEY_FILE` | the unit |
| `muninn-obsidian-token`, optional | `muninn-sync` | `/run/secrets/muninn-obsidian-token` | `OBSIDIAN_AUTH_TOKEN_FILE` | `sync.env`; both lines are commented out |
| `muninn-webdav-user`, optional | `muninn-import` | `/run/secrets/muninn-webdav-user` | `MUNINN_WEBDAV_USER_FILE` | `import.env`; both lines are commented out |
| `muninn-webdav-password`, optional | `muninn-import` | `/run/secrets/muninn-webdav-password` | `MUNINN_WEBDAV_PASSWORD_FILE` | `import.env`; both lines are commented out |

`MUNINN_CONFIG` is `/config/config.toml` in every env file. The variables are described in
[Configuration](configuration.md#environment-variables).

## User

The image runs as user and group 1000. The pod has `UserNS=keep-id:uid=1000,gid=1000`, which maps
them to the user who runs Podman. Volumes and the config folder therefore belong to that user on the
host.

## Ports

Each job listens on its [own port](configuration.md#status) (8081, 8082, 8083) inside the pod. None is
published: `muninn.pod` has one commented line, `PublishPort=127.0.0.1:8081:8081`.

## Health, restarts and updates

| Setting | Value | Effect |
|---|---|---|
| `HealthCmd` | `muninn health <job>` | Asks [`/health`](monitoring.md#health), not `/status` |
| `HealthInterval`, `HealthTimeout`, `HealthRetries` | 30 s, 30 s, 3 | |
| `HealthStartPeriod` | 2 min | Failures in this time do not count |
| `HealthOnFailure` | `kill` | An unhealthy container is killed and started again |
| `Notify` | `healthy` | The unit counts as started once the container is healthy |
| `Restart`, `RestartSec` | `always`, 10 s | |
| `TimeoutStartSec` | 900 s | Includes pulling the image |
| `StopTimeout`, `TimeoutStopSec` | 120 s, 150 s | Time a round gets to finish on stop |
| `AutoUpdate` | `registry` | `podman auto-update` follows the tag |
| `Image` | `ghcr.io/emrys-merlin/muninn:0` | The major tag, the same in all three |

A job that waits for a person is healthy. So is the `sync` job while it installs its client on first
start.
