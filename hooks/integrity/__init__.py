"""Test-integrity engine, split by concern.

Importing this package exposes every public and private name of the submodules, so callers can
keep using a single flat namespace (``hooks/test_integrity.py`` re-exports it).
"""
from . import common, pyanalysis, multilang, gaming, policy, store, commands, diff, runtracker  # noqa: F401

for _mod in (common, pyanalysis, multilang, gaming, policy, store, commands, diff, runtracker):
    for _name, _value in vars(_mod).items():
        if not _name.startswith("__"):
            globals().setdefault(_name, _value)
