"""Manual parser run from the command line (prints a journal summary).

    python -m parsers.run citilink
    python -m parsers.run all
"""

from __future__ import annotations

import logging
import sys

from app.db import SessionLocal
from parsers.registry import PARSERS


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    target = argv[1] if len(argv) > 1 else "all"
    stores = list(PARSERS) if target == "all" else [target]
    unknown = [s for s in stores if s not in PARSERS]
    if unknown:
        print(f"unknown store: {', '.join(unknown)}; available: {', '.join(PARSERS)}", file=sys.stderr)
        return 2
    for store in stores:
        with SessionLocal() as db:
            run = PARSERS[store](db).run(trigger="manual")
            duration = (run.finished_at - run.started_at).total_seconds()
            print(
                f"RESULT store={store} status={run.status} offers_saved={run.items_processed} "
                f"errors={run.errors_count} duration={duration:.0f}s"
            )
            for error in run.errors[:5]:
                print(f"  ERROR {error.message} | {error.url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
