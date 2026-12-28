"""Stable identity: one `bundle_uid` per bundle, one `okf_id` per page.

A concept id is its path, so it changes when the page moves; these do not.
Both are opaque uuid strings, minted once, persisted, and never recomputed.
A new bundle or page gets a random uuid4. A legacy one backfilled by
`okfy migrate ids` gets a uuid5 derived from provenance every clone shares,
because two clones of one bundle may each migrate offline and must not end
up as two bundles: see `_legacy_uid`.

`bundle_uid` lives in `meta/purpose.md`'s frontmatter: root `index.md` may
declare nothing but `okf_version` (OKF v0.2 §8, `E_INDEX_FRONTMATTER`), and
purpose.md is already the bundle's own metadata. `okf_id` lives in each
concept page's frontmatter, so it travels with the file through a rename.

Pages that carry no `okf_id` — the reserved `index.md` and `log.md`, the
generated root docs, and `meta/*` — are addressed as `bundle_uid` plus their
bundle-relative path; their names are fixed, so the pair is already stable."""
import os
import uuid

from okfy import frontmatter
from okfy.bundle import Bundle
from okfy.gitenv import git_marker, run_git

# The frontmatter keys only the core writes: a proposal or a refine never sets them.
IDENTITY_KEYS = ("bundle_uid", "okf_id")
_NS = uuid.uuid5(uuid.NAMESPACE_URL, "https://okfy.dev/ids")


def new_id() -> str:
    return str(uuid.uuid4())


def carries_okf_id(concept_id: str) -> bool:
    return not concept_id.startswith("meta/")


def _pinned_git(root, *args) -> str | None:
    """Run a provenance read with everything that could make two clones of
    one history print different answers pinned or cleared. Command-line `-c`
    beats every config file and the GIT_CONFIG_* env, so a key set here wins
    whatever a clone carries; `run_git` already strips every GIT_* variable
    but identity, transport, GIT_EXEC_PATH and GIT_CONFIG_*. The class, for
    `git log -1 --format=%H --name-status -- <path>` and `rev-parse --show-prefix`:

    - history rewrites: replace refs (`--no-replace-objects`), legacy
      `info/grafts` (GIT_GRAFT_FILE at a path that cannot exist). A shallow
      boundary is one too and cannot be undone here: see `_legacy_uid`.
    - which commit is picked: `log.showRoot` (root commit's adds),
      `log.follow`, `diff.renames`/`renameLimit` (`--no-renames`),
      `log.diffMerges` (`--diff-merges`); ordering keys do not matter on the
      linear `--first-parent` walk.
    - what is printed: `format.pretty` (`--format`), `core.abbrev`/
      `log.abbrevCommit` (`%H` is full), `log.showSignature` (prints into
      stdout), `color.*` (`--no-color`), `i18n.logOutputEncoding` (re-encodes
      all output; `--encoding=UTF-8`, decoded strictly), pager (`--no-pager`).
      `log.decorate`, `log.mailmap`, `log.date`, `notes.*` never reach `%H`.
    - paths: pathspec magic (`--literal-pathspecs`; GIT_*_PATHSPECS are
      stripped), `core.precomposeUnicode` (NFD/NFC on macOS, pinned on).
      `core.quotePath`, `diff.relative` and `diff.noprefix` change only the
      printed path, which is never parsed; `core.ignoreCase` is not consulted
      by tree pathspecs.
    - known and not pinned: `core.worktree` moves the work tree root, so it
      changes `--show-prefix` and with it a derived bundle_uid. It is repo
      layout, not display, and has no neutral value to pin.
    - errors: LC_ALL=C, so the two failures that mean "no history" — not a
      repository, no commits — are recognised; any other one (e.g.
      `safe.directory` refusing the repo) raises rather than read as none."""
    r = run_git(root, "--no-pager", "--no-replace-objects", "--literal-pathspecs",
                "-c", "log.showSignature=false", "-c", "log.showRoot=true",
                "-c", "log.follow=false", "-c", "core.precomposeUnicode=true",
                "-c", "i18n.logOutputEncoding=UTF-8", *args,
                env={"GIT_GRAFT_FILE": os.path.join(os.devnull, "grafts"), "LC_ALL": "C"},
                capture_output=True, encoding="utf-8")
    if r.returncode == 0:
        return r.stdout
    if "not a git repository" in r.stderr or "does not have any commits" in r.stderr:
        return None
    raise RuntimeError(f"git {args[0]} failed in {root}: {r.stderr.strip()}")


