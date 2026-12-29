# Note templates

**Reference** — facts to look up, not steps.

The note of an item is a [Jinja](https://jinja.palletsprojects.com/templates/) template. The
built-in one is used unless `import.template` ([configuration](configuration.md#import)) names a
file next to the config. `import.name`, the file name of the note, is a template with the same
variables.

Templates run in Jinja's sandbox. Using a variable or attribute that does not exist is an error.
[`muninn check-config`](cli.md#check-config) compiles them and renders them for two made-up items,
one with every field and one with next to none, so `{{ authors[0] }}` without a guard is rejected.
`trim_blocks` and `lstrip_blocks` are on: a line holding only a `{% … %}` tag leaves no trace.

## Variables

Missing values are empty strings or empty lists.

| Variable | Content |
|---|---|
| `zotero_key` | Key of the item in Zotero |
| `citekey` | Its citation key: the Citation Key field, else a `Citation Key:` line in *Extra* |
| `item_type` | Zotero's item type, e.g. `journalArticle` |
| `title` | Title |
| `authors` | List of names; all creators if the item has no author |
| `year`, `date` | Year of publication, and the date as entered |
| `doi`, `url`, `publication`, `abstract` | DOI, URL, journal or other publication title, abstract |
| `tags` | List of the item's tags as written in Zotero |
| `collections` | Names of the collections the item is in |
| `zotero_link` | `zotero://` link that selects the item |
| `library` | `user` for your own library, `group:<id>` for a group |
| `library_name` | Name of the group, empty for your own library |
| `attachments` | The PDFs of the item, oldest first |
| `annotations` | The annotations of all PDFs, in the same order |
| `now` | Time of the import (a `datetime` in the container's time zone, `TZ`; UTC by default) |
| `imported` | The same as text, `2026-01-31T12:00:00` |

Each entry of `attachments`:

| Attribute | Content |
|---|---|
| `key`, `title`, `filename` | Key, title and file name of the attachment |
| `link` | `zotero://` link that opens the PDF |
| `annotations` | Its annotations in reading order |

Each annotation:

| Attribute | Content |
|---|---|
| `type` | `highlight`, `underline`, `note`, `image`, `ink` or `text` |
| `kind` | The type as a word: `Highlight`, …, `Handwriting` for `ink` |
| `text` | The marked text; empty for all but highlights and underlines |
| `comment` | The comment; all there is for a `note` |
| `color`, `color_name` | `#ffd400`, and `yellow` for Zotero's own colours (else the value of `color`) |
| `page` | Page number as printed |
| `link` | `zotero://` link that opens this annotation |
| `tags` | List of its tags |
| `attachment_key` | Key of the PDF it is in |
| `image` | Path in the vault of the [image](#images) of an `image` or `ink` annotation, else empty |
| `missing_image` | Why there is no image although there should be one, else empty |
| `grouped` | True for handwriting that is in the image of an earlier annotation |

Zotero's separate child notes are not imported.

## Filters

Besides Jinja's own:

| Filter | Result |
|---|---|
| `yaml` | A string or list as a YAML value. Use it for every property: titles hold `:` and quotes |
| `quote` | Every line of a text prefixed with `> ` |
| `obsidian_tag` | A tag with only the characters Obsidian allows; empty if nothing is left |

## Images

`image` annotations (selected areas) and `ink` annotations (handwriting) are cut out of the PDF,
which is downloaded once per import (from Zotero storage, or for your own library from the
`import.webdav_url` server), at 200 dpi (less for very large pages).
Handwriting is drawn onto the page in its colour and width, with 12 points around it; strokes of a
page whose surroundings touch become one image. The file is
`<import.image_folder>/<note name>/<annotation key>.png`, named after the first annotation in it.

There is no image, and `missing_image` says why, if the PDF is a linked file, is not where it is
looked for, is in a damaged archive, is larger than `import.max_pdf_size_mib` or cannot be rendered.
The note is written all the same.

## File name and path

The note is `<import.folder>/<import.name>.md`. In the name, control characters and
`/ \ : * ? " < > | # ^ [ ]` become `-`, leading dots are dropped and the name is cut to 200 bytes.
An existing file is never replaced: the import fails instead.

## Example

The built-in template:

```jinja
--8<-- "src/muninn/importer/default_note.md.j2"
```
