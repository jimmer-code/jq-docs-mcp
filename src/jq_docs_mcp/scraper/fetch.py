"""Zero-login JoinQuant documentation fetcher with an optional raw cache."""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .pages import PAGE_SPECS, PageSpec, get_page_spec

CONTENT_ENDPOINT = "https://www.joinquant.com/help/api/getContent"
TREE_ENDPOINT = "https://www.joinquant.com/help/api/getHelpDocTree"
USER_AGENT = "jq-docs-mcp/2.0 (+https://github.com/jimmer-code/jq-docs-mcp)"


@dataclass(slots=True)
class FetchedPage:
    """Decoded payload for one documentation page."""

    spec: PageSpec
    content_html: str
    tree: dict[str, Any]
    content_json: dict[str, Any]
    tree_json: dict[str, Any]
    from_cache: bool


def content_cache_path(cache_dir: str | Path, page_name: str) -> Path:
    return Path(cache_dir) / f"{page_name}.getContent.json"


def tree_cache_path(cache_dir: str | Path, page_name: str) -> Path:
    return Path(cache_dir) / f"{page_name}.getHelpDocTree.json"


def html_cache_path(cache_dir: str | Path, page_name: str) -> Path:
    return Path(cache_dir) / f"{page_name}.html"


def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        value = json.load(fh)
    if not isinstance(value, dict):
        raise ValueError(f"cache file {path} does not contain a JSON object")
    return value


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(path)


def _get_json(client: httpx.Client, endpoint: str, page_name: str) -> dict[str, Any]:
    response = client.get(endpoint, params={"name": page_name})
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"{endpoint}?name={page_name} returned non-object JSON")
    return payload


def fetch_page(
    page: str | PageSpec,
    *,
    cache_dir: str | Path | None = None,
    refresh: bool = False,
    client: httpx.Client | None = None,
    delay: float = 0.0,
) -> FetchedPage:
    """Fetch one public page through JoinQuant's JSON endpoints.

    When ``cache_dir`` is supplied, the exact upstream JSON responses are reused
    if present.  Newly fetched responses are written back as raw JSON, plus a
    decoded ``<page>.html`` convenience copy for offline parser development.
    """
    spec = page if isinstance(page, PageSpec) else get_page_spec(page)
    cache = Path(cache_dir) if cache_dir is not None else None
    cpath = content_cache_path(cache, spec.name) if cache else None
    tpath = tree_cache_path(cache, spec.name) if cache else None

    if (
        not refresh
        and cpath is not None
        and tpath is not None
        and cpath.exists()
        and tpath.exists()
        and cpath.stat().st_size > 2
        and tpath.stat().st_size > 2
    ):
        content_json = _read_json(cpath)
        tree_json = _read_json(tpath)
        from_cache = True
    else:
        owns_client = client is None
        if client is None:
            client = httpx.Client(
                timeout=httpx.Timeout(120.0),
                headers={"User-Agent": USER_AGENT},
                follow_redirects=True,
            )
        try:
            content_json = _get_json(client, CONTENT_ENDPOINT, spec.name)
            if delay:
                time.sleep(delay)
            tree_json = _get_json(client, TREE_ENDPOINT, spec.name)
        finally:
            if owns_client:
                client.close()
        if cache is not None:
            _write_json_atomic(cpath, content_json)  # type: ignore[arg-type]
            _write_json_atomic(tpath, tree_json)  # type: ignore[arg-type]
        from_cache = False

    html = content_json.get("data") or ""
    if not isinstance(html, str) or not html.strip():
        raise ValueError(f"JoinQuant page {spec.name!r} returned an empty getContent payload")
    tree_payload = tree_json.get("data") or {}
    tree = tree_payload if isinstance(tree_payload, dict) else {"tree": tree_payload}
    if cache is not None:
        html_path = html_cache_path(cache, spec.name)
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(html, encoding="utf-8")
    return FetchedPage(
        spec=spec,
        content_html=html,
        tree=tree,
        content_json=content_json,
        tree_json=tree_json,
        from_cache=from_cache,
    )


def fetch_pages(
    pages: tuple[str, ...] | list[str] | None = None,
    *,
    cache_dir: str | Path | None = None,
    refresh: bool = False,
    delay: float = 0.15,
) -> list[FetchedPage]:
    """Fetch several pages sequentially with one reusable HTTP client."""
    selected = pages or tuple(spec.name for spec in PAGE_SPECS)
    out: list[FetchedPage] = []
    with httpx.Client(
        timeout=httpx.Timeout(120.0),
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as client:
        for idx, name in enumerate(selected):
            out.append(
                fetch_page(
                    name,
                    cache_dir=cache_dir,
                    refresh=refresh,
                    client=client,
                    delay=delay if idx else 0.0,
                )
            )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pages", nargs="*", help="page names; defaults to all 20 public pages")
    parser.add_argument("--cache-dir", type=Path, required=True, help="raw JSON/HTML cache directory")
    parser.add_argument("--refresh", action="store_true", help="ignore existing cache entries")
    args = parser.parse_args(argv)
    pages = tuple(args.pages) if args.pages else None
    for item in fetch_pages(pages, cache_dir=args.cache_dir, refresh=args.refresh):
        origin = "cache" if item.from_cache else "live"
        print(f"{item.spec.name:20s} {len(item.content_html):8d} bytes  {origin}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
