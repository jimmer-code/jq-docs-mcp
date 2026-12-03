"""JoinQuant public-documentation scraper, parser, DB builder, and auditor."""

from .pages import PAGE_SPECS, PAGES, PageSpec, get_page_spec

__all__ = ["PAGE_SPECS", "PAGES", "PageSpec", "get_page_spec"]
