"""`okfy migrate seed-uid`: a bundle unpacked from a shared seed commit gets its own bundle_uid.

A synthetic seed (two pages, the meta pages, the memory protocol; no bundle_uid), real git, the real
command line (`okfy.cli.main`). Every refusal is checked against a full inventory of the copy: the files,
the index and the history are what they were."""
import asyncio
import hashlib
import json
import os
import stat
import subprocess
import uuid

import pytest

from okfy import ids
from okfy.bundle import Bundle
from okfy.cli import main
from okfy.gitenv import run_git
from okfy_mcp.server import build_server

PAGES = {
    "rules/00-identity.md": "---\ntype: Memory\ntitle: Identity\ndescription: Seeded identity.\n---\n# Identity\n\n- An assistant.\n",
    "rules/10-discipline.md": "---\ntype: Memory\ntitle: Discipline\ndescription: Seeded rules.\n---\n# Discipline\n\n- Read notes.\n",
}
SEED = {
    **PAGES,
    ".gitignore": ".okfy-cache/\n",
    "meta/purpose.md": "---\ntype: Purpose\ntitle: Agent memory\nlanguage: en\nwrite_policy: proposals\ndirect:\n  types: [Memory]\n---\nA fresh bundle.\n",
    "meta/corpus.md": "---\ntype: CorpusSnapshot\n---\nNo imported corpus.\n",
    "meta/extraction-plan.md": "---\ntype: ExtractionPlan\ntypes: [Memory]\n---\nThe seeded pages only.\n",
    "protocols/memory.md": "# Memory\n\n- A protocol.\n",
}
NOTE = "---\ntype: Memory\ntitle: A note\ndescription: A note.\nokf_id: 5b0c9a4e-9a43-4d0c-8a37-0d6b3a4f8f11\n---\n# A note\n\nA fact.\n"


def git(root, *args):
    return run_git(root, *args, capture_output=True, check=True).stdout.decode()


@pytest.fixture(autouse=True)
def identity(monkeypatch):
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Fixture")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "fixture@example.invalid")


def make_seed(directory, files=SEED):
    """A seed repository with one commit, as an installer's pinned seed is."""
    directory.mkdir()
    for rel, text in files.items():
        path = directory / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(directory, "init", "-q", "--initial-branch=main")
    git(directory, "add", "-A")
    git(directory, "commit", "-qm", "seed")
    return directory


@pytest.fixture
def seed(tmp_path):
    return make_seed(tmp_path / "seed")


def unpack(seed, target):
    """What an installer does: a new repository holding the seed's commit."""
    subprocess.run(["git", "clone", "-q", str(seed), str(target)], check=True, capture_output=True)
    return target


def inventory(root):
    """Every file of the copy outside .git with its bytes and mode, plus the history, the index and the status."""
    files = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        if path.is_file() and not path.is_symlink():
            files[rel] = (hashlib.sha256(path.read_bytes()).hexdigest(), stat.S_IMODE(path.lstat().st_mode))
        else:
            files[rel] = ("dir" if path.is_dir() else "other", None)
    return {"files": files, "log": git(root, "log", "--format=%H", "--all"),
            "index": git(root, "ls-files", "-s"), "status": git(root, "status", "--porcelain=v1", "--untracked-files=all")}