def _added_in(root, rel: str) -> str | None:
    """The commit that created the file now at `rel` (relative to `root`):
    the latest commit that added or deleted that path, if it added it. The
    latest, not the first, so a page or bundle deleted and later replaced at
    the same path is a new lineage rather than its predecessor; and None when
    the path's last event was a delete or it was never committed, because a
    file history has not recorded yet has no provenance a clone could share.
    The mainline is read with each merge diffed against its first parent, so
    a merge that brings a deleted page back counts as its add; otherwise git
    shows no diff for the merge and reports the delete."""
    out = _pinned_git(root, "log", "-1", "--first-parent", "--diff-merges=first-parent",
                      "--no-renames", "--no-color", "--encoding=UTF-8",
                      "--diff-filter=AD", "--format=%H", "--name-status", "--", rel)
    words = (out or "").split()
    return words[0] if words[1:2] == ["A"] else None


def _legacy_uid(root) -> str:
    """uuid5 over the commit that created this bundle's meta/purpose.md and
    the bundle's path inside its repo. Both are history, so every full clone
    reads the same pair and no later edit changes it; the path tells apart
    bundles embedded in one corpus by the same commit. A shallow clone that
    does not reach that commit reads a different one. With no such commit
    there is no shared provenance: a random one."""
    commit = _added_in(root, "meta/purpose.md")
    if commit is None:
        return new_id()
    prefix = _pinned_git(root, "rev-parse", "--show-prefix").removesuffix("\n")
    return str(uuid.uuid5(_NS, f"bundle_uid\0{commit}\0{prefix}"))


def _add_key(path, key: str, value: str) -> None:
    """Insert `key: value` as the first frontmatter line. A text insert rather
    than a re-serialize, so the owner's own YAML — comments, quoting, key
    order — is left byte-for-byte as it was. Where the insert does not read
    back as exactly that key added (a flow mapping `{type: Note, ...}` has no
    first line to put it before) the frontmatter is re-serialized instead."""
    text = path.read_text(encoding="utf-8")
    meta, body = frontmatter.parse(text)
    want = ({key: value, **meta}, body)
    out = f"---\n{key}: {value}\n{text[4:]}"
    try:
        same = frontmatter.parse(out) == want
    except frontmatter.FrontmatterError:
        same = False
    if not same:
        out = frontmatter.serialize(*want)
    path.write_text(out, encoding="utf-8")


def _refuse_unsafe_target(bundle: Bundle, path) -> None:
    """`E_MIGRATE_TARGET` for a page the migration would write into a file the
    bundle does not own alone. `path` is the lexical path — `bundle.get()`
    resolves links away, `bundle.concepts()` does not — because
    `read_text`/`write_text` follow links and a rewrite lands in whatever inode
    the name reaches. Refused: a symbolic link, a path that resolves outside the
    bundle, and a file with more than one hard link (`st_nlink > 1`): a second
    name for the inode may live outside the bundle, and the rewrite would change
    it too. Nothing is detached or copied; the owner decides."""
    rel = path.relative_to(bundle.root).as_posix()
    if path.is_symlink():
        raise ValueError(
            f"E_MIGRATE_TARGET: {rel} is a symbolic link — `migrate ids` writes "
            "into the file a link points at, so it never writes through one; "
            "replace the link with the real file (or remove it), then migrate "
            "again; nothing was written")
    if not path.resolve().is_relative_to(bundle.root):
        raise ValueError(
            f"E_MIGRATE_TARGET: {rel} resolves outside the bundle — `migrate ids` "
            "never writes outside it; move the real file inside, then migrate "
            "again; nothing was written")
    if os.lstat(path).st_nlink > 1:
        raise ValueError(
            f"E_MIGRATE_TARGET: {rel} has other hard links — `migrate ids` "
            "rewrites the shared file, so every other name for it (possibly "
            "outside the bundle) would change too; replace it with an "
            "independent copy, then migrate again; nothing was written")


