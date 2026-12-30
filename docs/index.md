# muninn

muninn looks after an Obsidian vault on a server, without a desktop app. It syncs the vault with a
Git remote in both directions, and it turns papers tagged in Zotero into literature notes.

!!! warning "Not live yet"

    muninn has not yet been tried against real accounts and a running deployment. Start
    [with a test vault and a test repository](tutorials/first-deployment.md), and keep a backup.

```mermaid
flowchart LR
  devices([Obsidian on your devices]) <--> os[Obsidian Sync]
  os <--> sync[muninn sync]
  sync <--> vault[(vault)]
  vault <--> git[muninn git]
  git <--> remote[Git remote]
  zotero[Zotero web API] --> import[muninn import]
  import --> vault
```

## Where to start

<div class="grid cards" markdown>

- **Learn** — [Tutorials](tutorials/index.md)

    [Deploy muninn](tutorials/first-deployment.md) on a server.

- **Do** — [How-to guides](how-to/index.md)

    Run it locally, release, write docs.

- **Look up** — [Reference](reference/index.md)

    Commands and options.

- **Understand** — [Explanation](explanation/index.md)

    How the jobs fit together, and why.

</div>
