# Import papers from Zotero

**How-to guide** — steps for one task you already know you want to do.

How to get a literature note by tagging a paper. It needs PDFs in Zotero storage for figures and
handwriting; text annotations work without.

## Create the API key

1. Sign in on zotero.org and open
   [Settings, API keys](https://www.zotero.org/settings/keys/new).
2. Give the key a name.
3. Under *Personal Library*, tick **Allow library access** and **Allow write access**. Leave
   everything else off. Write access is needed to remove the tag.
4. For group libraries, give the key read and write access to each group (or set that as the
   default group permission).
5. Save and copy the key. It is shown once.

Give it to the `import` job as `MUNINN_ZOTERO_API_KEY`, or better as a file named by
`MUNINN_ZOTERO_API_KEY_FILE` ([environment variables](../reference/configuration.md#environment-variables)).

## Start the job

Try one paper first. Its key is the last part of its address in the web library (`…/items/ABCD1234`):

```sh
muninn check-config
muninn import once ABCD1234 --dry-run
```

Then run [`muninn import run`](../reference/cli.md#import-run), with the vault mounted at
`vault.path` and the state folder kept between restarts.

## Watch group libraries

A group's id is the number in its address, `zotero.org/groups/<id>/…`. List the libraries in
`[import]`:

```toml
libraries = ["user", "group:1234567"]
```

Leave out `"user"` to watch groups only. Removing the tag after an import removes it for every member
of the group.

## Daily use

1. Read and annotate the paper in any Zotero app.
2. Give the item (or its PDF) the tag `to-obsidian`, or the one set in `import.tag`.
3. Let the app sync. The note appears in `Literature Notes` after one or two intervals, and the tag
   disappears.

To import a paper again, tag it again. You get a second note; the first one stays as it is.

If the tag stays, look at [`/status`](../reference/monitoring.md#status): it names the paper and the
reason, for instance a missing citation key. Fix it in Zotero and wait; there is nothing to restart.