def migrate_ids(bundle: Bundle) -> dict:
    """Backfill `bundle_uid` and every missing `okf_id`. A key already present
    is never touched — even an empty one, which `okfy validate` reports
    instead of having it silently replaced — so a rerun writes nothing.

    An `okf_id` is uuid5 over the bundle_uid, the commit that created the
    page (`_added_in`) and its path, so clones agree page by page; `#n` steps
    past one a page moved in the working tree still holds. A page with no
    such commit gets a random one.

    A page (`meta/purpose.md` included, checked by its own path, not the file a
    link leads to) that is a symlink, resolves outside the bundle, or has more
    than one hard link (`st_nlink > 1`) is refused (`E_MIGRATE_TARGET`) before
    anything is written. Nothing is detached: copy the file, then migrate."""
    out = {"bundle_uid": None, "okf_id": []}
    purpose = bundle.get("meta/purpose")
    if purpose is None:
        raise FileNotFoundError("meta/purpose.md missing — not an OKFy bundle?")
    concepts = bundle.concepts()
    # Every file this run would write is checked before the first one is: a
    # refusal halfway would leave the pages before it already migrated.
    for target in ([bundle.root / "meta" / "purpose.md"] if "bundle_uid" not in purpose.meta
                   else []) + [c.path for c in concepts
                               if carries_okf_id(c.id) and "okf_id" not in c.meta]:
        _refuse_unsafe_target(bundle, target)
    uid = purpose.meta.get("bundle_uid")
    if "bundle_uid" not in purpose.meta:
        uid = out["bundle_uid"] = _legacy_uid(bundle.root)
        _add_key(purpose.path, "bundle_uid", uid)
    taken = {str(c.meta["okf_id"]) for c in concepts if "okf_id" in c.meta}
    for c in concepts:
        if carries_okf_id(c.id) and "okf_id" not in c.meta:
            commit, n = _added_in(bundle.root, f"{c.id}.md"), 0
            oid = new_id() if commit is None else None
            while oid is None or oid in taken:
                oid = str(uuid.uuid5(_NS, f"okf_id\0{uid}\0{commit}\0{c.id}#{n}"))
                n += 1
            taken.add(oid)
            _add_key(c.path, "okf_id", oid)
            out["okf_id"].append(c.id)
    return out


class SeedUidUnconfirmed(RuntimeError):
    """`seed_uid` wrote `bundle_uid` into meta/purpose.md and could not confirm
    its commit. Not a refusal: the bundle may already be changed."""


def _seed_uid_refuse(code: str, why: str) -> ValueError:
    return ValueError(f"{code}: {why}; nothing was written")