def run(root, capsys):
    capsys.readouterr()
    code = main(["migrate", "seed-uid", str(root)])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_two_copies_of_one_seed_get_two_uids_and_nothing_else_changes(seed, tmp_path, capsys):
    seed_commit = git(seed, "rev-parse", "HEAD").strip()
    uids = []
    for name in ("a", "b"):
        root = unpack(seed, tmp_path / name)
        code, out, err = run(root, capsys)
        assert (code, err) == (0, "")
        assert out.endswith("\n") and out.count("\n") == 1                    # one line
        result = json.loads(out)
        assert sorted(result) == ["bundle_uid", "commit"]
        assert out == json.dumps(result, separators=(",", ":")) + "\n"
        uid = result["bundle_uid"]
        assert str(uuid.UUID(uid)) == uid and uuid.UUID(uid).version == 4       # a random uuid4
        uids.append(uid)

        # One commit on top of the seed's, holding meta/purpose.md alone.
        assert git(root, "rev-parse", "HEAD").strip() == result["commit"]
        assert git(root, "rev-parse", "HEAD^").strip() == seed_commit
        assert git(root, "rev-list", "--count", "HEAD").strip() == "2"
        assert git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").split() == ["meta/purpose.md"]
        assert git(root, "status", "--porcelain=v1", "--untracked-files=all") == ""
        assert git(root, "show", "-s", "--format=%s", "HEAD").strip() == "migrate seed-uid: bundle_uid"

        # The file gained exactly one line; the owner's YAML is byte for byte as it was.
        assert (root / "meta/purpose.md").read_text() == SEED["meta/purpose.md"].replace(
            "---\n", f"---\nbundle_uid: {uid}\n", 1)
        assert Bundle(root).purpose()["bundle_uid"] == uid
        # Every other file is the seed's, byte for byte: the pages, and no okf_id anywhere, no log.md.
        for rel, text in SEED.items():
            if rel != "meta/purpose.md":
                assert (root / rel).read_bytes() == text.encode(), rel
        present = {p.relative_to(root).as_posix() for p in root.rglob("*")
                   if p.is_file() and ".git/" not in p.relative_to(root).as_posix() + "/"}
        assert present == set(SEED)
        assert all("okf_id" not in c.meta for c in Bundle(root).concepts())
    assert uids[0] != uids[1]


def test_migrate_ids_is_unchanged_and_is_why_the_command_exists(seed, tmp_path, capsys):
    """`migrate ids` derives the uid from the seed's commit: two copies get the same one. It also gives the
    seeded pages an okf_id and writes log.md. All of that is as before this command."""
    uids = []
    for name in ("a", "b"):
        root = unpack(seed, tmp_path / name)
        capsys.readouterr()
        assert main(["migrate", "ids", str(root)]) == 0
        out = json.loads(capsys.readouterr().out)
        assert sorted(out) == ["bundle_uid", "okf_id"]
        assert out["okf_id"] == ["rules/00-identity", "rules/10-discipline"]
        uids.append(out["bundle_uid"])
        assert uuid.UUID(out["bundle_uid"]).version == 5
        assert "okf_id:" in (root / "rules/00-identity.md").read_text()
        assert (root / "log.md").is_file()
        # A rerun is still a no-op, and the new command now refuses this bundle.
        assert main(["migrate", "ids", str(root)]) == 0
        assert json.loads(capsys.readouterr().out) == {"bundle_uid": None, "okf_id": []}
        before = inventory(root)
        code, out, err = run(root, capsys)
        assert (code, out) == (2, "") and err.startswith("E_SEED_UID_PRESENT: ")
        assert inventory(root) == before
    assert uids[0] == uids[1]


def test_a_second_run_is_refused_and_changes_nothing(seed, tmp_path, capsys):
    root = unpack(seed, tmp_path / "a")
    code, out, _ = run(root, capsys)
    assert code == 0
    uid = json.loads(out)["bundle_uid"]
    before = inventory(root)
    for _ in range(2):
        code, out, err = run(root, capsys)
        assert (code, out) == (2, "")
        assert err.startswith("E_SEED_UID_PRESENT: ") and err.rstrip().endswith("nothing was written")
        assert inventory(root) == before
    assert Bundle(root).purpose()["bundle_uid"] == uid


@pytest.mark.parametrize("line", [
    "bundle_uid: 7a0f4f0e-64f0-4d0e-9d1c-4a8a5a0b6c11",   # a valid one
    "bundle_uid:",                                         # empty
    "bundle_uid: 5",                                       # not a string
    "bundle_uid: [a, b]",                                  # not a scalar
    "bundle_uid: ''",                                      # an empty string
])
def test_an_existing_uid_key_is_never_replaced_valid_or_not(tmp_path, capsys, line):
    files = dict(SEED)
    files["meta/purpose.md"] = SEED["meta/purpose.md"].replace("---\n", f"---\n{line}\n", 1)
    root = unpack(make_seed(tmp_path / "seed", files), tmp_path / "a")
    before = inventory(root)
    code, out, err = run(root, capsys)
    assert (code, out) == (2, "") and err.startswith("E_SEED_UID_PRESENT: ")
    assert inventory(root) == before


def test_a_bundle_that_has_lived_is_refused(tmp_path, capsys):
    files = dict(SEED)
    files["notes/a.md"] = NOTE
    root = unpack(make_seed(tmp_path / "seed", files), tmp_path / "a")
    before = inventory(root)
    code, out, err = run(root, capsys)
    assert (code, out) == (2, "") and err.startswith("E_SEED_UID_NOT_FRESH: ")
    assert inventory(root) == before


