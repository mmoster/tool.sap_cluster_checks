"""Rule expectation operators (extracted from rules/engine.py).

Pure evaluation of a single validation_logic expectation against parsed
check data. This module owns the operator semantics - the engine
delegates here - so operators can be tested and validated without a
RulesEngine instance.

Supported operators:

- ``info_if_exists``: always passes; shows pass_message when the key
  exists (informational)
- ``in_if_exists``: like ``in``, but silently passes when the key is
  absent
- ``gt_if_exists``: like ``gt``, but passes when the key could not be
  parsed (for live-only probes that must not fail offline replays)
- ``exists``: passes when the key has a non-None value (or, with
  ``value: false``, when it does not)
- ``not_exists``: passes when the key is absent
- ``eq`` / ``ne``: equality / inequality against ``value``
- ``in`` / ``not_in``: membership in a ``value`` list (falls back to
  equality when ``value`` is not a list)
- ``contains``: ``value`` is a substring of the parsed value
- ``regex``: ``value`` matches the parsed value (re.search)
- ``gt`` / ``lt``: numeric comparison; fails closed on non-numeric input

Messages support ``${key}`` template variables substituted from the
parsed data.
"""

from __future__ import annotations

import re
from typing import Any, Optional, Tuple


def _member(actual, expected) -> bool:
    """Membership compare: list value means membership, anything else
    equality (the 'in'/'not_in' semantics, M1.11: three inline copies
    had to stay in sync by hand)."""
    return actual in expected if isinstance(expected, list) else actual == expected


def _num_cmp(actual, expected, op) -> bool:
    """Numeric compare that fails closed: unparseable values fail the
    expectation instead of raising (gt/lt/gt_if_exists semantics)."""
    try:
        a, e = float(actual), float(expected)
    except (TypeError, ValueError):
        return False
    return a > e if op == ">" else a < e


def evaluate_expectation(parsed: dict, expectation: dict) -> Tuple[bool, str, Optional[str]]:
    """Evaluate a single expectation against parsed data.

    Returns: ``(passed, fail_message, pass_message)``

    Special operators:
    - info_if_exists: Always passes, but shows pass_message if key
      exists (informational)
    """
    key = expectation.get("key")
    operator = expectation.get("operator")
    expected = expectation.get("value")
    message = expectation.get("message", f"Check failed for {key}")
    pass_message = expectation.get("pass_message")  # Optional message shown when expectation passes

    actual = parsed.get(key)

    # R-4 (re-review 2026-12-17): a pattern that RAISED (invalid regex,
    # for example) leaves parsed[key] = None plus a {key}_error companion.
    # Absence-shaped operators (not_exists, ne, not_in, ...) would pass
    # vacuously on the None - fail closed instead: the check could not
    # validate anything about this key. Missing data has NO _error
    # companion and keeps its normal operator semantics.
    parse_error = parsed.get(f"{key}_error")
    if parse_error:
        return False, f"Could not parse '{key}': {parse_error}", None

    # Support template variables: ${key} is replaced with parsed[key]
    def replace_var(match: Any) -> str:
        var_name = match.group(1)
        val = parsed.get(var_name)
        if val is None:
            return ""
        return str(val)

    if message and "${" in message:
        message = re.sub(r"\$\{(\w+)\}", replace_var, message)
    if pass_message and "${" in pass_message:
        pass_message = re.sub(r"\$\{(\w+)\}", replace_var, pass_message)

    # Handle info_if_exists: always passes, shows message if key exists
    if operator == "info_if_exists":
        if actual is not None and pass_message:
            return True, message, pass_message
        return True, message, None

    # in_if_exists: like 'in', but silently passes when key is absent
    if operator == "in_if_exists":
        if actual is None:
            return True, message, None
        passed = _member(actual, expected)
        return passed, message, pass_message if passed else None

    # gt_if_exists: like 'gt', but passes when the key could not be
    # parsed. For probes that are only emitted by the live command
    # (e.g. pacemaker_age from CHK_CLUSTER_READY), an offline replay
    # must not fail the check for data it can never have
    if operator == "gt_if_exists":
        if actual is None:
            return True, message, None
        passed = _num_cmp(actual, expected, ">")
        return passed, message, pass_message if passed else None

    if operator == "exists":
        # 'exists' checks if the key has a non-None value
        # If value is specified as False, check that key does NOT exist
        if expected is False:
            passed = actual is None
        else:
            # Default: pass if actual exists (is not None)
            passed = actual is not None
    elif operator == "not_exists":
        passed = actual is None
    elif operator == "eq":
        passed = actual == expected
    elif operator == "ne":
        passed = actual != expected
    elif operator == "in":
        passed = _member(actual, expected)
    elif operator == "not_in":
        passed = not _member(actual, expected)
    elif operator == "contains":
        # M5: the schema permits a scalar value here; that must fail
        # the expectation visibly, not raise TypeError in the worker
        if not isinstance(expected, str):
            passed = False
        else:
            passed = expected in actual if actual is not None else False
    elif operator == "regex":
        if not isinstance(expected, str):
            passed = False
        else:
            # R-12 (re-review 2026-12-17): an invalid regex in the rule
            # value raised re.error in the worker thread - fail the
            # expectation visibly instead (fail-closed like every other
            # malformed input)
            try:
                passed = bool(re.search(expected, actual)) if actual is not None else False
            except re.error:
                passed = False
                message = f"Invalid regex in rule value: {expected}"
    elif operator == "gt":
        passed = _num_cmp(actual, expected, ">")
    elif operator == "lt":
        passed = _num_cmp(actual, expected, "<")
    else:
        passed = False
        message = f"Unknown operator: {operator}"

    return passed, message, pass_message if passed else None


SUPPORTED_OPERATORS = frozenset(
    {
        "info_if_exists",
        "in_if_exists",
        "gt_if_exists",
        "exists",
        "not_exists",
        "eq",
        "ne",
        "in",
        "not_in",
        "contains",
        "regex",
        "gt",
        "lt",
    }
)
