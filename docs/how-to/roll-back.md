# Roll back a release

**How-to guide** — steps for one task you already know you want to do.

Go back to an earlier version when a release is healthy but does not do what it should. A release that
does not become healthy is rolled back by [`podman auto-update`](upgrade.md) itself.

1. Find the last good version under
   [Releases](https://github.com/Emrys-Merlin/muninn/releases), for example `0.4.1`.
2. Put it into all three units:

    ```sh
    cd ~/.config/containers/systemd/muninn
    sed -i 's|^Image=\(.*\):.*|Image=\1:0.4.1|' muninn-*.container
    ```

3. Restart:

    ```sh
    systemctl --user daemon-reload
    systemctl --user restart muninn-pod
    ```

4. Check `podman exec muninn-git muninn --version` and `muninn status`. If an older version cannot
   read the state that the newer one wrote, [restore your backup](back-up-state.md#restore).

A full version tag never moves, so nothing updates while it is set. To follow releases again, set the
tag back to the major number with the same `sed` command and restart.
