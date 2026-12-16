#!/usr/bin/env python3
"""Test-integrity engine (facade).

The implementation lives in the ``integrity`` package next to this file, split by concern:
``common`` (constants, test-file detection), ``pyanalysis`` (Python AST diff analysis),
``multilang`` (JS/TS, Go, Rust and test-config analysis), ``store`` (git helpers, base commits,
human-granted overrides), ``commands`` (edit/command intent and test-command checks) and ``diff``
(whole-diff check). This module re-exports every name so ``import test_integrity`` keeps working.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import integrity as _integrity  # noqa: E402

globals().update({k: v for k, v in vars(_integrity).items() if not k.startswith("__")})
