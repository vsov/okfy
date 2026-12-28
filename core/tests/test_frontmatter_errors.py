"""Frontmatter that YAML cannot construct is a FrontmatterError of its page, not an exception of the run."""
import datetime

import pytest

from okfy import frontmatter


@pytest.mark.parametrize("scalar", ["2026-99-99", "2026-02-30", "!!float nonsense", "!!int x"])
def test_a_scalar_yaml_cannot_construct(scalar):
    with pytest.raises(frontmatter.FrontmatterError, match="invalid YAML") as caught:
        frontmatter.parse(f"---\ntitle: {scalar}\n---\nBody.\n")
    assert type(caught.value.__cause__) is ValueError


@pytest.mark.parametrize("yaml", ["? [a]\n: 1", "? {a: b}\n: 1", "x:\n  ? [a]\n  : 1"])
def test_an_unhashable_mapping_key(yaml):
    with pytest.raises(frontmatter.FrontmatterError, match="unhashable mapping key"):
        frontmatter.parse(f"---\n{yaml}\n---\nBody.\n")


def test_a_duplicate_key_keeps_its_own_message():
    with pytest.raises(frontmatter.FrontmatterError, match="^duplicate frontmatter key 'a'"):
        frontmatter.parse("---\na: 1\na: 2\n---\nBody.\n")


def test_other_exceptions_are_not_swallowed(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("bug")
    monkeypatch.setattr(frontmatter.yaml, "load", fail)
    with pytest.raises(RuntimeError, match="bug"):
        frontmatter.parse("---\ntitle: Good\n---\nBody.\n")


def test_valid_scalars_are_unchanged():
    meta, body = frontmatter.parse(
        "---\ndate: 2026-11-18\nfloat: !!float 1.25\nint: 42\nnullable: null\nextra: {a: [1, 2]}\n---\nBody.\n")
    assert meta == {"date": datetime.date(2026, 11, 18), "float": 1.25, "int": 42, "nullable": None,
                    "extra": {"a": [1, 2]}}
    assert body == "Body.\n"
