# Port a Zotero Integration template

**How-to guide** — steps for one task you already know you want to do.

How to turn a template of the Zotero Integration plugin for Obsidian (Nunjucks) into a muninn
template. Both look alike, but the variables differ; there is no converter.

1. Copy your template next to the config file and set `template` in
   [`[import]`](../reference/configuration.md#import) to its file name.
2. Rename the variables, using the [reference](../reference/templates.md#variables). Common ones:

    | Zotero Integration | muninn |
    |---|---|
    | `citekey` | `citekey` |
    | `title` | `title` |
    | `abstractNote` | `abstract` |
    | `DOI` | `doi` |
    | `publicationTitle` | `publication` |
    | `desktopURI` | `zotero_link` |
    | `annotation.annotatedText` | `annotation.text` |
    | `annotation.pageLabel` | `annotation.page` |
    | `annotation.desktopURI` | `annotation.link` |

3. Rewrite what is Nunjucks only: `{% persist %}` blocks have no counterpart, as muninn never
   updates a note; the `format` filter for dates becomes `now.strftime(…)`.
4. Give every property the `yaml` filter.
5. Check the result, then look at a note without writing it, with
   the key of an item instead of `ABCD1234`:

    ```sh
    muninn check-config
    muninn import once ABCD1234 --dry-run
    ```
