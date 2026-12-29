# Resolve a conflict

**How-to guide** — steps for one task you already know you want to do.

`/status` reports `open conflict: Note (conflict 2026-01-31T12-00-00).md`: the note was changed in the
vault and on the Git remote in the same place. Both versions are safe, and nothing is urgent.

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
