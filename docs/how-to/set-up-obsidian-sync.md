# Set up Obsidian Sync

**How-to guide** — steps for one task you already know you want to do.

Connect a vault folder on the server to a remote vault of [Obsidian Sync](https://obsidian.md/sync)
and keep it in sync with `muninn sync`.

You need an Obsidian account with a Sync subscription and an existing remote vault. The container
must reach `registry.npmjs.org` and `github.com` (to install the client on first start) besides
Obsidian's servers.

## Start the container

With the [deployment units](../tutorials/first-deployment.md) the container is already there: go on
with [Log in and choose the vault](#log-in-and-choose-the-vault). To run it by hand:

1. In the config, check [`[sync]`](../reference/configuration.md#sync). List `sync` in
   `status.jobs`.
2. Give the container its own folders for the vault, the state and the status, writable by user
   1000, then start it. With podman, for example:

    ```sh
    podman run -d --name muninn-sync \
      -v ./config:/config:ro -v ./vault:/vault -v ./sync-state:/state -v ./status:/status \
      --userns keep-id:uid=1000,gid=1000 \
      --health-cmd 'muninn health sync' \
      ghcr.io/emrys-merlin/muninn sync run
    ```

    The state folder holds your login and the vault's encryption key: treat it like a password, and
    keep it across container replacements.

On its first start the container installs Obsidian Headless, then waits. `/status` says
`not logged in` until you have done the next step.

## Log in and choose the vault

1. Run setup in the running container, with a terminal:

    ```sh
    podman exec -it muninn-sync muninn sync setup
    ```

2. Enter the email address and password of your account when asked.
3. With two-factor authentication, enter the current code when asked.
4. Pick the remote vault from the list by name or ID. Set `sync.vault` in the config to skip the
   question.
5. For an end-to-end encrypted vault, enter the vault's encryption password when asked. This is the
   password of the vault, not the one of your account.

The running job notices that setup is done and starts the client by itself. `/status` turns green
once the client has stayed up for `sync.stable_after` seconds. Follow what it does with
`podman logs -f muninn-sync`.

Check in Obsidian on another device that a new note arrives in the vault folder, and the other way
round.

## Log in with a token instead

If you already have an Obsidian auth token, pass it as `OBSIDIAN_AUTH_TOKEN` or
[`OBSIDIAN_AUTH_TOKEN_FILE`](../reference/configuration.md#environment-variables). Setup then skips
the login. You still run it to choose the vault.

## Log in again, or change the vault

Run setup again. It stops the client while it runs. To switch to another account, first stop the
container and remove `sync/config` in the state folder.

## Change the sync options

Edit `[sync]` in the config and restart the container. The options are applied each time the client
starts.
