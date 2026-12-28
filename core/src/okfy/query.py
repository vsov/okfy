"""Retrieval: lexicon-expanded BM25 over the index (ADR-0013). Accepted lexicon
rows pin their maps_to concepts first (via: lexicon); BM25 over the expanded
query fills the rest. Stale concepts stay visible but marked — no demotion."""
from okfy import lexicon
from okfy.bm25 import BM25, query_terms, tokenize
from okfy.bundle import Bundle, Concept
from okfy.index import load_index, period_value
from okfy.validate import external_links


def _hit(c: dict, score: float | None = None) -> dict:
    h = {"id": c["id"], "type": c["type"], "title": c["title"],
         "description": c["description"], "score": score}
    if c.get("stale"):
        h["stale"] = True
        h["stale_reason"] = c.get("stale_reason", "")
    for f in ("period_start", "period_end"):   # dated concepts only
        if c.get(f):
            h[f] = c[f]
    return h


SORTS = ("relevance", "period", "period_desc")
E_PERIOD = "E_QUERY_PERIOD"


def period_bound(value: str | None, *, end: bool) -> str | None:
    """A period_from / period_to argument as RFC3339 UTC. A bare date
    (`2026-12-16`) covers that whole day: 00:00:00Z as a lower bound,
    23:59:59Z as an upper one. Refused, by name, when it is not a date."""
    if value is None or str(value).strip() == "":
        return None
    v = str(value).strip()
    out = period_value(v)
    if out is None:
        flag = "period_to" if end else "period_from"
        raise ValueError(
            f"{E_PERIOD}: {flag} {value!r} is not a recognized date — use a "
            "bare date (e.g. 2026-12-16) or an ISO 8601 timestamp "
            "(e.g. 2026-12-16T14:15:02Z)")
    if end and len(v) == 10:
        out = out[:10] + "T23:59:59Z"
    return out


def _types(v: str | list[str] | tuple[str, ...] | None) -> set[str]:
    if v is None:
        return set()
    return {v} if isinstance(v, str) else {str(t) for t in v}


def _overlaps(c: dict, lo: str | None, hi: str | None) -> bool:
    """True when the concept's period meets [lo, hi]. A concept with no
    period never matches a period filter; one with only a start or only an
    end is read as that single instant."""
    start = c.get("period_start") or c.get("period_end")
    end = c.get("period_end") or c.get("period_start")
    if start is None:
        return False
    return (lo is None or end >= lo) and (hi is None or start <= hi)


# Frontmatter fields a hit repeats from its page when the page sets them: when
# a fact was last checked and when it stops holding.
PAGE_FACT_FIELDS = ("verified_at", "expires")


def page_facts(bundle: Bundle, hit: dict) -> dict:
    """Adds to a hit what a reader weighs before opening the page: `bytes`, the
    size of the concept file, and `verified_at` / `expires` when its
    frontmatter sets them (as RFC3339 UTC where they parse as a date or time,
    else as written). Read from the page, not the index: adding them there
    would move the retrieval fingerprint every recorded eval is pinned to.
    A page that cannot be read adds nothing."""
    try:
        c = bundle.get(hit["id"])
        size = c.path.stat().st_size if c is not None else None
    except Exception:  # unreadable or unparsable page: the hit stays as it was
        return hit
    if c is None:
        return hit
    hit["bytes"] = size
    for f in PAGE_FACT_FIELDS:
        v = c.meta.get(f)
        if v is None or v == "":
            continue
        hit[f] = period_value(v) or str(v)
    return hit


def filter_pool(idx: dict, type_: str | None = None, tag: str | None = None,
                include_meta: bool = False, include_stale: bool = True, *,
                exclude_type: str | list[str] | tuple[str, ...] | None = None,
                period_from: str | None = None,
                period_to: str | None = None) -> list[dict]:
    """The concepts a query may rank. exclude_type drops one type or several
    (e.g. "Meeting", so dated entries do not crowd out topic pages).
    period_from / period_to keep only concepts whose period_start..period_end
    overlaps the window; either bound may be left open."""
    skip = _types(exclude_type)
    lo = period_bound(period_from, end=False)
    hi = period_bound(period_to, end=True)
    dated = lo is not None or hi is not None
    return [c for c in idx["concepts"]
            if (include_meta or not c["id"].startswith("meta/"))
            and (type_ is None or c["type"] == type_)
            and c["type"] not in skip
            and (tag is None or tag in c["tags"])
            and (include_stale or not c.get("stale"))
            and (not dated or _overlaps(c, lo, hi))]


