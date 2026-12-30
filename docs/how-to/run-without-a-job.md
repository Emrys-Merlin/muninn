# Run without one of the jobs

**How-to guide** — steps for one task you already know you want to do.

Leave a job out of a [deployment with the Quadlet units](../tutorials/first-deployment.md), for
example `sync` because another tool already brings the vault to the server.

1. In the config, list only the jobs you keep in
   [`status.jobs`](../reference/configuration.md#status):

    ```toml
    jobs = ["import", "git"]
    ```

    Without this, `/status` stays red for the job that never starts.

2. Stop the job and remove its unit (skip the stop on a new setup):

    ```sh
    systemctl --user stop muninn-sync
    rm ~/.config/containers/systemd/muninn/muninn-sync.container \
      ~/.config/containers/systemd/muninn/muninn-sync-state.volume
    systemctl --user daemon-reload
    systemctl --user restart muninn-pod
    podman exec muninn-git muninn status
    ```

3. Remove its status file, state and secret if you no longer want them:

    ```sh
    podman exec muninn-git rm -f /status/sync.json
    podman volume rm muninn-sync-state
    ```

    The secrets of the other jobs are `muninn-git-ssh-key` and `muninn-zotero-api-key`
    ([which belongs to which](../reference/deployment.md#secrets-and-variables)).

## The vault is a folder on the host

Without `sync`, something else must write the vault. To use a host folder instead of the volume,
replace `muninn-vault.volume:/vault:z` in the remaining `.container` files by the folder, for example
`%h/vault:/vault:z`, and remove `muninn-vault.volume`. The folder must be writable by the user who runs
Podman. `z` relabels it on SELinux systems.

## The published port

`muninn.pod` shows port 8081, which is the `sync` job's. Without `sync`, publish 8082 or 8083.

## Without import or git

Leave out its `.container` file and the secret in the same way. Without `git`, the `[git]` section
needs no `remote`.
