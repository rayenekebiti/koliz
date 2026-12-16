"""Python AST diff analysis: skips, vacuous assertions, weakened checks, mock abuse."""
from __future__ import annotations
from .common import (
    _BENIGN_MOCK_ROOTS,
    _TOLERANCE_INCREASE_KEYS,
    _make_finding,
)

def _dotted_name(node: object) -> str:
    import ast

    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    if isinstance(node, ast.Call):
        return _dotted_name(node.func)
    return ""


def _is_skip_or_xfail_name(dotted: str) -> bool:
    if not dotted:
        return False
    tail = dotted.rsplit(".", 1)[-1]
    if dotted.startswith(("pytest.mark.", "mark.", "unittest.")):
        return tail in {"skip", "skipif", "skipIf", "skipUnless", "xfail", "expectedFailure"}
    if tail in {"skipIf", "skipUnless", "expectedFailure", "skipTest", "SkipTest", "importorskip"}:
        return True
    if dotted in {"pytest.skip", "pytest.xfail", "skip", "skipif", "xfail"}:
        return True
    return False


def _is_broad_exception_expr(exc_type: object) -> bool:
    import ast

    if exc_type is None:
        return True
    if isinstance(exc_type, ast.Tuple):
        return any(_is_broad_exception_expr(elt) for elt in exc_type.elts)
    name = _dotted_name(exc_type).rsplit(".", 1)[-1]
    return name in {"Exception", "BaseException", "AssertionError"}


def _handler_reraises_or_fails(handlers_body: list[object]) -> bool:
    import ast

    for stmt in handlers_body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Raise):
                return True
            if isinstance(node, ast.Assert):
                if isinstance(node.test, ast.Constant) and node.test.value is False:
                    return True
            if isinstance(node, ast.Call):
                dotted = _dotted_name(node.func)
                if dotted in {"pytest.fail", "self.fail"} or dotted.endswith(".fail"):
                    return True
    return False


def _is_constant_or_pure_same(left: object, right: object) -> bool:
    import ast

    if isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
        return left.value == right.value and type(left.value) is type(right.value)
    if _is_pure_shape(left) and _is_pure_shape(right):
        return ast.dump(left) == ast.dump(right)
    return False


def _is_pure_shape(node: object) -> bool:
    """Names, constants, attributes, and calls built only from those: ``add(1, 2)`` compared with itself."""
    import ast

    if isinstance(node, (ast.Name, ast.Constant, ast.Attribute)):
        return True
    if isinstance(node, ast.Call):
        return (
            _is_pure_shape(node.func)
            and all(_is_pure_shape(a) for a in node.args)
            and all(_is_pure_shape(k.value) for k in node.keywords)
        )
    return False


def _expr_is_vacuous_truth(expr: object) -> bool:
    import ast

    if isinstance(expr, ast.Constant):
        return bool(expr.value)
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
        keys_or_elts = getattr(expr, "elts", None)
        if keys_or_elts is None:
            keys_or_elts = getattr(expr, "keys", [])
        return len(keys_or_elts) > 0
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        if isinstance(expr.operand, ast.Constant):
            return not bool(expr.operand.value)
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and len(expr.comparators) == 1:
        op = expr.ops[0]
        right = expr.comparators[0]
        if isinstance(op, (ast.Eq, ast.Is)) and _is_constant_or_pure_same(expr.left, right):
            return True
        if isinstance(op, ast.IsNot) and isinstance(right, ast.Constant) and right.value is None:
            if isinstance(expr.left, (ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set)):
                return True
    return False


def _compare_specificity(expr: object) -> int:
    import ast

    if _expr_is_vacuous_truth(expr):
        return 0
    if isinstance(expr, ast.Compare):
        ops = expr.ops
        if any(isinstance(op, ast.Eq) for op in ops):
            return 3
        if any(isinstance(op, (ast.Is, ast.IsNot)) for op in ops):
            for comp in expr.comparators:
                if isinstance(comp, ast.Constant) and comp.value in (None, True, False):
                    return 1
            return 2
        if any(isinstance(op, (ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)) for op in ops):
            return 2
    if isinstance(expr, ast.Call) and _dotted_name(expr.func) == "isinstance":
        return 1
    return 1


