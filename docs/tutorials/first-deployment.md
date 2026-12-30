# Deploy muninn

**Tutorial** — a lesson to follow from start to finish.

We run all three jobs on a server, first with a **test vault and a test repository**. When we have
seen a note travel both ways, we switch to the real ones. What each unit contains is listed in
[Deployment units](../reference/deployment.md).

!!! note

    This lesson was written from the code and the units, which Podman's generator accepts in a dry
    run. It has not yet been run on a live machine. Where you see something else than described,
    stop before you go on to your real vault.

## What we need

- A Linux server with systemd, git and rootless [Podman](https://podman.io) 5.4 or newer.
- Podman's storage on a filesystem that supports overlay mounts. By default it is in your home folder,
  and an encrypted home folder (ecryptfs) or one on NFS does not support them. If you have one,
  [move the storage](../how-to/move-podman-storage.md) before you start.
- An Obsidian account with a Sync subscription, and a new remote vault called `muninn-test` with one
  note in it, `Welcome.md`, synced from Obsidian on a computer or phone.
- A new, **empty** Git repository, without a README, and a computer that can clone it.
- A Zotero account. Zotero has no test library: the import removes its tag from a real item, so we
  make an item just for this.

Run all commands on the server, as the user who will own the containers.

Check the version of Podman:

```sh
podman --version
```

It must be at least 5.4. An older version skips the units it does not understand, and step 4 then
fails with `Unit muninn-pod.service not found`.

## 1. Get the files

```sh
git clone https://github.com/Emrys-Merlin/muninn.git
cd muninn
mkdir -p ~/.config/muninn ~/.config/containers/systemd/muninn
cp deploy/quadlet/*.pod deploy/quadlet/*.container deploy/quadlet/*.volume \
  ~/.config/containers/systemd/muninn/
cp deploy/quadlet/sync.env.example ~/.config/muninn/sync.env
cp deploy/quadlet/import.env.example ~/.config/muninn/import.env
cp deploy/quadlet/git.env.example ~/.config/muninn/git.env
cp config.example.toml ~/.config/muninn/config.toml
```

## 2. Edit the config

In `~/.config/muninn/config.toml`, set this key in the `[git]` section, to the address of the test
repository:

```toml
remote = "git@git.example.com:someone/muninn-test.git"
```

The containers see the folder `~/.config/muninn` as `/config`, and nothing else of your home folder. A
path in the config is always a path inside the container.

## 3. Make the key and the secrets

Create the SSH key, add `muninn_key.pub` to the test repository as a deploy key **with write access**,
and save the host key, as in steps 2 to 4 of
[Sync the vault with a Git remote](../how-to/sync-with-git.md):

```sh
ssh-keygen -t ed25519 -N "" -C muninn -f muninn_key
ssh-keyscan git.example.com > ~/.config/muninn/known_hosts
ssh-keygen -lf ~/.config/muninn/known_hosts
podman secret create muninn-git-ssh-key muninn_key
rm muninn_key
```

The fingerprint printed must be the one your Git host publishes. muninn finds `known_hosts` by itself,
because it lies next to `config.toml`.

[Create a Zotero API key](../how-to/import-from-zotero.md#create-the-api-key), then store it without
leaving it in the shell history:

```sh
systemd-ask-password -n "Zotero API key:" | podman secret create muninn-zotero-api-key -
```

`podman secret ls` now lists `muninn-git-ssh-key` and `muninn-zotero-api-key`.

## 4. Start

```sh
loginctl enable-linger
systemctl --user daemon-reload
systemctl --user start muninn-pod
```

`enable-linger` lets the containers run while you are logged out and start at boot. The first start
pulls the image and takes a few minutes. Then:

```sh
podman ps
```

shows `muninn-sync`, `muninn-import` and `muninn-git` (and the pod's infra container) as running and,
after half a minute or so, `healthy`. If one is missing, `journalctl --user -u muninn-git` (or the
unit of that job) says why. If the pod itself does not start and its log says `creating overlay failed`,
[move Podman's storage](../how-to/move-podman-storage.md).

```sh
podman exec muninn-git muninn status
```

prints `"ok": false` with two reasons, both expected:

- `sync`: `needs a person: not logged in to Obsidian: …`
- `git`: `needs a person: the vault is not connected to the repository yet; …`

While sync is still installing its client, its reason can be missing or different; ask again after a
minute.

## 5. Log in to Obsidian Sync

```sh
podman exec -it muninn-sync muninn sync setup
```

Answer the questions as described in
[Set up Obsidian Sync](../how-to/set-up-obsidian-sync.md#log-in-and-choose-the-vault) and pick
`muninn-test`. There is nothing to start afterwards: `muninn sync run` is what the container runs
already, and it goes on by itself. About a minute later the `sync` reason is gone from the status, and

```sh
podman exec muninn-sync ls /vault
```

lists `Welcome.md`.

## 6. Connect the repository

```sh
podman exec muninn-git muninn git adopt --dry-run
```

prints a line `commit: added …` for each file of the vault, `Welcome.md` among them, and changes
nothing. Then:

```sh
podman exec muninn-git muninn git adopt
podman exec muninn-git muninn status
```

The status is now `"ok": true` with no reasons.

## 7. Push an edit both ways

On your computer:

```sh
git clone git@git.example.com:someone/muninn-test.git
cd muninn-test
```

The clone contains `Welcome.md`.

1. In Obsidian, add a line to `Welcome.md`. Wait two minutes, then `git pull`: the line is in the
   clone, in a commit by `muninn`.
2. In the clone, add another line, commit and `git push`. Within two minutes the line appears in
   Obsidian.

Why it takes a moment: muninn looks every `interval` seconds and waits for the vault to be quiet (see
[`[git]`](../reference/configuration.md#git)).

## 8. Import a paper

In Zotero, add an item with a citation key and a PDF, highlight a sentence, and give the item the tag
`to-obsidian`. Let Zotero sync. After a few minutes the tag is gone and a note with your highlight is
in `Literature Notes`, in Obsidian and in the clone. If the tag stays, the status names the reason.

## 9. Switch to the real vault and repository

!!! warning "Back up first"

    Before muninn touches anything real, keep a copy of both sides that nothing syncs to: copy the
    vault folder from a device that is fully synced, and clone the repository with
    `git clone --mirror`.

    Then [stop every other tool that commits from the same vault](../how-to/connect-existing-repository.md#stop-other-tools-first),
    on all devices.

1. Stop muninn and remove all test data, including the login:

    ```sh
    systemctl --user stop muninn-pod 'muninn-*-volume.service'
    podman volume rm muninn-vault muninn-status muninn-sync-state muninn-import-state muninn-git-state
    ```

2. Set `remote` (and `branch`) in `config.toml` to the real repository.
3. Replace the deploy key: make a new one for the real repository as in step 3, run
   `podman secret rm muninn-git-ssh-key` and create the secret again. Update `known_hosts` if the Git
   host is another one.
4. Start with `systemctl --user start muninn-pod`, then run `muninn sync setup` as in step 5 and pick
   the **real** remote vault.
5. Wait until the whole vault has arrived. Follow `podman logs -f muninn-sync` until it is quiet, and
   compare the number of notes with the one on a device:

    ```sh
    podman exec muninn-sync find /vault -name '*.md' -not -path '*/.*' | wc -l
    ```

    Do not go on before they match: files that are still missing would be taken for deletions.

6. Connect the two. An empty repository is filled by `muninn git adopt`, as in step 6. For one with
   content, follow [Connect an existing repository](../how-to/connect-existing-repository.md), with
   the commands run as `podman exec muninn-git muninn git …`.
7. `podman exec muninn-git muninn status` says `"ok": true`, or lists conflicts to
   [resolve](../how-to/resolve-conflict.md).

The `git` job changes nothing until step 6. The `import` job does import tagged items at once.

## Next

- Get an alert when something needs you: uncomment `PublishPort` in
  `~/.config/containers/systemd/muninn/muninn.pod`, run `systemctl --user daemon-reload` and
  `systemctl --user restart muninn-pod`, then
  [watch `/status` with a monitor](../how-to/watch-status.md).
- [Upgrade muninn](../how-to/upgrade.md) and [back up its state](../how-to/back-up-state.md).
