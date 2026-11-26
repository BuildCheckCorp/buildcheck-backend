"""Idempotent bootstrap executed on every API start (see docker-entrypoint.sh)."""

import logging

logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")
log = logging.getLogger("seed")


def main() -> None:
    log.info("nothing to load yet")


if __name__ == "__main__":
    main()
