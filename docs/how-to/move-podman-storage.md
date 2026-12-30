# Move Podman's storage

**How-to guide** — steps for one task you already know you want to do.

Keep Podman's containers, images, volumes and secrets outside your home folder, because the home folder
is on a filesystem without support for overlay mounts. Encrypted home folders (ecryptfs) are the usual
case, home folders on NFS another. The pod then does not start, and its log says
`rootfs-overlay: creating overlay failed … invalid argument`.

!!! warning

    An encrypted home folder no longer protects what is in the new place: the **vault**, the **login to
    Obsidian Sync** and the **keys** for Git and Zotero. Choose a folder on an encrypted disk, or accept
    that whoever has the disk can read them.

    Podman no longer sees the containers, images, volumes and secrets in the old place, those of other
    applications included. They are not deleted.

1. Look at the filesystem of your home folder. `ecryptfs` or `nfs` means that you need this page:

    ```sh
    findmnt -T ~
    ```

2. If muninn has run already, [back up its state](back-up-state.md#back-up). Then stop it:

    ```sh
    systemctl --user stop muninn-pod 'muninn-*-volume.service'
    ```

3. Create a folder that only you can read, on a filesystem such as ext4, XFS or Btrfs:

    ```sh
    sudo install -d -m 700 -o $USER /var/lib/containers-$USER
    ```

4. Put this into `~/.config/containers/storage.conf`, with your user name instead of `someone`. If the
   file exists already, change only these keys:

    ```toml
    [storage]
    driver = "overlay"
    graphroot = "/var/lib/containers-someone"
    ```

    On a system with SELinux, the folder also needs the right labels, see
    [`containers-storage.conf`](https://github.com/containers/storage/blob/main/docs/containers-storage.conf.5.md#selinux-labeling).

5. Check that Podman uses it. This prints `overlay` and the new folder:

    ```sh
    podman info --format '{{.Store.GraphDriverName}} {{.Store.GraphRoot}}'
    ```

6. Create the secrets again, as in
   [step 3 of the tutorial](../tutorials/first-deployment.md#3-make-the-key-and-the-secrets). Do not copy
   them from the old storage: a copy still points to the old place. The deploy key was deleted after it was
   stored, so make a new one and replace it on the Git host.
7. If muninn has run already, [restore its state](back-up-state.md#restore). Otherwise go on with the
   tutorial.

To go back to the old storage, stop muninn and remove the keys from `storage.conf`.
