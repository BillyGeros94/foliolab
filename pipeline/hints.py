"""Type aliases used in the pipeline's type hints. Hints only: nothing in the pipeline checks them at
run time; they say what a function expects."""

from collections.abc import Callable
from datetime import date

import pandas as pd
from requests import Session

DateLike = date | str | pd.Timestamp     # a year end as the data carries it: a date, "2024-12-31" or a Timestamp
Sleep = Callable[[float], None]          # time.sleep, or a stand-in that tests pass to skip the pauses

__all__ = ["DateLike", "Session", "Sleep"]
