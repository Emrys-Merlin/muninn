"""`muninn import`: literature notes from a Zotero library."""


class CannotImport(Exception):
    """This one item cannot become a note. The message says why."""


class PathTaken(CannotImport):
    """There is already a file where the note would go."""

    def __init__(self, path: str) -> None:
        super().__init__(f"{path} already exists; muninn never replaces a note")
        self.path = path
