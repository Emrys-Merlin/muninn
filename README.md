# muninn

[![CI](https://github.com/Emrys-Merlin/muninn/actions/workflows/ci.yml/badge.svg)](https://github.com/Emrys-Merlin/muninn/actions/workflows/ci.yml)

muninn looks after an [Obsidian](https://obsidian.md) vault on a server, without a desktop app:

- **Git sync, both ways.** Changes from Obsidian Sync go to a Git remote, and changes pushed to that
  remote come back into the vault. If both sides changed the same lines, both versions are kept,
  as a copy in the vault or as a branch to merge.
- **Zotero import.** Tag a paper in Zotero, on any device, and a literature note with its
  annotations, figures and handwriting appears in the vault.

It is one container image with one command per job, so each job runs in its own container with only
the secrets it needs. Any job can be left out.

> **Status:** not live yet. All three jobs and the units to deploy them with Podman exist, but they
> have not been tried against real accounts and a running deployment. The plan is the
> [MVP milestone](https://github.com/Emrys-Merlin/muninn/milestone/1).

To install it, follow [Deploy muninn](docs/tutorials/first-deployment.md): first with a test vault
and a test repository.

## Documentation

The source is in [`docs/`](docs/index.md); preview it with `uv run --group docs zensical serve`.
Start with the [architecture](docs/explanation/architecture.md) and the
[decisions](docs/explanation/decisions.md).

## Contributing

Work is tracked in GitHub issues. Start with [`CLAUDE.md`](CLAUDE.md) (workflow, commands, design
rules).

## License

See [LICENSE](LICENSE). muninn is not affiliated with Obsidian or Zotero.
