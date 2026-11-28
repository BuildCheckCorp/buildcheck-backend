"""Store registry.

Adding a store = a new package with a `BaseParser` subclass + one line here
(and the store code in `app.models.catalog.STORES` with its CHECK constraints).
Nothing else in the parsing pipeline needs to change.
"""

from __future__ import annotations

from collections.abc import Callable

from parsers.base import BaseParser
from parsers.citilink.parser import CitilinkParser
from parsers.citilink.parser import search_url as citilink_search_url
from parsers.dns.listing import search_url as dns_search_url
from parsers.dns.parser import DnsParser
from parsers.normalizer import search_query
from parsers.regard.parser import RegardParser
from parsers.regard.parser import search_url as regard_search_url

PARSERS: dict[str, type[BaseParser]] = {}

# The store search a parser opens for a part (same query as in its start_urls()).
_SEARCH_URLS: dict[str, Callable[[str], str]] = {
    "dns": dns_search_url,
    "citilink": citilink_search_url,
    "regard": regard_search_url,
}


def search_url_for(store: str, brand: str, model: str) -> str | None:
    """URL of the store search for a catalogue part; None for a store without search."""
    build = _SEARCH_URLS.get(store)
    return build(search_query(brand, model)) if build else None


def register(parser_cls: type[BaseParser]) -> type[BaseParser]:
    PARSERS[parser_cls.store] = parser_cls
    return parser_cls


def get_parser(store: str) -> type[BaseParser]:
    try:
        return PARSERS[store]
    except KeyError:
        raise KeyError(f"no parser registered for store {store!r}") from None


register(DnsParser)
register(CitilinkParser)
register(RegardParser)