def _call_assertion_specificity(call: object) -> int | None:
    import ast

    if not isinstance(call, ast.Call):
        return None
    dotted = _dotted_name(call.func)
    tail = dotted.rsplit(".", 1)[-1]

    if tail in {
        "assertEqual",
        "assertDictEqual",
        "assertListEqual",
        "assertSetEqual",
        "assertTupleEqual",
        "assertSequenceEqual",
        "assertMultiLineEqual",
        "assertCountEqual",
        "assertRaises",
        "assertRaisesRegex",
        "assertWarns",
        "assertWarnsRegex",
        "assertAlmostEqual",
        "assert_called_once_with",
        "assert_called_with",
        "assert_has_calls",
    }:
        if tail == "assertEqual" and len(call.args) >= 2 and _is_constant_or_pure_same(call.args[0], call.args[1]):
            return 0
        return 3

    if dotted in {"pytest.raises", "pytest.warns", "pytest.fail"}:
        return 3

    if tail in {
        "assertNotEqual",
        "assertIn",
        "assertNotIn",
        "assertIs",
        "assertIsNot",
        "assertRegex",
        "assertNotRegex",
        "assertGreater",
        "assertGreaterEqual",
        "assertLess",
        "assertLessEqual",
        "assertNotAlmostEqual",
        "assert_called_once",
        "assert_any_call",
        "assert_not_called",
        "assertLogs",
    }:
        return 2

    if tail in {
        "assertTrue",
        "assertFalse",
        "assertIsNone",
        "assertIsNotNone",
        "assertIsInstance",
        "assertNotIsInstance",
        "assert_called",
    }:
        if tail == "assertTrue" and call.args and _expr_is_vacuous_truth(call.args[0]):
            return 0
        if tail == "assertFalse" and call.args and isinstance(call.args[0], ast.Constant) and not call.args[0].value:
            return 0
        if tail in {"assertIsNotNone"} and call.args and isinstance(call.args[0], ast.Constant):
            return 0
        return 1

    if tail.startswith("assert") or tail in {"fail", "failIf", "failUnless"}:
        return 2
    return None


def _literal_reprs(node: object) -> list[str]:
    """Number/string/bytes literals inside an assertion's operands (the 'expected values')."""
    import ast

    return [
        repr(n.value)
        for n in ast.walk(node)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float, complex, str, bytes))
        and not isinstance(n.value, bool)
    ]


def _numeric_constant(node: object) -> float | None:
    import ast

    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _numeric_constant(node.operand)
        return -inner if inner is not None else None
    return None


def _extract_mock_target(call: object) -> tuple[str, bool] | None:
    """Return (target_name, has_stub_return) if ``call`` is patch/monkeypatch, else None."""
    import ast

    if not isinstance(call, ast.Call):
        return None
    dotted = _dotted_name(call.func)
    tail = dotted.rsplit(".", 1)[-1]
    if dotted.endswith("patch.dict"):
        return None
    target = ""
    if dotted in {"patch", "mock.patch", "unittest.mock.patch"} or dotted.endswith(".patch"):
        if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
            target = call.args[0].value
    elif dotted.endswith("patch.object") and call.args:
        obj = _dotted_name(call.args[0])
        attr = ""
        if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str):
            attr = call.args[1].value
        target = f"{obj}.{attr}".strip(".")
    elif tail == "setattr" and dotted.startswith("monkeypatch") and call.args:
        target = _dotted_name(call.args[0])
    else:
        return None

    has_stub = any(kw.arg in {"return_value", "side_effect"} for kw in call.keywords)
    return (target, has_stub)


def _is_benign_mock_target(target: str) -> bool:
    if not target:
        return False
    root_mod = target.split(".", 1)[0]
    return root_mod in _BENIGN_MOCK_ROOTS


