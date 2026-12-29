# Push the vault to a Git remote

**How-to guide** — steps for one task you already know you want to do.

Give muninn access to one repository and push the vault there for the first time.

1. Create an empty repository on your Git host.
2. Create a key that is used for nothing else:

    ```sh
    ssh-keygen -t ed25519 -N "" -C muninn -f muninn_key
    ```

3. Add `muninn_key.pub` to the repository as a deploy key **with write access**.
4. Save the host key of the Git host next to the config, and compare its fingerprint with the one the
   host publishes. muninn never accepts an unknown host key by itself.

    ```sh
    ssh-keyscan git.example.com > known_hosts
    ssh-keygen -lf known_hosts
    ```

5. Set `remote`, `branch` and `known_hosts` in [`[git]`](../reference/configuration.md#git).
6. Pass the private key as a mounted secret, with `MUNINN_GIT_SSH_KEY_FILE` naming the file. Its
   permissions do not matter: muninn uses a private copy in its state folder.
7. Look at what would be committed:

    ```sh
    muninn git once --dry-run
    ```

8. If a file is listed that should stay out of Git, add a pattern to `ignore`. Then push:

    ```sh
    muninn git once
    ```

If the command reports files that are too large, either move them out of the vault or ignore them.