def sort_hits(hits: list[dict], sort: str) -> list[dict]:
    """Reorder ranked hits. `relevance` keeps the ranking; `period` orders by
    period_start (oldest first), `period_desc` newest first. Hits with no
    period go last in both, in their ranked order."""
    if sort not in SORTS:
        raise ValueError(f"{E_PERIOD}: sort {sort!r} is not one of {', '.join(SORTS)}")
    if sort == "relevance":
        return hits
    dated = [h for h in hits if h.get("period_start") or h.get("period_end")]
    undated = [h for h in hits if not (h.get("period_start") or h.get("period_end"))]
    dated.sort(key=lambda h: (h.get("period_start") or h.get("period_end"), h["id"]),
               reverse=(sort == "period_desc"))
    return dated + undated


def domain_tokens(pool: list[dict], text: str) -> frozenset[str]:
    """Stopwords the query uses as a NAME: when the whole query, token for
    token, is some concept's title or alias in the pool, its tokens are never
    dropped as stopwords (bm25.query_terms), so a concept whose alias is
    exactly "and" or "as of" stays reachable. Anything less keeps them noise:
    a name merely occurring in the query ("who is the" beside a title "The",
    "The Rules of the Road") would turn `the` into a scoring term for every
    body. Identifiers are not indexed (index.concept_tokens), so protecting
    an id slug would only add noise."""
    q = tokenize(text)
    for c in pool:
        for name in [c.get("title") or "", *(c.get("aliases") or [])]:
            if q and tokenize(str(name)) == q:
                return frozenset(q)
    return frozenset()


def search_pool(pool: list[dict], pins: list[str], text: str, n: int,
                raw: str | None = None) -> list[dict]:
    """Pinned concepts first (via: lexicon, no score); BM25 over the rest of
    the pool fills the remainder of n. Pins outside the pool are dropped.
    Every hit carries `matched_terms`: the query's terms (stopwords dropped
    unless the whole query is a title or alias in the pool; lexicon
    expansion included) found anywhere in the concept — title,
    aliases, tags, description or body. `raw` is the user's own query when
    `text` is its expansion: the whole-query name check compares the words
    the user typed, not what a lexicon or crosswalk appended."""
    by_id = {c["id"]: c for c in pool}
    qt = query_terms(text, domain_tokens(pool, text if raw is None else raw))
    results = [dict(_hit(by_id[p]), via="lexicon") for p in pins if p in by_id][:n]
    rest = [c for c in pool if c["id"] not in set(pins)]
    bm = BM25([c["tokens"] for c in rest])
    results += [_hit(rest[i], round(s, 3))
                for i, s in bm.search(qt, max(0, n - len(results)))]
    for h in results:
        h["matched_terms"] = sorted(set(qt) & set(by_id[h["id"]]["tokens"]))
    return results


def query(bundle: Bundle, text: str, type_: str | None = None, tag: str | None = None,
          n: int = 10, include_meta: bool = False, expand: bool = True,
          include_stale: bool = True, *,
          exclude_type: str | list[str] | tuple[str, ...] | None = None,
          period_from: str | None = None, period_to: str | None = None,
          sort: str = "relevance") -> dict:
    if sort not in SORTS:           # refuse before any work is done
        raise ValueError(f"{E_PERIOD}: sort {sort!r} is not one of {', '.join(SORTS)}")
    pool = filter_pool(load_index(bundle), type_, tag, include_meta, include_stale,
                       exclude_type=exclude_type, period_from=period_from,
                       period_to=period_to)
    eff = lexicon.expand(lexicon.load_rows(bundle) if expand else [], text)
    hits = search_pool(pool, eff["pins"], eff["expanded_query"], n, raw=text)
    for h in hits:
        page_facts(bundle, h)
    return {"results": sort_hits(hits, sort),
            "expanded_query": eff["expanded_query"], "notes": eff["notes"]}


def show(bundle: Bundle, concept_id: str) -> Concept:
    c = bundle.get(concept_id)
    if c is None:
        raise KeyError(f"concept not found: {concept_id}")
    return c


def links(bundle: Bundle, concept_id: str) -> dict:
    idx = load_index(bundle)
    by_id = {c["id"]: c for c in idx["concepts"]}
    if concept_id not in by_id:
        raise KeyError(f"concept not found in index: {concept_id}")
    out = by_id[concept_id]["links"]
    backlinks = sorted(c["id"] for c in idx["concepts"] if concept_id in c["links"])
    # Read from the page, not the index: adding it there would move the
    # retrieval fingerprint every recorded eval is pinned to.
    external = external_links(show(bundle, concept_id).body)
    return {"id": concept_id, "out": out, "backlinks": backlinks, "external": external}
