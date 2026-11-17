"""One log format for every step: time, level, message (GitHub Actions shows the same lines)."""

import logging

FORMAT = "%(asctime)s %(levelname)s %(message)s"


def setup() -> None:
    """Log INFO and above to the console. Called once at the start of a step's main()."""
    logging.basicConfig(level=logging.INFO, format=FORMAT)
