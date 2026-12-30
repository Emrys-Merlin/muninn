"""The shell snippets of the docs, which must work in bash, zsh and fish."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
PAGES = [ROOT / "README.md", ROOT / "CLAUDE.md", *sorted((ROOT / "docs").rglob("*.md"))]
SHELLS = {
    "bash": ["bash", "-n"],
    "zsh": ["zsh", "-n"],
    "fish": ["fish", "--no-config", "--no-execute"],
}
LANGUAGES = {"sh": ["bash", "zsh", "fish"], "bash": ["bash", "zsh"], "fish": ["fish"]}
"""The shells that a snippet is for, by the language it is marked with."""
# The end has as many backticks as the start, so a snippet inside another one is not found.
FENCE = re.compile(r"^( *)(`{3,})([^\n]*)\n(.*?)^\1\2 *$", re.MULTILINE | re.DOTALL)


def snippets() -> list[tuple[str, str, str]]:
    """Where each shell snippet is, its language and its text."""
    found = []
    for page in PAGES:
        text = page.read_text()
        for match in FENCE.finditer(text):
            _, _, language, code = match.groups()
            if language.strip() in LANGUAGES:
                line = text.count("\n", 0, match.start()) + 1
                found.append((f"{page.relative_to(ROOT)}:{line}", language.strip(), code))
    return found


def test_all_shell_snippets_are_found() -> None:
    starts = re.compile(r"^ *```(?:sh|bash|fish|shell|console|zsh)\b", re.MULTILINE)
    example = 2  # The tabs in write-docs.md.
    assert len(snippets()) == sum(len(starts.findall(p.read_text())) for p in PAGES) - example


@pytest.mark.parametrize("shell", SHELLS)
def test_syntax(shell: str, tmp_path: Path) -> None:
    if not shutil.which(shell):
        assert "REQUIRE_SHELLS" not in os.environ, f"{shell} is not installed"
        pytest.skip(f"{shell} is not installed")
    errors = []
    for place, language, code in snippets():
        if shell in LANGUAGES[language]:
            script = tmp_path / "snippet"
            script.write_text(code)
            result = subprocess.run(
                [*SHELLS[shell], str(script)], capture_output=True, text=True, check=False
            )
            if result.returncode or result.stderr:
                errors.append(f"{place}: {result.stderr}")
    assert not errors, "\n".join(errors)


def test_no_traps() -> None:
    """What the syntax check accepts, but what fails when pasted."""
    traps = {"a comment": r"(?:^|\s)#", "a placeholder": r"<[\w -]+>"}
    assert [
        f"{place}: {name}"
        for place, _, code in snippets()
        for name, pattern in traps.items()
        if re.search(pattern, code, re.MULTILINE)
    ] == []
