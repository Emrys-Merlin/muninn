# muninn

muninn looks after an Obsidian vault on a server, without a desktop app. It syncs the vault with a
Git remote in both directions, and it turns papers tagged in Zotero into literature notes.

!!! warning "Not usable yet"

    muninn has just been started. The pages under Explanation describe the design that the issues
    build towards; the reference only lists what already works.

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

    Set muninn up from scratch.

- **Do** — [How-to guides](how-to/index.md)

    Run it locally, release, write docs.

- **Look up** — [Reference](reference/index.md)

    Commands and options.

- **Understand** — [Explanation](explanation/index.md)

    How the jobs fit together, and why.

</div>
