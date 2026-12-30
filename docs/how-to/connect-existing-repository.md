# Connect an existing repository

**How-to guide** — steps for one task you already know you want to do.

Connect a vault and a repository that both already have notes. The repository keeps its history.

Access to the repository is set up as in [Sync the vault with a Git remote](sync-with-git.md), steps 2
to 6.

If the repository uses Git LFS, read [what that needs](sync-with-git.md#git-lfs).

## Stop other tools first

Stop every other tool that commits from the same vault: the Obsidian Git plugin on a device that also
uses Obsidian Sync, or a script on a computer with such a vault. Disable it on all devices.

Two bridges between the same two sides echo each other's changes. An edit reaches the repository
twice, once through each bridge and at different times. Each bridge then sees the other's copy as a
new change, and an older version can arrive after a newer one and look like an edit. That
makes needless conflicts and can bring back text you deleted.

That the Git plugin is off reaches the repository too, through the list of active plugins. If a device
that has only Git still needs it, exempt it, so that each side keeps its own state:

```toml
[git]
exempt_plugins = ["obsidian-git"]
```

Let that tool push its last commit before you stop it, and note the commit.

## Machines that keep using Git

A machine that edits the repository through Git and does **not** use Obsidian Sync for that folder can
go on as before. muninn treats its commits as the remote's side. On such a machine:

- Commit, pull and push as usual. muninn never rewrites history, so a pull never needs force.
- Do not force-push the branch.
- Expect conflict copies as normal files; [resolve them](resolve-conflict.md) on either side.

A folder that is both a Git clone in use and synced by Obsidian Sync is a second bridge. Choose one of
the two for it.

## Connect

1. Wait until Obsidian Sync has brought the vault up to date on the server.
2. Compare the two sides. This changes nothing:

    ```sh
    muninn git adopt
    ```

3. If you know a commit that the vault contained completely, such as the last one of the tool you
   stopped, use it. Only changes since then are merged, and deletions are understood as such:

    ```sh
    muninn git adopt --base 1a2b3c4 --dry-run
    muninn git adopt --base 1a2b3c4
    ```

    With a wrong commit, files that the vault never had look deleted. Check the lines
    `commit: deleted …` of the dry run.

4. If you do not know such a commit, keep everything:

    ```sh
    muninn git adopt --keep-all --dry-run
    muninn git adopt --keep-all
    ```

    Files that you had deleted on one side come back, and every file that differs gets a conflict
    copy. An empty vault is simply filled from the repository.

5. [Resolve the conflicts](resolve-conflict.md), if there are any.

If a command stops because of too many deletions and they are right, repeat it with
`--allow-deletions N`.
