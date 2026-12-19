"""Retrieval over the project's help text: the right section must come back for the questions users actually ask."""

from pathlib import Path

import pytest

from yoraito_recon import knowledge

# question -> a word that must appear in the title of one of the top-3 sections
GOLDEN = [
    ("what does date too far apart mean", "Exceptions"),
    ("what is an amount mismatch", "Exceptions"),
    ("what is a partial match", "Match types"),
    ("difference between exact and fuzzy matching", "Match types"),
    ("what are the strict normal loose presets", "tolerances"),
    ("how far can dates be apart to match", "tolerances"),
    ("how do I approve a reconciliation", "Sign-off"),
    ("why is sign-off blocked", "Reliability"),
    ("can the same person prepare and approve", "Sign-off"),
    ("what is the reconciled rate", "Reconciled rate"),
    ("what does the dashboard trend dot mean", "Dashboard"),
    ("where is my data stored", "Data, privacy"),
    ("does my data get uploaded anywhere", "Data, privacy"),
    ("how do I set the api key", "Setting up the AI"),
    ("can the AI change my matches", "AI in this app"),
    ("how do I download the excel sheet", "Excel export"),
    ("what is in the evidence pack", "Excel export"),
    ("how do I start a new reconciliation", "How to run"),
    ("what file types can I upload", "Source types"),
    ("how are batches and instalments reconciled", "Totals"),
    ("what is the clarification query", "Queries"),
    ("how do I delete saved runs", "History"),
    ("what does the mcp server do", "CLI and MCP"),
    ("what is materiality", "Dashboard"),
]


def test_help_file_is_loaded_and_well_formed():
    secs = knowledge.sections()
    assert len(secs) >= 15
    for s in secs:
        assert 80 <= len(s.text) <= 1800, (s.title, len(s.text))          # short, self-contained sections retrieve best
    assert len({s.title for s in secs}) == len(secs)


@pytest.mark.parametrize("question,expected", GOLDEN)
def test_golden_questions_find_their_section(question, expected):
    titles = [s.title for s, _ in knowledge.search(question, k=3)]
    assert any(expected.lower() in t.lower() for t in titles), (question, titles)


@pytest.mark.parametrize("question", ["what is the capital of France", "what is accrual accounting", "how are bonds priced", "", "the a of"])
def test_unrelated_questions_return_nothing(question):
    assert knowledge.search(question) == []


def test_weak_hits_are_not_padded_in():
    results = knowledge.search("what is the reconciled rate")
    assert results and results[0][0].title.startswith("Reconciled rate")
    assert all(score >= results[0][1] / 3 for _, score in results)


# -- the help must not drift from the app it describes ------------------------------------------------------------------

def _js() -> str:
    return (Path(knowledge.__file__).parent / "web" / "static" / "app.js").read_text(encoding="utf-8")


def test_help_names_the_same_exception_kinds_as_the_app():
    js, text = _js(), "\n".join(s.text for s in knowledge.sections())
    for label in ("No counterpart", "Amount differs", "Date too far apart", "Name differs"):
        assert label in js and label in text, label


def test_help_presets_match_the_app():
    js, text = _js(), "\n".join(s.text for s in knowledge.sections())
    assert "strict: [0, 0, 0.9], normal: [0.01, 3, 0.8], loose: [1, 7, 0.7]" in js
    assert "Strict (amount 0, date 0 days, similarity 0.9)" in text and "Normal (0.01, 3 days, 0.8)" in text
    assert "Loose (1.00, 7 days, 0.7)" in text


def test_help_defaults_match_the_engine_defaults():
    import inspect
    from yoraito_recon import workflow
    p = inspect.signature(workflow.run_reconciliation).parameters
    text = "\n".join(s.text for s in knowledge.sections())
    assert p["amount_tolerance"].default == 0.01 and "(default 0.01)" in text
    assert p["date_tolerance_days"].default == 3 and "dates may be (default 3)" in text
    assert p["vendor_threshold"].default == 0.8 and "(0 to 1, default 0.8)" in text
