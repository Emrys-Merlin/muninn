# Upgrade muninn

**How-to guide** — steps for one task you already know you want to do.

Get new releases into a [deployment with the Quadlet units](../tutorials/first-deployment.md).

All three containers follow the same [major tag](../reference/deployment.md#health-restarts-and-updates),
so one run of `podman auto-update` updates them together.

1. See what would be updated:

    ```sh
    podman auto-update --dry-run
    ```

2. Update:

    ```sh
    podman auto-update
    ```

    The column `UPDATED` says `true` for a unit that runs the new image. `rolled back` means the new
    container did not become healthy and the previous image runs again.

3. Check that all three run the same version, and the status:

    ```sh
    podman exec muninn-sync muninn --version
    podman exec muninn-import muninn --version
    podman exec muninn-git muninn --version
    podman exec muninn-git muninn status
    ```

    If one job was rolled back and the others were not,
    [roll all of them back](roll-back.md) and report the release.

To update every day without asking, enable Podman's timer:

```sh
systemctl --user enable --now podman-auto-update.timer
```

It updates all containers of this user that have auto-update on, not only muninn's.

## Changes to the units

`podman auto-update` changes the image only. When a release changes files in `deploy/quadlet/` or the
config, its notes should say so: copy the changed units again, keeping your own edits (such as
`PublishPort`), then run `systemctl --user daemon-reload` and
`systemctl --user restart muninn-pod`.

## A new major version

The units stay on their major tag. Read the release notes, then change the tag in all three
`.container` files in `~/.config/containers/systemd/muninn/`, reload and restart as above.
