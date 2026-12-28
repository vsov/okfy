"""Every verb that commits waits its turn, and no owner decision commits a damaged ledger row."""
import json
import subprocess
import sys
import time

import pytest

from okfy import frontmatter, proposals
from okfy.bundle import Bundle
from okfy.init import init_bundle

NOTE = "---\ntype: note\ntitle: {0}\ndescription: About {0}.\n---\n\n{0} text.\n"
LEDGER = "meta/memory.jsonl"
CLI = [sys.executable, "-c", "import sys; from okfy.cli import main; sys.exit(main(sys.argv[1:]))"]


@pytest.fixture
def root(tmp_path, monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Fixture")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "fixture@example.invalid")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("# A\n")
    root = init_bundle(tmp_path / "b", corpus)
    (root / "notes").mkdir()
    for name in "ab":
        (root / f"notes/{name}.md").write_text(NOTE.format(name))
    purpose = root / "meta/purpose.md"
    meta, body = frontmatter.parse(purpose.read_text())
    purpose.write_text(frontmatter.serialize({**meta, "test_queries": ["text"]}, body))
    proposals.refine(Bundle(root), "notes/a", NOTE.format("a").replace("text", "first text"))     # a ledger to damage
    git(root, "add", "-A")
    git(root, "commit", "-qm", "fixture", "--no-verify")
    return root


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def propose(root):
    path = proposals.propose(Bundle(root), {"type": "note", "title": "B", "description": "About b."}, "New b.",
                             "notes/b", "update", "n", actor="claude-code/1.0")
    return Bundle(root).concept_id(path)


VERBS = {
    "stale": lambda root: ["stale", root, "notes/a", "--reason", "old"],
    "refine": lambda root: ["refine", root, "notes/a", "--from", root.parent / "new.md"],
    "migrate ids": lambda root: ["migrate", "ids", root],
    "eval run": lambda root: ["eval", "run", root],
}


@pytest.mark.parametrize("verb", VERBS)
def test_a_verb_waits_for_the_writer_before_it(root, verb):
    (root.parent / "new.md").write_text(NOTE.format("a").replace("text", "refined text"))
    before = git(root, "rev-parse", "HEAD")
    with proposals.review_lock(Bundle(root)):
        ran = subprocess.Popen([*CLI, *map(str, VERBS[verb](root))], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        time.sleep(1.5)
        assert ran.poll() is None and git(root, "status", "--porcelain") == ""
        assert git(root, "rev-parse", "HEAD") == before
    out, _ = ran.communicate(timeout=30)
    assert ran.returncode == 0, out.decode()
    assert git(root, "rev-parse", "HEAD~1") == before


def test_a_verb_refuses_a_rewritten_ledger_before_it_writes(root):
    committed = (root / LEDGER).read_bytes()
    (root / LEDGER).write_bytes(b"")
    for run in (lambda: proposals.set_stale(Bundle(root), "notes/a", "old"),
                lambda: proposals.refine(Bundle(root), "notes/a", NOTE.format("a"))):
        with pytest.raises(ValueError, match="E_LEDGER_REWRITTEN"):
            run()
        assert git(root, "status", "--porcelain").split() == ["M", LEDGER]
    (root / LEDGER).write_bytes(committed)
    proposals.set_stale(Bundle(root), "notes/a", "old")
    assert git(root, "status", "--porcelain") == ""


def decisions(root):
    waiting = propose(root)
    return {
        "accept": lambda: proposals.accept(Bundle(root), waiting),
        "reject": lambda: proposals.reject(Bundle(root), waiting, "no"),
        "refine": lambda: proposals.refine(Bundle(root), "notes/a", NOTE.format("a").replace("text", "refined text")),
        "dismiss": lambda: proposals.dismiss(Bundle(root), "notes/a", "settled"),
    }


@pytest.mark.parametrize("tail", [b'{"event": "propo', b'{"event": "propose"}\n', b"\x00\x00", b"  ", b"\xff\n"])
@pytest.mark.parametrize("name", ["accept", "reject", "refine", "dismiss"])
def test_a_decision_refuses_a_damaged_uncommitted_row(root, name, tail):
    decide = decisions(root)[name]
    with (root / LEDGER).open("ab") as fh:
        fh.write(tail)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts
              and ".okfy-cache" not in p.parts}
    head = git(root, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="E_MEMORY_LINE"):
        decide()
    assert git(root, "rev-parse", "HEAD") == head
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts
                      and ".okfy-cache" not in p.parts}


def test_a_whole_last_row_without_its_line_end_is_kept(root):
    accept = decisions(root)["accept"]
    (root / LEDGER).write_bytes((root / LEDGER).read_bytes().rstrip(b"\n"))
    accept()
    rows = [json.loads(line) for line in (root / LEDGER).read_text().splitlines()]
    assert [r["event"] for r in rows[-2:]] == ["propose", "accept"]


def test_a_bad_row_that_is_already_committed_blocks_nothing_new(root):
    with (root / LEDGER).open("ab") as fh:
        fh.write(b"not json\n")
    git(root, "commit", "-qam", "somebody's row", "--no-verify")
    proposals.refine(Bundle(root), "notes/a", NOTE.format("a").replace("text", "refined text"))
    assert "refined text" in frontmatter.parse((root / "notes/a.md").read_text())[1]
    assert git(root, "status", "--porcelain") == ""
