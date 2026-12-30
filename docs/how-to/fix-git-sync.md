# Fix the Git sync

**How-to guide** — steps for one task you already know you want to do.

Find the reason that `/status` gives for the job `git` below. Run the commands in the job's container.
While a reason is open, no note is lost: both sides keep what they have, and the sync goes on by
itself once the cause is gone.

## Needs a person

| Reason | What to do |
|---|---|
| `the vault is not connected to the repository yet` | Run [`muninn git adopt`](sync-with-git.md) |
| `the vault folder … is missing`, `the vault … is empty` | Check the volume mount. If the vault really is new, wait until Obsidian Sync has filled it |
| `the vault deleted N files` | See [Too many deletions](#too-many-deletions) |
| `the remote deleted N files` | See [Too many deletions](#too-many-deletions) |
| `the remote deleted all files` | Revert that commit on the remote. muninn never empties the vault |
| `the history of the remote branch has nothing in common …` | Check `remote` and `branch` in the config. If someone replaced the history on purpose, move the job's state folder away and [connect the two again](connect-existing-repository.md) |
| `the remote has a branch …, so Git allows none below it` | Rename that branch, or choose another `conflict_branch_prefix` |
| `… is a file in the vault, but a folder with hidden or ignored files in the repository` | Rename the file in the vault or the folder in the repository |

## Open problems

| Reason | What to do |
|---|---|
| `open conflict: …`, `open conflict in the branch …` | [Resolve the conflict](resolve-conflict.md) |
| `… is not synced: it is larger than …` | Move the file out of the vault, or add it to `ignore` in the config and restart the job |
| `… is not synced: it is a symbolic link` or `not a regular file` | Replace it by a real file, or add it to `ignore` |
| `… is not synced: its name is not valid UTF-8` | Rename the file |
| `… is not synced: another file has the same name in a different encoding` | Two files look alike but are encoded differently, as with `ü` from macOS and Linux. Merge them and delete one |
| `… is not synced: the repository has a file where the vault has a folder, or vice versa` | Rename one of the two |
| `… is not synced: it is only a pointer of Git LFS, not the file itself` | Another tool put a pointer into the vault. Replace it by the real file, or delete it |
| `… cannot be updated in the vault: no content from the Git LFS server …` | Read the message in brackets. If the content is missing on the server, push it from a clone that has it: `git lfs push --all origin` |
| `… cannot be updated in the vault: it is larger than …` | Raise `max_file_size_mib`, or add the file to `ignore` |
| `… cannot be updated in the vault: …` | Fix what the message says: free disk space, permissions of the vault folder, or a link in the path |

## Failed N times in a row

| Reason | What to do |
|---|---|
| `… Could not resolve host`, `Connection timed out`, `took longer than …` | The network or the Git host is down. muninn tries again by itself |
| `… Permission denied (publickey)` | Check that the public key is a deploy key of this repository and that the secret holds the matching private key |
| `… Host key verification failed` | The host key is missing in `known_hosts` or has changed. Compare it with the one the host publishes before you update the file |
| `git push failed: … [remote rejected] …` | The remote refuses the push, for example because the key is read-only, the branch is protected, new branches are not allowed (with `conflict_mode = "branch"`) or a file is too large |
| `git lfs failed: …` | The content of an attachment could not be uploaded, and nothing is pushed without it. Check that the host lets this key write to LFS, that the LFS storage is not used up, and that the [LFS server can be reached](sync-with-git.md#git-lfs) |
| `the remote changed 5 times during the round` | Something pushes all the time. If it is another sync tool, [stop it](connect-existing-repository.md#stop-other-tools-first) |
| `the vault keeps changing` | For an hour no moment was quiet for `quiet_time` seconds. Find what writes to the vault, or lower `quiet_time` |
| `cannot read …` | Give the job's user access to the file or folder, or add the folder to `ignore` |
| `the last round did not finish` | The container was killed in a round. If it happens again, look for a memory limit |

## Too many deletions

A round stops when one side deleted more files than `deletion_limit`.

1. Look at what is going on:

    ```sh
    muninn git once --dry-run --allow-deletions 100000
    ```

    Lines with `commit: deleted` are deletions in the vault, lines with `vault: deleted` come from the
    remote.

2. If the deletions are an accident, restore the files on the side that lost them: from Obsidian's
   version history for the vault, or with `git revert` for the remote.
3. If they are right, let them through once, with the number from the message:

    ```sh
    muninn git once --allow-deletions 35
    ```
