# Resolve a conflict

**How-to guide** — steps for one task you already know you want to do.

`/status` reports an open conflict: a file was changed in the vault and on the Git remote in the same
place. Both versions are safe, and nothing is urgent. `Note.md` has the vault's version. Where the
remote's version is depends on [`conflict_mode`](../reference/configuration.md#git):

| Reason | Go to |
|---|---|
| `open conflict: Note (conflict 2026-01-31T12-00-00).md` | [Conflict copy](#conflict-copy) |
| `open conflict in the branch muninn/conflict/2026-01-31T12-00-00: Note.md` | [Conflict branch](#conflict-branch) |

## Conflict copy

1. Open both notes, on any device. `Note.md` has the vault's version, the conflict copy the one from
   the remote.
2. Bring everything you want to keep into `Note.md`.
3. Delete the conflict copy, on either side. After the next round the alert is gone.

To compare the versions with Git, in a clone:

```sh
git pull
git diff --no-index "Note.md" "Note (conflict 2026-01-31T12-00-00).md"
```

To keep both notes for good, rename the copy so that it no longer looks like a conflict copy.

If the copy is of a new file whose name differs from another one only in upper and lower case, or of
a file with the name of a folder, there may be nothing to merge: give the copy a name of its own.

A conflict in a settings file makes no copy and no alert, since the vault's version wins. The other
version is in the Git history: `git log --all -p -- .obsidian/app.json`.

## Conflict branch

Merge the branch into the synced branch. Git marks the lines in conflict, and you choose. As soon as the
synced branch contains the conflict branch, or the conflict branch is deleted, the alert is gone.

To keep the vault's version as it is, only delete the branch:

```sh
git push origin --delete muninn/conflict/2026-01-31T12-00-00
```

The remote's version stays in the history of the synced branch either way.

!!! warning

    Do not merge in a folder that Obsidian Sync also syncs: the conflict markers would reach all your
    devices. Use a clone of its own.

### On the command line

```sh
git pull
git merge origin/muninn/conflict/2026-01-31T12-00-00
```

Edit the files that Git names, then:

```sh
git add --all
git commit
git push
```

For a file that cannot be merged by line, such as an image, choose a side before `git add`: `--ours` is
the vault's version, `--theirs` the remote's.

```sh
git checkout --theirs "Image.png"
```

With Git LFS, such a file can turn into a text with conflict markers until you do so. Never commit it
like that.

### In Obsidian

With the Git plugin, on a desktop:

1. Run the commands `Pull` and then `Fetch`.
2. Run `Raw command` with `merge origin/muninn/conflict/2026-01-31T12-00-00`. The plugin has no merge
   command of its own.
3. Open the note and choose a version for each conflict.
4. Mark the file as resolved in the source control view, commit and push.

### In a pull request

If your host [opens one for each conflict](open-pull-requests-for-conflicts.md), resolve the conflict
there and merge.

- Closing a pull request does not delete its branch. The alert stays until you delete it.
- After a squash or rebase merge the synced branch does not contain the conflict branch, so delete that
  too.
- GitHub's web editor resolves only conflicts between lines of text. Use the command line for images.
