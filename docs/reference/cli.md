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
it says only whether it is set, and it lists what a job still needs to start. Exits with code 1 on a
bad config; a job that lacks something does not make the config bad.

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

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Failure: a bad config, an unhealthy job or a red status |
| 2 | Wrong usage |
