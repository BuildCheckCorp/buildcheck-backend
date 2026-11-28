"""Store registry.

Adding a store = a new package with a `BaseParser` subclass + one line here
(and the store code in `app.models.catalog.STORES` with its CHECK constraints).
Nothing else in the parsing pipeline needs to change.
"""

from __future__ import annotations

from parsers.base import BaseParser
from parsers.citilink.parser import CitilinkParser
from parsers.dns.parser import DnsParser
from parsers.regard.parser import RegardParser

PARSERS: dict[str, type[BaseParser]] = {}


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