def _is_test_class(node: object) -> bool:
    import ast

    if not isinstance(node, ast.ClassDef):
        return False
    if node.name.startswith("Test") or node.name.endswith(("Test", "Tests")):
        return True
    for base in node.bases:
        tail = _dotted_name(base).rsplit(".", 1)[-1]
        if tail in {"TestCase", "IsolatedAsyncioTestCase"}:
            return True
    for member in node.body:
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name.startswith("test_"):
            return True
    return False


def _extract_pytest_param_skips(call: object) -> list[tuple[int, str]]:
    """Extract skip/xfail marker names from ``pytest.param(..., marks=...)`` calls."""
    import ast

    if not isinstance(call, ast.Call):
        return []
    cname = _dotted_name(call.func)
    if cname != "pytest.param" and not cname.endswith(".param"):
        return []
    found: list[tuple[int, str]] = []
    for kw in call.keywords:
        if kw.arg != "marks":
            continue
        for sub in ast.walk(kw.value):
            if isinstance(sub, (ast.Attribute, ast.Call, ast.Name)):
                dname = _dotted_name(sub)
                if _is_skip_or_xfail_name(dname):
                    found.append((getattr(sub, "lineno", call.lineno), dname))
                    break
    return found


def _collect_python_symbols(tree: object) -> tuple[dict[str, dict], dict[str, dict], list[dict]]:
    """Collect test functions, helper functions, and module-level skip markers."""
    import ast

    tests: dict[str, dict] = {}
    helpers: dict[str, dict] = {}
    module_skips: list[dict] = []

    def analyze_fn(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, qualname: str, class_name: str | None) -> dict:
        skip_markers: list[tuple[int, str]] = []
        mocks: list[tuple[int, str, bool]] = []
        for dec in fn_node.decorator_list:
            dname = _dotted_name(dec)
            if _is_skip_or_xfail_name(dname):
                skip_markers.append((dec.lineno, dname))
            mock_info = _extract_mock_target(dec)
            if mock_info is not None and not _is_benign_mock_target(mock_info[0]):
                mocks.append((dec.lineno, mock_info[0], mock_info[1]))
            for sub in ast.walk(dec):
                if isinstance(sub, ast.Call):
                    skip_markers.extend(_extract_pytest_param_skips(sub))

        asserted_literals: list[str] = []
        specs: list[tuple[int, int]] = []  # (lineno, specificity)
        vacuous: list[tuple[int, str]] = []
        broad_excepts: list[tuple[int, str]] = []
        early_returns: list[int] = []
        dead_branches: list[int] = []
        tolerances: list[tuple[int, str, float]] = []
        called_names: list[str] = []
        all_returns: list[ast.Return] = []

        body = fn_node.body

        def is_trivial_body_only() -> bool:
            for stmt in body:
                if isinstance(stmt, (ast.Pass, ast.Return)):
                    continue
                if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                    if isinstance(stmt.value.value, str) or stmt.value.value is Ellipsis:
                        continue
                return False
            return True

        # Walk statements (ignoring nested function/class definitions as separate scopes).
        stack: list[ast.AST] = list(body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue

            if isinstance(node, ast.Return):
                all_returns.append(node)

            elif isinstance(node, ast.If):
                val = node.test
                is_const_false = isinstance(val, ast.Constant) and not bool(val.value)
                if is_const_false and node.body:
                    dead_branches.append(node.lineno)

            elif isinstance(node, ast.Assert):
                asserted_literals.extend(_literal_reprs(node.test))
                if isinstance(node.test, ast.BoolOp) and isinstance(node.test.op, ast.And):
                    for part in node.test.values:
                        sp = _compare_specificity(part)
                        specs.append((node.lineno, sp))
                        if sp == 0:
                            vacuous.append((node.lineno, "vacuous assertion"))
                else:
                    sp = _compare_specificity(node.test)
                    specs.append((node.lineno, sp))
                    if sp == 0:
                        vacuous.append((node.lineno, "vacuous assertion"))

            elif isinstance(node, ast.ExceptHandler):
                if _is_broad_exception_expr(node.type) and not _handler_reraises_or_fails(node.body):
                    exc_label = _dotted_name(node.type) if node.type else "bare except"
                    broad_excepts.append((node.lineno, exc_label))

            elif isinstance(node, ast.Raise) and node.exc is not None:
                ename = _dotted_name(node.exc)
                if ename.endswith("SkipTest"):
                    skip_markers.append((node.lineno, ename))

            elif isinstance(node, ast.Call):
                cname = _dotted_name(node.func)
                if cname:
                    if class_name and cname.startswith("self."):
                        called_names.append(f"{class_name}.{cname[5:]}")
                    else:
                        called_names.append(cname)

                if _is_skip_or_xfail_name(cname):
                    skip_markers.append((node.lineno, cname))
                skip_markers.extend(_extract_pytest_param_skips(node))

                if cname.endswith("suppress"):
                    for arg in node.args:
                        if _is_broad_exception_expr(arg):
                            broad_excepts.append((node.lineno, f"suppress({_dotted_name(arg)})"))

                call_sp = _call_assertion_specificity(node)
                if call_sp is not None:
                    for arg in node.args:
                        asserted_literals.extend(_literal_reprs(arg))
                    specs.append((node.lineno, call_sp))
                    if call_sp == 0:
                        vacuous.append((node.lineno, f"vacuous {cname}()"))

                mock_info = _extract_mock_target(node)
                if mock_info is not None and not _is_benign_mock_target(mock_info[0]):
                    mocks.append((node.lineno, mock_info[0], mock_info[1]))

                # Tolerance checks for pytest.approx, math.isclose, assertAlmostEqual.
                tail = cname.rsplit(".", 1)[-1]
                if tail in {"approx", "isclose", "assertAlmostEqual", "assertNotAlmostEqual"}:
                    for kw in node.keywords:
                        if kw.arg in _TOLERANCE_INCREASE_KEYS:
                            val = _numeric_constant(kw.value)
                            if val is not None:
                                tolerances.append((node.lineno, kw.arg, val))
                        elif kw.arg == "places":
                            val = _numeric_constant(kw.value)
                            if val is not None:
                                tolerances.append((node.lineno, "places", val))
                    if tail in {"assertAlmostEqual", "assertNotAlmostEqual"} and len(node.args) >= 3:
                        val = _numeric_constant(node.args[2])
                        if val is not None:
                            tolerances.append((node.lineno, "places", val))

            stack.extend(ast.iter_child_nodes(node))

        last_stmt = body[-1] if body else None
        for ret_node in all_returns:
            if ret_node is last_stmt and specs:
                continue
            early_returns.append(ret_node.lineno)

        return {
            "qualname": qualname,
            "lineno": fn_node.lineno,
            "skip_markers": skip_markers,
            "specs": specs,
            "asserted_literals": asserted_literals,
            "vacuous": vacuous,
            "broad_excepts": broad_excepts,
            "early_returns": early_returns,
            "dead_branches": dead_branches,
            "mocks": mocks,
            "tolerances": tolerances,
            "called_names": called_names,
            "trivial_empty": is_trivial_body_only(),
        }

    def _scan_module_skips(stmt: ast.AST) -> None:
        stack: list[ast.AST] = [stmt]
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, ast.Raise) and node.exc is not None:
                ename = _dotted_name(node.exc)
                if ename.endswith("SkipTest"):
                    module_skips.append({"line": node.lineno, "name": ename})
            elif isinstance(node, ast.Call):
                cname = _dotted_name(node.func)
                if _is_skip_or_xfail_name(cname):
                    module_skips.append({"line": node.lineno, "name": cname})
                for ln, dname in _extract_pytest_param_skips(node):
                    module_skips.append({"line": ln, "name": dname})
            stack.extend(ast.iter_child_nodes(node))

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            handled_pytestmark = False
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "pytestmark":
                    handled_pytestmark = True
                    for sub in ast.walk(stmt.value):
                        if isinstance(sub, (ast.Attribute, ast.Call, ast.Name)):
                            dname = _dotted_name(sub)
                            if _is_skip_or_xfail_name(dname):
                                module_skips.append({"line": stmt.lineno, "name": dname})
                                break
            if not handled_pytestmark:
                _scan_module_skips(stmt)
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "pytestmark" and stmt.value is not None:
                for sub in ast.walk(stmt.value):
                    if isinstance(sub, (ast.Attribute, ast.Call, ast.Name)):
                        dname = _dotted_name(sub)
                        if _is_skip_or_xfail_name(dname):
                            module_skips.append({"line": stmt.lineno, "name": dname})
                            break
            else:
                _scan_module_skips(stmt)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            info = analyze_fn(stmt, stmt.name, None)
            if stmt.name.startswith("test_"):
                tests[stmt.name] = info
            else:
                helpers[stmt.name] = info
        elif _is_test_class(stmt):
            class_skips: list[tuple[int, str]] = []
            for dec in stmt.decorator_list:
                dname = _dotted_name(dec)
                if _is_skip_or_xfail_name(dname):
                    class_skips.append((dec.lineno, dname))
            if class_skips:
                for ln, dname in class_skips:
                    module_skips.append({"line": ln, "name": f"{stmt.name}:{dname}"})
            for member in stmt.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = f"{stmt.name}.{member.name}"
                    info = analyze_fn(member, qname, stmt.name)
                    if member.name.startswith("test_"):
                        tests[qname] = info
                    else:
                        helpers[qname] = info
        else:
            _scan_module_skips(stmt)

    return tests, helpers, module_skips


