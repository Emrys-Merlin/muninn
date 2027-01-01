# Two-way Git sync

**Explanation** — background and reasons, not steps.

This page describes the design. The parts are built one issue at a time.

Some devices can reach the vault only through Git, others only through Obsidian Sync. `muninn git`
connects the two. The hard part is not to lose a change when both sides move at once.

## One round

muninn remembers the **base**: the last commit the vault folder is known to contain. Each round:

1. **Wait for quiet.** If a file changed in the last moments, someone is typing or a sync is running.
2. **Snapshot.** Commit the vault's current files on top of the base.
3. **Fetch and merge** the remote branch with that snapshot. Git merges in its own data; the vault is
   not touched.
4. **Push** the result. If someone else pushed in between, start over from the fetch.
5. **Apply** to the vault only the files the merge changed, and only where the file still is what
   was in the snapshot.
6. **Move the base** to the merged commit, if every file was applied. Otherwise the base becomes the
   snapshot.

Step 6 is what makes it safe. If a note is edited between snapshot and apply, muninn leaves it alone,
and the next round merges that edit against the snapshot it was based on. The same holds after a
crash at any point: an older base only means that Git sees some changes on both sides, and equal
changes merge cleanly. A base that is too new would instead look as if the vault had undone the
remote's changes.

The same happens when a file cannot be written, for instance because the disk is full. `/status` then
names it, and every round tries again.

muninn never force-pushes and never rewrites history.

## Conflicts

Edits to different parts of a note merge by themselves. When they overlap:

- The vault's version keeps the name. The remote's version is saved next to it as a **conflict copy**.
  Both reach all devices, and [`/status`](architecture.md#monitoring) reports it until the copy is gone.
- If one side changed a file and the other deleted it, the changed file stays.
- If one side renamed a file and the other edited it, the edit ends up in the renamed file. When both
  sides renamed it, both new files stay.
- A new file from the remote whose name differs from an existing one only in case or Unicode encoding
  becomes a conflict copy too, because many devices take the two names for the same file. The same
  goes for a file on one side with the name of a folder on the other.
- With `conflict_mode = "branch"`, the remote's version goes to a [branch](#conflict-branches) instead
  of a copy.
- **Settings files are not merged line by line**, because half of one JSON file and half of another is
  a broken file. The vault's version wins; the other one remains in the Git history.
- **A plugin is taken from one side as a whole**, as its files only work together. If both sides changed
  it, the vault's version wins, and the log names the plugin.

### Conflict branches

A copy works for everybody, also for those who only use Obsidian, so it is the default. Who works with
Git anyway can have a branch instead: no second file on every device, and a normal merge to settle it.

The merge in a round is the same. The vault's version stays, and all other changes go through. The
remote's version of the files in conflict becomes one commit on a new branch, pushed together with the
merge: either both arrive or none.

**The branch starts at the common ancestor**, the commit on which both sides last agreed. So merging it
brings up the same conflict, for a person to decide. A branch that starts at the merge would replace the
vault's version without a question, and the remote's own commit is already part of the merge, so there
would be nothing left to merge. Before the push muninn tries the merge. A file about which Git would not
ask gets a copy.

The conflict is open until the synced branch contains the conflict branch, or the branch is gone. muninn
sees that in the list of branches that it gets from the remote in every round. It never changes or
deletes a conflict branch.

Names that clash, and a first sync that keeps all files of both sides, always make copies: there is no
common ancestor to start from, or nothing to merge.

## What is in scope

Notes, attachments and a chosen set of Obsidian settings: options, appearance, hotkeys, and the lists
of active plugins. Window layouts, which differ per device, and all other hidden files are left out.
[Plugins themselves](#community-plugins) are left out unless the operator asks for them.

What Git cannot or should not store is left out and reported in `/status`: files above a size limit,
as Git hosts refuse them, and symbolic links, which could lead out of the vault. An ignore pattern in
the config settles such a report. A version that the repository already has stays there. Links that
come from the remote stay in the repository and are never written to the vault.

A file is committed byte for byte. `.gitattributes` and the user's Git settings have no effect, so
there is no line ending conversion. The one exception is Git LFS.

muninn writes temporary files next to the final ones, with names that start with `.muninn-tmp-`.
Neither side picks them up: hidden files are out of scope here, and Obsidian Sync skips hidden files
other than the settings folder. After a crash the next rounds remove them.

A path out of scope is not the same as a deleted file. If the repository already tracks such paths,
muninn carries them along unchanged in every commit.

## Community plugins

The files of plugins can be [brought into scope](../reference/configuration.md#community-plugins). That is
off by default: a plugin is a program, so whoever can push to the repository could then run code on every
device that syncs the vault.

Only the files that a plugin is installed with are synced. A plugin can write anything else into its
folder: `data.json` often contains API keys, and there may be programs for one kind of device. A list
of known files cannot miss any of that. If a plugin is removed on one side, such other files stay on the
other side, where Obsidian no longer sees a plugin.

**When this is turned on** for a vault that is connected already, the repository may have had plugins for
a long time that nobody compared with the vault. So a plugin that only one side has goes to the other
side, and where the two differ, the vault's version wins. The log names each plugin that differs. Only
after that does a missing plugin count as removed. The same goes for a plugin that is no longer exempt.

**An exempt plugin** is one that the two sides do not both need. The typical one is the Obsidian Git
plugin, which must be off on devices with Obsidian Sync and on where there is only Git. Its folder is out
of scope. In the list of active plugins, which is one file for all, muninn changes the other entries and
leaves the exempt ones as each side has them. If a list cannot be read, muninn leaves it alone and
`/status` names it.

## Git LFS

With Git LFS, Git has only a small pointer to a large file, and the content is on a server of its own.
The vault always has the content, because no other device could do anything with a pointer. muninn
translates where the two meet: on the way into Git a file becomes its pointer, on the way into the
vault a pointer becomes its file. The merge in between sees pointers only, which differ exactly when
the files do.

- The `.gitattributes` files of the repository decide which files belong to LFS. muninn never changes
  them.
- A file keeps the form it has in the repository until its content changes. So turning LFS on or off
  does not make muninn convert the whole vault.
- **The content is uploaded before the pointer is pushed.** Until then it waits in the state folder,
  also after a crash. Otherwise others would get a pointer to nothing.
- **A pointer is never written to the vault.** If the content cannot be fetched, the vault keeps what
  it has, `/status` names the file, and every round tries again.
- A file that was only moved is not downloaded again.

## Guards

A sync tool's worst failure is spreading an accident. A round stops, changes nothing and reports itself
in `/status` when:

- the vault is missing or empty, for instance because a volume is not mounted,
- the remote deleted every file, or
- one side deleted more files than a configured limit. Files that only moved do not count. For a
  large clean-up on purpose the operator lifts the limit for a single round. A removed plugin counts
  as one file.

A file or folder that cannot be read fails the round. It never counts as deleted.

On the first run there is no base, and nothing tells a file missing on one side from one deleted
there. So muninn does not guess: it lists the differences and waits for the operator to choose:
either a commit that the vault is known to have contained, which becomes the base, or to keep all files
of both sides. See [Connect an existing repository](../how-to/connect-existing-repository.md).
