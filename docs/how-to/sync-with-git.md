# Sync the vault with a Git remote

**How-to guide** — steps for one task you already know you want to do.

Give muninn access to one repository and sync the vault with it for the first time.

If the repository already has content, follow the steps up to the key and the config, then go on with
[Connect an existing repository](connect-existing-repository.md).

1. Create an empty repository on your Git host, without a README.
2. Create a key that is used for nothing else:

    ```sh
    ssh-keygen -t ed25519 -N "" -C muninn -f muninn_key
    ```

3. Add `muninn_key.pub` to the repository as a deploy key **with write access**.
4. Save the host key of the Git host in a file `known_hosts` next to the config file, and compare its
   fingerprint with the one the host publishes. muninn never accepts an unknown host key by itself.

    ```sh
    ssh-keyscan git.example.com > known_hosts
    ssh-keygen -lf known_hosts
    ```

    muninn finds the file there by itself. If you keep it elsewhere, set
    [`known_hosts`](../reference/configuration.md#ssh-host-keys) to its path.

5. Set `remote` and `branch` in [`[git]`](../reference/configuration.md#git).
6. Pass the private key as a mounted secret, with `MUNINN_GIT_SSH_KEY_FILE` naming the file. Its
   permissions do not matter: muninn uses a private copy in its state folder.
7. Look at what would happen:

    ```sh
    muninn git adopt --dry-run
    ```

8. If a file is listed that should stay out of Git, add a pattern to `ignore`. Then connect the
   two, which pushes the vault:

    ```sh
    muninn git adopt
    ```

If the command reports files that are too large, either move them out of the vault or ignore them.

From now on [`muninn git once`](../reference/cli.md#git-once) syncs both ways. Run
[`muninn git run`](../reference/cli.md#git-run) as a service to do so continuously. You can also start
the service first and run `muninn git adopt` in its container; it goes on by itself afterwards.

## Git LFS

muninn supports repositories that keep attachments in Git LFS, and there is nothing to turn on: the
`.gitattributes` file in the repository decides. To start with it, run `git lfs track "*.png"` in a
clone, commit `.gitattributes` and push. [Two-way Git sync](../explanation/git-sync.md#git-lfs) explains
how it works.

What to expect after turning it on:

- Files that are in the repository already stay as they are until their content changes. If you converted
  them in the clone, for example with `git add --renormalize .`, the files in the vault do not change, and
  the log does not mention them.
- The first new or changed attachments are uploaded before their commit is pushed. The log says
  `uploading … files to Git LFS`, and then nothing until the upload is done, which can take a few minutes.
  The commit appears on the remote after that.

Check before the first sync:

- The key must be allowed to **upload to LFS**, not only to push. Whether a deploy key is depends on the
  Git host. Try it with a test repository.
- With an SSH remote, most hosts hand out a short-lived token over SSH and then transfer the content
  over HTTPS, often from another host name. Allow these outgoing connections.
- An LFS server that the repository names in `.lfsconfig` is used too. One that needs credentials of its
  own is not supported.
- The state folder needs room for the changed attachments of a round, and up to about 256 MiB, or the
  largest single file, for downloads.

Outside the container, muninn also needs the `git-lfs` program.