def seed_uid(bundle: Bundle) -> dict:
    """`okfy migrate seed-uid`: give a bundle just made from a seed its own
    `bundle_uid`, a random uuid4, in one commit that holds meta/purpose.md and
    nothing else. For an installer that unpacks one pinned seed commit for
    every install: `migrate ids` derives the uid from that shared commit, so
    all those bundles would be one bundle to anything that compares them.

    Only a fresh seed is taken, and every check comes before the first write:

    - a standalone git repository at the bundle root with a commit and a clean
      work tree and index (`E_SEED_UID_STATE`);
    - meta/purpose.md present and readable, not a link, not hard-linked
      (`E_MIGRATE_TARGET`);
    - no `bundle_uid` key in it, whatever its value: an empty or invalid one is
      never replaced here (`E_SEED_UID_PRESENT`);
    - no page with an `okf_id`: a bundle that has lived is migrated by
      `migrate ids`, whose ids its clones share (`E_SEED_UID_NOT_FRESH`);
    - a git author and committer git can resolve (`E_SEED_UID_STATE`).

    Then one line is added to purpose.md's frontmatter and committed. No page
    gets an `okf_id` and log.md is not written: nothing but that one file
    changes. If the commit, or the reading back of it, fails after the line
    was written, `SeedUidUnconfirmed` says so: that copy may be changed and is
    not to be used or run again; start from a new copy of the seed."""
    root = bundle.root
    if git_marker(root) != "present":
        raise _seed_uid_refuse("E_SEED_UID_STATE", "the bundle root is not a standalone git repository")
    head = run_git(root, "rev-parse", "--verify", "-q", "HEAD^{commit}",
                   capture_output=True, encoding="utf-8")
    if head.returncode != 0 or not head.stdout.strip():
        raise _seed_uid_refuse("E_SEED_UID_STATE", "the repository has no commit")
    before = head.stdout.strip()
    status = run_git(root, "status", "--porcelain=v1", "--untracked-files=all",
                     capture_output=True, encoding="utf-8")
    if status.returncode != 0 or status.stdout.strip():
        raise _seed_uid_refuse("E_SEED_UID_STATE", "the work tree or the index is not clean")
    path = root / "meta" / "purpose.md"
    purpose = bundle.get("meta/purpose")
    if purpose is None:
        raise _seed_uid_refuse("E_SEED_UID_STATE", "meta/purpose.md is missing")
    _refuse_unsafe_target(bundle, path)
    if "bundle_uid" in purpose.meta:
        raise _seed_uid_refuse(
            "E_SEED_UID_PRESENT", "meta/purpose.md already has a bundle_uid key; "
            "this command never replaces one, valid or not")
    if any("okf_id" in c.meta for c in bundle.concepts()):
        raise _seed_uid_refuse(
            "E_SEED_UID_NOT_FRESH", "a page already carries an okf_id, so this is not a fresh seed; "
            "use `okfy migrate ids`")
    for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        if run_git(root, "var", who, capture_output=True).returncode != 0:
            raise _seed_uid_refuse("E_SEED_UID_STATE", "git cannot resolve an author and a committer")

    uid = new_id()
    rel = "meta/purpose.md"
    try:
        _add_key(path, "bundle_uid", uid)
        run_git(root, "add", "--", rel, check=True, capture_output=True)
        run_git(root, "commit", "-q", "--no-verify", "-m", "migrate seed-uid: bundle_uid",
                "--", rel, check=True, capture_output=True)
        commit = run_git(root, "rev-parse", "--verify", "HEAD^{commit}", check=True,
                         capture_output=True, encoding="utf-8").stdout.strip()
        parent = run_git(root, "rev-parse", "--verify", "HEAD^", check=True,
                         capture_output=True, encoding="utf-8").stdout.strip()
        names = run_git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", commit,
                        check=True, capture_output=True, encoding="utf-8").stdout
        stored = run_git(root, "show", f"{commit}:{rel}", check=True,
                         capture_output=True, encoding="utf-8").stdout
        clean = run_git(root, "status", "--porcelain=v1", "--untracked-files=all", check=True,
                        capture_output=True, encoding="utf-8").stdout
        confirmed = (commit != before and parent == before and names == rel + "\0"
                     and frontmatter.parse(stored)[0].get("bundle_uid") == uid
                     and path.read_text(encoding="utf-8") == stored and not clean.strip())
    except Exception as exc:  # after the first write: never reported as a refusal
        raise SeedUidUnconfirmed(
            "E_SEED_UID_UNCONFIRMED: a bundle_uid line was written to meta/purpose.md and its commit "
            f"could not be confirmed ({type(exc).__name__}); this copy may be changed: do not use it "
            "and do not run the command on it again, start from a new copy of the seed") from exc
    if not confirmed:
        raise SeedUidUnconfirmed(
            "E_SEED_UID_UNCONFIRMED: a bundle_uid line was written to meta/purpose.md and the commit "
            "read back is not the one expected; this copy may be changed: do not use it and do not "
            "run the command on it again, start from a new copy of the seed")
    return {"bundle_uid": uid, "commit": commit}