@pytest.mark.parametrize("dirty", ["untracked", "modified", "staged", "deleted"])
def test_a_copy_that_is_not_clean_is_refused(seed, tmp_path, capsys, dirty):
    root = unpack(seed, tmp_path / "a")
    if dirty == "untracked":
        (root / "notes").mkdir()
        (root / "notes/x.md").write_text("x\n")
    elif dirty == "modified":
        (root / "rules/00-identity.md").write_text(PAGES["rules/00-identity.md"] + "- More.\n")
    elif dirty == "staged":
        (root / "protocols/memory.md").write_text("# Other\n")
        git(root, "add", "protocols/memory.md")
    else:
        (root / "meta/corpus.md").unlink()
    before = inventory(root)
    code, out, err = run(root, capsys)
    assert (code, out) == (2, "") and err.startswith("E_SEED_UID_STATE: ")
    assert "not clean" in err
    assert inventory(root) == before


def test_not_a_repository_no_commit_and_a_bundle_inside_another_repository_are_refused(seed, tmp_path, capsys):
    plain = tmp_path / "plain"
    for rel, text in SEED.items():
        (plain / rel).parent.mkdir(parents=True, exist_ok=True)
        (plain / rel).write_text(text)
    snapshot = {p: p.read_bytes() for p in plain.rglob("*") if p.is_file()}
    code, out, err = run(plain, capsys)
    assert (code, out) == (2, "") and err.startswith("E_SEED_UID_STATE: ") and "standalone git repository" in err
    assert {p: p.read_bytes() for p in plain.rglob("*") if p.is_file()} == snapshot

    git(plain, "init", "-q", "--initial-branch=main")
    code, out, err = run(plain, capsys)
    assert (code, out) == (2, "") and err.startswith("E_SEED_UID_STATE: ") and "no commit" in err
    assert not (plain / ".git/refs/heads/main").exists()

    # The bundle as a subdirectory of a larger repository: its commit would be the outer repository's.
    outer = tmp_path / "outer"
    for rel, text in SEED.items():
        (outer / "bundle" / rel).parent.mkdir(parents=True, exist_ok=True)
        (outer / "bundle" / rel).write_text(text)
    git(outer, "init", "-q", "--initial-branch=main")
    git(outer, "add", "-A")
    git(outer, "commit", "-qm", "outer")
    before = git(outer, "rev-parse", "HEAD")
    code, out, err = run(outer / "bundle", capsys)
    assert (code, out) == (2, "") and err.startswith("E_SEED_UID_STATE: ")
    assert git(outer, "rev-parse", "HEAD") == before and git(outer, "status", "--porcelain=v1") == ""
    assert (outer / "bundle/meta/purpose.md").read_text() == SEED["meta/purpose.md"]


def test_no_purpose_page_and_a_hard_linked_one_are_refused(tmp_path, capsys):
    files = {k: v for k, v in SEED.items() if k != "meta/purpose.md"}
    root = unpack(make_seed(tmp_path / "seed-1", files), tmp_path / "a")
    before = inventory(root)
    code, out, err = run(root, capsys)
    assert (code, out) == (2, "") and err.startswith("E_SEED_UID_STATE: ") and "purpose.md is missing" in err
    assert inventory(root) == before

    root = unpack(make_seed(tmp_path / "seed-2"), tmp_path / "b")
    other = tmp_path / "second-name.md"
    os.link(root / "meta/purpose.md", other)                 # a second name outside the bundle
    before = inventory(root)
    code, out, err = run(root, capsys)
    assert (code, out) == (2, "") and err.startswith("E_MIGRATE_TARGET: ")
    assert inventory(root) == before and other.read_text() == SEED["meta/purpose.md"]


def test_without_a_git_identity_the_refusal_comes_before_the_write(seed, tmp_path, capsys, monkeypatch):
    root = unpack(seed, tmp_path / "a")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.delenv(f"GIT_{role}_NAME")
        monkeypatch.delenv(f"GIT_{role}_EMAIL")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.useConfigOnly")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    before = inventory(root)
    code, out, err = run(root, capsys)
    assert (code, out) == (2, "") and err.startswith("E_SEED_UID_STATE: ") and "author and a committer" in err
    assert inventory(root) == before


