"""Search in several sources, recorded in search_log and deduplicated into candidates."""
import json
from pathlib import Path

from . import arxiv, openalex, scopus
from .common import add_candidates

SOURCES = {"scopus": scopus.search, "openalex": openalex.search, "arxiv": arxiv.search}


def run_search(con, cache_dir: Path, source: str, query: str, max_results: int = 200) -> dict:
    items, meta = SOURCES[source](query, cache_dir, max_results)
    new, dup = add_candidates(con, items)
    con.execute("INSERT INTO search_log(source,query,params,n_results,cache_path) VALUES(?,?,?,?,?)",
                (source, query, json.dumps(meta.get("params", {})), len(items), meta.get("cache_path", "")))
    con.commit()
    return {"source": source, "query": query, "results": len(items), "new": new, "duplicates": dup}
