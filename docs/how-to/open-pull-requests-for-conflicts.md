# Open pull requests for conflicts

**How-to guide** — steps for one task you already know you want to do.

With `conflict_mode = "branch"` in [`[git]`](../reference/configuration.md#git), muninn pushes a branch
for each conflict. It knows no Git host, so it opens no pull request. Let the host do that.

## GitHub

1. In the repository of the **vault**, open *Settings → Actions → General* and turn on *Allow GitHub
   Actions to create and approve pull requests*.
2. Commit this file to the synced branch as `.github/workflows/conflicts.yml`:

    ```yaml
    name: Conflicts

    on:
      push:
        branches: ["muninn/conflict/**"]

    permissions:
      pull-requests: write

    jobs:
      open:
        if: github.event.created
        runs-on: ubuntu-latest
        steps:
          - name: Open a pull request
            env:
              GH_TOKEN: ${{ github.token }}
              MESSAGE: ${{ github.event.head_commit.message }}
              BASE: main
            run: |
              gh api "repos/$GITHUB_REPOSITORY/pulls" \
                -f title="${MESSAGE%%$'\n'*}" \
                -f body="${MESSAGE#*$'\n'}" \
                -f head="$GITHUB_REF_NAME" \
                -f base="$BASE"
    ```

    Change `main` and `muninn/conflict/` if your config has other values.

3. In *Settings → General*, turn on *Automatically delete head branches*. Then the alert also goes out
   after a squash or rebase merge.

Each pull request is called `Conflict: Note.md`. GitHub runs the workflow file of the pushed branch, and
a conflict branch starts where the two sides last agreed. So the first conflict after you add the file
may still come without a pull request.

Go on with [Resolve a conflict](resolve-conflict.md#in-a-pull-request).

## Other hosts

Use what your host offers to react to a pushed branch. The commit message of the branch has the title
and the list of files. Without any of that, `/status` still names the branch.
