# Watch `/status` with an HTTP monitor

**How-to guide** — steps for one task you already know you want to do.

Get an alert when a job fails, goes silent or needs you, with any monitor that can check an HTTP
status code (Uptime Kuma, for example).

1. In the config, set `status.jobs` to the jobs you run. A listed job that never started keeps
   `/status` red.
2. Mount the same status folder into every job's container.
3. Make one job's port reachable for the monitor, and only for it: the endpoints have no
   authentication. The ports are in [`[status]`](../reference/configuration.md#status).
4. Add an HTTP check of `http://<host>:<port>/status` to the monitor, expecting status 200.
5. Let the container runtime check each container with
   [`muninn health <job>`](../reference/cli.md#health), not with `/status`: a conflict must not
   restart a container.
6. When the alert fires, open the URL (or run [`muninn status`](../reference/cli.md#status) in a
   container) to read the [reasons](../reference/monitoring.md#status).

If the host itself can go down, the monitor belongs on another machine. All jobs answer with the
same result, so checking a second job's port only helps when the first container is gone.
