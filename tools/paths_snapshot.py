"""Every file path each pipeline module ends up with, as text: run before and after a change to
where paths are defined, and diff the two outputs (they must be identical).

Run from the repo root:  python tools/paths_snapshot.py > before.txt
"""

import importlib
import pkgutil
from pathlib import PurePath

import pipeline


def show(v) -> str | None:
    if isinstance(v, PurePath):
        return f"Path({v.as_posix()!r})"
    if isinstance(v, str) and ("data/" in v or "reference/" in v):
        return repr(v)
    if isinstance(v, (list, tuple)) and v and all(isinstance(x, (PurePath, str)) for x in v):
        shown = [show(x) for x in v]
        return f"[{', '.join(shown)}]" if all(shown) else None
    return None


def main() -> None:
    for m in sorted(pkgutil.iter_modules(pipeline.__path__), key=lambda m: m.name):
        mod = importlib.import_module(f"pipeline.{m.name}")
        for name in sorted(vars(mod)):
            s = show(getattr(mod, name))
            if s is not None and name.isupper():
                print(f"{m.name}.{name} = {s}")


if __name__ == "__main__":
    main()
