# Back up and restore the state

**How-to guide** — steps for one task you already know you want to do.

Save the [state volumes](../reference/deployment.md#units) of a deployment, and bring them back.

The vault and the repository hold your notes. The state holds what muninn needs to go on where it was:
the login and keys of Obsidian Sync, the Git data and the import records. It contains **secrets**, so
keep the backup as safe as a password. The status volume needs no backup.

## Back up

```sh
systemctl --user stop muninn-pod
podman volume export muninn-sync-state -o muninn-sync-state.tar
podman volume export muninn-import-state -o muninn-import-state.tar
podman volume export muninn-git-state -o muninn-git-state.tar
systemctl --user start muninn-pod
```

Also keep a copy of `~/.config/muninn`. Podman secrets are not part of either: keep the Zotero key and
be ready to make a new deploy key.

## Restore

Restoring the `git` state is only right together with a vault that is at least as new as the backup.
If the vault was lost too, do not restore it: let Obsidian Sync fill the vault, move on without the
`git` state and [connect the repository again](connect-existing-repository.md).

1. Stop muninn:

    ```sh
    systemctl --user stop muninn-pod
    ```

2. Replace the volume with the backup, for each job you restore:

    ```sh
    podman volume rm muninn-sync-state
    podman volume create muninn-sync-state
    podman volume import muninn-sync-state muninn-sync-state.tar
    ```

3. Start it and check the status:

    ```sh
    systemctl --user start muninn-pod
    podman exec muninn-git muninn status
    ```
