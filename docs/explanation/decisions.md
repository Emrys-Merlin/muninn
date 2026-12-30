# Decisions

**Explanation** — background and reasons, not steps.

## No desktop apps

Obsidian and Zotero can be run on a server with a virtual display, and their plugins with them. That
means maintaining two graphical apps nobody looks at, and plugins that may open a dialog nobody can
click. muninn uses Obsidian's own headless client and Zotero's web API instead.

## The Obsidian client is not in the image

Obsidian Headless is free to install from npm, but its package is marked `UNLICENSED`: it grants no
right to pass it on. So the image contains Node.js, and `muninn sync` installs a pinned version of
the client from npm on first start, into its state folder.

Every package is pinned with an integrity hash. One dependency needs a native module that npm does
not contain; muninn downloads its prebuilt archive and checks it against a hash of its own, instead
of letting the package's install script fetch it unchecked.

The sync conflict strategy defaults to keeping both versions, where the client's own default is to
merge: a merge can drop words, a copy cannot.

## A conflict branch, not a pull request

A conflict in Git can become a branch for a person to merge. muninn pushes the branch and looks whether it
is still there; it does not open or watch a pull request. That would need code for each Git host and a
token that expires, while a branch works with every remote and with the key muninn has already. Hosts
can [open the pull request themselves](../how-to/open-pull-requests-for-conflicts.md).

Conflict copies stay the default, because a person who only uses Obsidian never sees a branch.

## A Zotero tag is the trigger

Tagging works in every Zotero app, needs no open port and queues by itself while muninn is down. After
the import muninn removes the tag, which is why the API key needs write access.

Tagging again imports again. As the default note name starts with a timestamp, that makes a second
note. **muninn never overwrites a note**, so nothing written by hand is ever at risk. The Zotero item
key in the note's properties connects all notes of a paper.

## The citation key comes from Zotero

muninn uses the item's citation key field and never makes one up. An item without a key stays tagged
and shows up in `/status`, because an invented key would silently disagree with the one used elsewhere.

## Figures and handwriting are images

Zotero's web API delivers highlights and comments as text, but figures and ink only as positions. muninn
downloads the PDF, from Zotero storage or a WebDAV server, and renders those areas, handwriting included, as images. It does
not try to read the handwriting.

The renderer is pypdfium2, for its permissive license; PyMuPDF is AGPL.

## Out of scope

- Editing Zotero items, apart from removing the trigger tag
- Updating notes that already exist
- Recognising handwriting
- Running Obsidian plugins
