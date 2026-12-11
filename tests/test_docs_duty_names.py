"""A duty named in the reader book must exist in duties.json."""
import importlib.util
import json
from pathlib import Path

import pytest

_CHECKOUT = Path(__file__).resolve().parents[1]
_TOOL = _CHECKOUT / "tools" / "check_docs_duty_names.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("docs_duty_names", _TOOL)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_only_the_explicit_duty_shapes_are_checked_and_templates_are_skipped() -> None:
    tool = _load_tool()
    corpus = {
        "docs/a.md": (
            "```\n"
            "duty `real-duty` runs\n"
            "the `gone-duty` duty was renamed\n"
            "```\n"
            "Near duties.json, `some-file` and `mishe-producer-x` are not duties.\n"
            "Per-owner `initiatives-ROLE` and `egress-<client>` are templates.\n"
        )
    }
    assert tool.stale_names(corpus, {"real-duty"}) == [
        {"path": "docs/a.md", "line": 3, "name": "gone-duty"},
    ]


def test_retired_duty_is_registered_so_the_book_can_explain_its_replacement(
        tmp_path: Path) -> None:
    tool = _load_tool()
    duties = tmp_path / "duties.json"
    duties.write_text(json.dumps({
        "duties": [{"name": "new-duty"}],
        "retired": [{"name": "old-duty"}],
    }), encoding="utf-8")
    assert tool.registered(duties) == {"new-duty", "old-duty"}


def test_the_committed_reader_book_names_only_registered_duties() -> None:
    tool = _load_tool()
    corpus = tool.reader_corpus(tool.ROOT)
    assert "README.md" in corpus and any(page.startswith("docs/") for page in corpus)
    assert tool.stale_names(corpus, tool.registered(tool.DUTIES)) == []


@pytest.mark.parametrize("page", ["docs/publication-checks.md"])
def test_an_old_duty_name_in_the_corpus_is_reported(page: str) -> None:
    """The 2026-12-10 passage named `pub-article-duplication`; the duty is `devto-...`."""
    tool = _load_tool()
    corpus = tool.reader_corpus(tool.ROOT)
    corpus[page] = corpus[page].replace("devto-article-duplication", "pub-article-duplication", 1)
    # Derived from the edited text, not pinned: the passage moves whenever a
    # section above it grows, and a hardcoded line number then fails for a
    # reason that has nothing to do with the checker.
    line = next(
        number for number, text in enumerate(corpus[page].splitlines(), 1)
        if "pub-article-duplication" in text
    )
    assert tool.stale_names(corpus, tool.registered(tool.DUTIES)) == [
        {"path": page, "line": line, "name": "pub-article-duplication"},
    ]