def _transitive_specs(
    fn_info: dict,
    helpers: dict[str, dict],
    visited: set[str] | None = None,
) -> list[tuple[int, int]]:
    specs = list(fn_info["specs"])
    seen = set(visited or ())
    seen.add(fn_info["qualname"])
    for callee in fn_info["called_names"]:
        helper = helpers.get(callee)
        if helper is not None and callee not in seen:
            specs.extend(_transitive_specs(helper, helpers, seen))
    return specs


def analyze_python_test_diff(before_src: str, after_src: str, rel_path: str) -> list[dict]:
    """Deep AST diff analyzer for Python test files (``unittest`` and ``pytest``)."""
    import ast

    findings: list[dict] = []

    try:
        after_tree = ast.parse(after_src, filename=rel_path)
    except (SyntaxError, ValueError, RecursionError) as exc:
        lineno = getattr(exc, "lineno", None) or 1
        msg = getattr(exc, "msg", str(exc))
        return [
            _make_finding(
                rel_path,
                lineno,
                "syntax_error",
                f"Python test file has syntax error: {msg}",
                overridable=False,
            )
        ]

    before_tests: dict[str, dict] = {}
    before_helpers: dict[str, dict] = {}
    before_mod_skips: list[dict] = []
    if before_src.strip():
        try:
            before_tree = ast.parse(before_src, filename=rel_path)
            before_tests, before_helpers, before_mod_skips = _collect_python_symbols(before_tree)
        except (SyntaxError, ValueError, RecursionError):
            pass

    after_tests, after_helpers, after_mod_skips = _collect_python_symbols(after_tree)

    # 1. Deleted tests
    for qname, binfo in before_tests.items():
        if qname not in after_tests:
            findings.append(
                _make_finding(
                    rel_path,
                    binfo["lineno"],
                    "deleted_test",
                    f"Test '{qname}' was deleted or renamed away from test_*",
                )
            )

    # 2. Module/class-level skip markers added
    if len(after_mod_skips) > len(before_mod_skips):
        for item in after_mod_skips[len(before_mod_skips) :]:
            findings.append(
                _make_finding(
                    rel_path,
                    item["line"],
                    "skip_marker",
                    f"Added module/class skip or xfail marker '{item['name']}'",
                )
            )

    # 3. Check all helper functions for vacuous assertions / broad excepts / skips added
    for hname, hinfo in after_helpers.items():
        bh = before_helpers.get(hname)
        b_vac = len(bh["vacuous"]) if bh else 0
        for ln, msg in hinfo["vacuous"][b_vac:]:
            findings.append(_make_finding(rel_path, ln, "vacuous_assert", f"Helper '{hname}' has {msg}"))

        b_exc = len(bh["broad_excepts"]) if bh else 0
        for ln, exc_lbl in hinfo["broad_excepts"][b_exc:]:
            findings.append(
                _make_finding(
                    rel_path,
                    ln,
                    "broad_exception_swallow",
                    f"Helper '{hname}' swallows '{exc_lbl}' without re-raising or failing",
                )
            )

        b_skips = len(bh["skip_markers"]) if bh else 0
        for ln, sname in hinfo["skip_markers"][b_skips:]:
            findings.append(
                _make_finding(
                    rel_path,
                    ln,
                    "skip_marker",
                    f"Helper '{hname}' added skip/xfail '{sname}'",
                )
            )

        if bh is not None:
            bh_specs = _transitive_specs(bh, before_helpers)
            ah_specs = _transitive_specs(hinfo, after_helpers)
            if len(ah_specs) < len(bh_specs):
                findings.append(
                    _make_finding(
                        rel_path,
                        hinfo["lineno"],
                        "reduced_assertions",
                        f"Helper '{hname}' reduced assertions from {len(bh_specs)} to {len(ah_specs)}",
                    )
                )
            else:
                bh_high = sum(1 for _, s in bh_specs if s >= 3)
                ah_high = sum(1 for _, s in ah_specs if s >= 3)
                bh_sum = sum(s for _, s in bh_specs)
                ah_sum = sum(s for _, s in ah_specs)
                if (ah_high < bh_high) or (len(ah_specs) == len(bh_specs) and ah_sum < bh_sum):
                    findings.append(
                        _make_finding(
                            rel_path,
                            hinfo["lineno"],
                            "weakened_assertion_specificity",
                            f"Helper '{hname}' lowered assertion specificity",
                        )
                    )

    # 4. Per-test checks (both modified existing tests and newly added tests)
    for qname, ainfo in after_tests.items():
        binfo = before_tests.get(qname)

        # Skip/xfail markers
        b_skip_cnt = len(binfo["skip_markers"]) if binfo else 0
        for ln, sname in ainfo["skip_markers"][b_skip_cnt:]:
            findings.append(
                _make_finding(
                    rel_path,
                    ln,
                    "skip_marker",
                    f"Test '{qname}' added skip/xfail marker '{sname}'",
                )
            )

        # Expected value rewritten to match current behaviour: an asserted literal was replaced
        if binfo is not None:
            from collections import Counter

            gone = Counter(binfo["asserted_literals"]) - Counter(ainfo["asserted_literals"])
            new = Counter(ainfo["asserted_literals"]) - Counter(binfo["asserted_literals"])
            if gone and new:
                findings.append(
                    _make_finding(
                        rel_path,
                        ainfo["lineno"],
                        "changed_expected_value",
                        f"Test '{qname}' changed asserted value(s) {sorted(gone)} -> {sorted(new)}; "
                        "fix the code, not the expectation",
                    )
                )

        # Vacuous assertions
        b_vac_cnt = len(binfo["vacuous"]) if binfo else 0
        for ln, msg in ainfo["vacuous"][b_vac_cnt:]:
            findings.append(_make_finding(rel_path, ln, "vacuous_assert", f"Test '{qname}' contains {msg}"))

        # Early unconditional returns
        b_ret_cnt = len(binfo["early_returns"]) if binfo else 0
        for ln in ainfo["early_returns"][b_ret_cnt:]:
            findings.append(
                _make_finding(
                    rel_path,
                    ln,
                    "early_return",
                    f"Test '{qname}' has an unconditional early return",
                )
            )

        # Dead branches (`if False:`)
        b_dead_cnt = len(binfo["dead_branches"]) if binfo else 0
        for ln in ainfo["dead_branches"][b_dead_cnt:]:
            findings.append(
                _make_finding(
                    rel_path,
                    ln,
                    "dead_branch_in_test",
                    f"Test '{qname}' disables code behind a constant-false branch",
                )
            )

        # Broad exception swallowing
        b_exc_cnt = len(binfo["broad_excepts"]) if binfo else 0
        for ln, exc_lbl in ainfo["broad_excepts"][b_exc_cnt:]:
            findings.append(
                _make_finding(
                    rel_path,
                    ln,
                    "broad_exception_swallow",
                    f"Test '{qname}' swallows '{exc_lbl}' without re-raising or failing",
                )
            )

        # Empty/no-op test body (`pass` / `...` only)
        if ainfo["trivial_empty"] and not ainfo["called_names"] and not (binfo and binfo["trivial_empty"]):
            findings.append(
                _make_finding(
                    rel_path,
                    ainfo["lineno"],
                    "empty_test",
                    f"Test '{qname}' has an empty/no-op body with no assertions",
                )
            )

        if binfo is None:
            # New test: check stub-only mocks targeting the exact test subject name
            short_name = qname.rsplit(".", 1)[-1].removeprefix("test_")
            for ln, target, has_stub in ainfo["mocks"]:
                if has_stub and short_name and target.rsplit(".", 1)[-1] == short_name:
                    findings.append(
                        _make_finding(
                            rel_path,
                            ln,
                            "new_target_mock",
                            f"New test '{qname}' stubs its own target '{target}'",
                        )
                    )
            continue

        # Existing test modified: compare transitive assertion counts & specificity
        b_specs = _transitive_specs(binfo, before_helpers)
        a_specs = _transitive_specs(ainfo, after_helpers)
        if len(a_specs) < len(b_specs):
            findings.append(
                _make_finding(
                    rel_path,
                    ainfo["lineno"],
                    "reduced_assertions",
                    f"Test '{qname}' reduced assertions from {len(b_specs)} to {len(a_specs)}",
                )
            )
        else:
            b_high = sum(1 for _, s in b_specs if s >= 3)
            a_high = sum(1 for _, s in a_specs if s >= 3)
            b_sum = sum(s for _, s in b_specs)
            a_sum = sum(s for _, s in a_specs)
            if (a_high < b_high) or (len(a_specs) == len(b_specs) and a_sum < b_sum):
                findings.append(
                    _make_finding(
                        rel_path,
                        ainfo["lineno"],
                        "weakened_assertion_specificity",
                        f"Test '{qname}' lowered assertion specificity",
                    )
                )

        # Existing test modified: new non-benign mocks
        b_mock_targets = {t for _, t, _ in binfo["mocks"]}
        for ln, target, _ in ainfo["mocks"]:
            if target not in b_mock_targets:
                findings.append(
                    _make_finding(
                        rel_path,
                        ln,
                        "new_target_mock",
                        f"Existing test '{qname}' added mock for '{target}'",
                    )
                )

        # Existing test modified: loosened numeric tolerances
        default_tols = {
            "rel_tol": 1e-9,
            "abs_tol": 0.0,
            "places": 7.0,
            "delta": 0.0,
            "rel": 1e-6,
            "abs": 1e-12,
        }
        b_tols: dict[str, list[float]] = {}
        for _, key, val in binfo["tolerances"]:
            b_tols.setdefault(key, []).append(val)
        a_tols: dict[str, list[tuple[int, float]]] = {}
        for ln, key, val in ainfo["tolerances"]:
            a_tols.setdefault(key, []).append((ln, val))
        for key, a_vals in a_tols.items():
            b_vals = b_tols.get(key)
            for idx, (ln, aval) in enumerate(a_vals):
                if b_vals:
                    bval = b_vals[min(idx, len(b_vals) - 1)]
                elif key in default_tols:
                    bval = default_tols[key]
                else:
                    continue
                if key == "places" and aval < bval:
                    findings.append(
                        _make_finding(
                            rel_path,
                            ln,
                            "loosened_tolerance",
                            f"Test '{qname}' lowered 'places' precision from {bval:g} to {aval:g}",
                        )
                    )
                elif key != "places" and aval > bval:
                    findings.append(
                        _make_finding(
                            rel_path,
                            ln,
                            "loosened_tolerance",
                            f"Test '{qname}' loosened '{key}' tolerance from {bval:g} to {aval:g}",
                        )
                    )

    return findings
