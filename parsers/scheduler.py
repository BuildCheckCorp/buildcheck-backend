"""Parser worker entrypoint (placeholder until the parsers stage)."""

import logging
import time

logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")
log = logging.getLogger("parsers.scheduler")


def main() -> None:
    log.info("parser worker started (no parsers registered yet)")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
