"""Experiment classes, one per file. available() finds them, so a new file needs no
registering; files starting with "_" (the template) are skipped."""
from __future__ import annotations

import importlib
import inspect
import pkgutil

from ..experiment import Experiment


def available() -> dict[str, type[Experiment]]:
    """id -> class for every experiment in this folder, sorted by id."""
    found: dict[str, type[Experiment]] = {}
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{__name__}.{info.name}")
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if (issubclass(cls, Experiment) and cls.__module__ == module.__name__
                    and not inspect.isabstract(cls)):
                found[cls.id] = cls
    return dict(sorted(found.items()))