def test_a_commit_that_fails_after_the_write_is_not_called_a_refusal(seed, tmp_path, capsys):
    """git refuses the commit's reference update (a hook of the repository). The line is already in the
    file: exit 3 and E_SEED_UID_UNCONFIRMED, never the words of a refusal. A second run on that copy is
    refused before any write, so nothing is done to it blindly."""
    root = unpack(seed, tmp_path / "a")
    hook = root / ".git/hooks/reference-transaction"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\n[ \"$1\" = prepared ] && exit 1\nexit 0\n")
    hook.chmod(0o755)
    head = git(root, "rev-parse", "HEAD")
    code, out, err = run(root, capsys)
    assert (code, out) == (3, "")
    assert err.startswith("E_SEED_UID_UNCONFIRMED: ") and "nothing was written" not in err
    assert "may be changed" in err and "new copy of the seed" in err
    # The effect is there: the line was written, the commit was not made.
    assert "bundle_uid" in Bundle(root).purpose()
    assert git(root, "rev-parse", "HEAD") == head
    after = inventory(root)
    code, out, err = run(root, capsys)
    assert (code, out) == (2, "") and err.split(":")[0] in ("E_SEED_UID_STATE", "E_SEED_UID_PRESENT")
    assert inventory(root) == after


def test_a_commit_that_reads_back_wrong_is_unconfirmed_too(seed, tmp_path, monkeypatch):
    """The commit succeeded as far as git said, and what is read back is not the expected commit."""
    root = unpack(seed, tmp_path / "a")
    real = ids.run_git

    def lying(repo, *args, **kw):
        result = real(repo, *args, **kw)
        if args[:1] == ("diff-tree",):
            result.stdout = "meta/purpose.md\0rules/00-identity.md\0"
        return result
    monkeypatch.setattr(ids, "run_git", lying)
    with pytest.raises(ids.SeedUidUnconfirmed) as caught:
        ids.seed_uid(Bundle(root))
    assert str(caught.value).startswith("E_SEED_UID_UNCONFIRMED: ")
    assert not isinstance(caught.value, ValueError)             # main() must not print it as a refusal (exit 2)


def test_the_mcp_server_mints_nothing_and_writes_keep_the_uid(seed, tmp_path, capsys):
    """Starting the server on a seed without a uid, and reading through it, changes nothing. After the
    command, a direct write gives its own page an okf_id and leaves the bundle's uid alone."""
    root = unpack(seed, tmp_path / "a")
    before = inventory(root)
    server = build_server(root)
    hits = json.loads(asyncio.run(server.call_tool("okfy_query", {"text": "discipline"}))[0].text)
    assert hits
    before["files"] = {k: v for k, v in before["files"].items() if not k.startswith(".okfy-cache")}
    after = inventory(root)
    after["files"] = {k: v for k, v in after["files"].items() if not k.startswith(".okfy-cache")}
    assert after == before and "bundle_uid" not in Bundle(root).purpose()

    code, out, _ = run(root, capsys)
    assert code == 0
    uid = json.loads(out)["bundle_uid"]
    wrote = json.loads(asyncio.run(build_server(root).call_tool("okfy_write", dict(
        concept_id="notes/a", expect_sha256="absent", actor="claude-code/1.0",
        content="---\ntype: Memory\ntitle: A\ndescription: A fact.\n---\n\nA fact.\n")))[0].text)
    assert wrote["channel"] == "direct", wrote
    assert Bundle(root).purpose()["bundle_uid"] == uid
    assert "okf_id" in Bundle(root).get("notes/a").meta
    for rel, text in PAGES.items():
        assert (root / rel).read_bytes() == text.encode()


def test_the_leaf_is_in_the_parser_and_the_mutation_table():
    from okfy.cli import build_parser
    from okfy.codes import CODES
    from okfy.commands.mutations import MUTATES
    assert MUTATES["migrate seed-uid"] is True and MUTATES["migrate ids"] is True
    a = build_parser().parse_args(["migrate", "seed-uid", "/x"])
    assert (a.cmd, a.mcmd, str(a.bundle)) == ("migrate", "seed-uid", "/x")
    for code in ("E_SEED_UID_STATE", "E_SEED_UID_PRESENT", "E_SEED_UID_NOT_FRESH", "E_SEED_UID_UNCONFIRMED"):
        assert CODES[code]["kind"] == "error" and CODES[code]["way_out"]
