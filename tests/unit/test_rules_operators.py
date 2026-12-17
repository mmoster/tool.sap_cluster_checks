"""Tests for RulesEngine._evaluate_expectation()."""

from sap_cluster_checks.rules.engine import RulesEngine

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.operators"


def _evaluate(parsed, expectation):
    """Helper: call _evaluate_expectation on a fresh engine."""
    engine = RulesEngine()
    return engine._evaluate_expectation(parsed, expectation)


class TestExistsOperator:
    def test_value_present_passes(self):
        passed, msg, pass_msg = _evaluate({"key": "value"}, {"key": "key", "operator": "exists"})
        assert passed is True

    def test_value_none_fails(self):
        passed, msg, pass_msg = _evaluate({"key": None}, {"key": "key", "operator": "exists"})
        assert passed is False

    def test_key_missing_fails(self):
        passed, msg, pass_msg = _evaluate({}, {"key": "key", "operator": "exists"})
        assert passed is False

    def test_expected_false_inverts_value_present(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "value"}, {"key": "key", "operator": "exists", "value": False}
        )
        assert passed is False

    def test_expected_false_inverts_value_none(self):
        passed, msg, pass_msg = _evaluate(
            {"key": None}, {"key": "key", "operator": "exists", "value": False}
        )
        assert passed is True

    def test_empty_string_counts_as_exists(self):
        passed, msg, pass_msg = _evaluate({"key": ""}, {"key": "key", "operator": "exists"})
        assert passed is True

    def test_zero_counts_as_exists(self):
        passed, msg, pass_msg = _evaluate({"key": 0}, {"key": "key", "operator": "exists"})
        assert passed is True


class TestNotExistsOperator:
    def test_value_none_passes(self):
        passed, msg, pass_msg = _evaluate({"key": None}, {"key": "key", "operator": "not_exists"})
        assert passed is True

    def test_key_missing_passes(self):
        passed, msg, pass_msg = _evaluate({}, {"key": "key", "operator": "not_exists"})
        assert passed is True

    def test_value_present_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "value"}, {"key": "key", "operator": "not_exists"}
        )
        assert passed is False


class TestParseErrorFailsClosed:
    """R-4 (re-review 2026-12-17): a search pattern that raised (invalid
    regex) leaves parsed[key] = None plus a {key}_error companion. The
    absence-shaped operators used to evaluate the None and PASS
    vacuously - fail closed instead: the check could not validate
    anything about this key. Missing data (no _error companion) keeps
    its normal operator semantics."""

    def test_not_exists_on_errored_key_fails(self):
        passed, msg, _ = _evaluate(
            {"key": None, "key_error": "invalid regex"},
            {"key": "key", "operator": "not_exists"},
        )
        assert passed is False
        assert "Could not parse 'key'" in msg
        assert "invalid regex" in msg

    def test_ne_on_errored_key_fails(self):
        passed, msg, _ = _evaluate(
            {"key": None, "key_error": "boom"},
            {"key": "key", "operator": "ne", "value": "x"},
        )
        assert passed is False

    def test_not_in_on_errored_key_fails(self):
        passed, msg, _ = _evaluate(
            {"key": None, "key_error": "boom"},
            {"key": "key", "operator": "not_in", "value": ["x"]},
        )
        assert passed is False

    def test_exists_false_on_errored_key_fails(self):
        passed, msg, _ = _evaluate(
            {"key": None, "key_error": "boom"},
            {"key": "key", "operator": "exists", "value": False},
        )
        assert passed is False

    def test_missing_data_without_error_keeps_semantics(self):
        passed, _, _ = _evaluate({"key": None}, {"key": "key", "operator": "not_exists"})
        assert passed is True, "a plain absent key still passes not_exists"


class TestEqOperator:
    def test_string_equality(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "hello"}, {"key": "key", "operator": "eq", "value": "hello"}
        )
        assert passed is True

    def test_string_inequality(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "hello"}, {"key": "key", "operator": "eq", "value": "world"}
        )
        assert passed is False

    def test_int_equality(self):
        passed, msg, pass_msg = _evaluate(
            {"key": 42}, {"key": "key", "operator": "eq", "value": 42}
        )
        assert passed is True

    def test_none_vs_value(self):
        passed, msg, pass_msg = _evaluate(
            {"key": None}, {"key": "key", "operator": "eq", "value": "hello"}
        )
        assert passed is False


class TestEqEdgeCases:
    def test_string_vs_int_no_coercion(self):
        """Engine uses strict comparison - no type coercion between str and int."""
        passed, msg, pass_msg = _evaluate(
            {"key": "42"}, {"key": "key", "operator": "eq", "value": 42}
        )
        assert passed is False

    def test_int_vs_int_equality(self):
        passed, msg, pass_msg = _evaluate(
            {"key": 42}, {"key": "key", "operator": "eq", "value": 42}
        )
        assert passed is True

    def test_missing_key_vs_value(self):
        passed, msg, pass_msg = _evaluate({}, {"key": "key", "operator": "eq", "value": "hello"})
        assert passed is False


class TestNeOperator:
    def test_different_values_passes(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "hello"}, {"key": "key", "operator": "ne", "value": "world"}
        )
        assert passed is True

    def test_same_values_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "hello"}, {"key": "key", "operator": "ne", "value": "hello"}
        )
        assert passed is False


class TestInOperator:
    def test_value_in_list(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "b"}, {"key": "key", "operator": "in", "value": ["a", "b", "c"]}
        )
        assert passed is True

    def test_value_not_in_list(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "d"}, {"key": "key", "operator": "in", "value": ["a", "b", "c"]}
        )
        assert passed is False

    def test_single_value_fallback(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "hello"}, {"key": "key", "operator": "in", "value": "hello"}
        )
        assert passed is True


class TestNotInOperator:
    def test_value_not_in_list(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "d"}, {"key": "key", "operator": "not_in", "value": ["a", "b", "c"]}
        )
        assert passed is True

    def test_value_in_list(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "b"}, {"key": "key", "operator": "not_in", "value": ["a", "b", "c"]}
        )
        assert passed is False

    def test_single_value_fallback(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "other"}, {"key": "key", "operator": "not_in", "value": "hello"}
        )
        assert passed is True


class TestInEdgeCases:
    def test_in_empty_list(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "a"}, {"key": "key", "operator": "in", "value": []}
        )
        assert passed is False

    def test_not_in_empty_list(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "a"}, {"key": "key", "operator": "not_in", "value": []}
        )
        assert passed is True


class TestContainsOperator:
    def test_substring_match(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "hello world"},
            {"key": "key", "operator": "contains", "value": "world"},
        )
        assert passed is True

    def test_no_substring_match(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "hello"}, {"key": "key", "operator": "contains", "value": "world"}
        )
        assert passed is False

    def test_none_value_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": None}, {"key": "key", "operator": "contains", "value": "hello"}
        )
        assert passed is False


class TestRegexOperator:
    def test_pattern_match(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "version-1.2.3"},
            {"key": "key", "operator": "regex", "value": r"\d+\.\d+\.\d+"},
        )
        assert passed is True

    def test_no_match(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "no-version"},
            {"key": "key", "operator": "regex", "value": r"^\d+$"},
        )
        assert passed is False

    def test_none_value_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": None}, {"key": "key", "operator": "regex", "value": r".*"}
        )
        assert passed is False


class TestGtLtOperators:
    def test_gt_passes(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "10"}, {"key": "key", "operator": "gt", "value": "5"}
        )
        assert passed is True

    def test_gt_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "3"}, {"key": "key", "operator": "gt", "value": "5"}
        )
        assert passed is False

    def test_lt_passes(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "3"}, {"key": "key", "operator": "lt", "value": "5"}
        )
        assert passed is True

    def test_lt_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "10"}, {"key": "key", "operator": "lt", "value": "5"}
        )
        assert passed is False

    def test_gt_non_numeric_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "abc"}, {"key": "key", "operator": "gt", "value": "5"}
        )
        assert passed is False

    def test_lt_non_numeric_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "abc"}, {"key": "key", "operator": "lt", "value": "5"}
        )
        assert passed is False


class TestGtLtBoundary:
    def test_gt_equal_values_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "5"}, {"key": "key", "operator": "gt", "value": "5"}
        )
        assert passed is False

    def test_lt_equal_values_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "5"}, {"key": "key", "operator": "lt", "value": "5"}
        )
        assert passed is False

    def test_gt_none_value_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": None}, {"key": "key", "operator": "gt", "value": "5"}
        )
        assert passed is False

    def test_lt_none_value_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"key": None}, {"key": "key", "operator": "lt", "value": "5"}
        )
        assert passed is False


class TestInfoIfExistsOperator:
    def test_always_passes_with_value(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "value"},
            {
                "key": "key",
                "operator": "info_if_exists",
                "pass_message": "Found: ${key}",
            },
        )
        assert passed is True
        assert pass_msg == "Found: value"

    def test_always_passes_without_value(self):
        passed, msg, pass_msg = _evaluate(
            {"key": None},
            {"key": "key", "operator": "info_if_exists", "pass_message": "Info"},
        )
        assert passed is True
        assert pass_msg is None

    def test_always_passes_no_pass_message(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "value"}, {"key": "key", "operator": "info_if_exists"}
        )
        assert passed is True
        assert pass_msg is None


class TestInIfExistsOperator:
    def test_value_in_list_passes(self):
        passed, msg, pass_msg = _evaluate(
            {"status": "ok"},
            {"key": "status", "operator": "in_if_exists", "value": ["ok"]},
        )
        assert passed is True

    def test_value_not_in_list_fails(self):
        passed, msg, pass_msg = _evaluate(
            {"status": "error"},
            {"key": "status", "operator": "in_if_exists", "value": ["ok"]},
        )
        assert passed is False

    def test_key_absent_passes_silently(self):
        passed, msg, pass_msg = _evaluate(
            {},
            {
                "key": "status",
                "operator": "in_if_exists",
                "value": ["ok"],
                "pass_message": "ok",
            },
        )
        assert passed is True
        assert pass_msg is None

    def test_key_none_passes_silently(self):
        passed, msg, pass_msg = _evaluate(
            {"status": None},
            {"key": "status", "operator": "in_if_exists", "value": ["ok"]},
        )
        assert passed is True

    def test_single_value_fallback(self):
        passed, msg, pass_msg = _evaluate(
            {"status": "ok"},
            {"key": "status", "operator": "in_if_exists", "value": "ok"},
        )
        assert passed is True


class TestTemplateVariableSubstitution:
    def test_single_variable(self):
        parsed = {"name": "hello", "version": "1.0"}
        passed, msg, pass_msg = _evaluate(
            parsed,
            {
                "key": "name",
                "operator": "exists",
                "pass_message": "Name is ${name}",
            },
        )
        assert pass_msg == "Name is hello"

    def test_multiple_variables(self):
        parsed = {"name": "test", "version": "2.0"}
        passed, msg, pass_msg = _evaluate(
            parsed,
            {
                "key": "name",
                "operator": "exists",
                "pass_message": "${name} v${version}",
            },
        )
        assert pass_msg == "test v2.0"

    def test_missing_variable_replaced_with_empty(self):
        parsed = {"name": "test"}
        passed, msg, pass_msg = _evaluate(
            parsed,
            {
                "key": "name",
                "operator": "exists",
                "pass_message": "${name} - ${missing}",
            },
        )
        assert pass_msg == "test - "


class TestUnknownOperator:
    def test_unknown_operator_returns_false(self):
        passed, msg, pass_msg = _evaluate(
            {"key": "value"},
            {"key": "key", "operator": "unknown_op", "value": "x"},
        )
        assert passed is False
        assert "Unknown operator" in msg


class TestCustomMessage:
    def test_custom_fail_message(self):
        passed, msg, pass_msg = _evaluate(
            {"key": None},
            {"key": "key", "operator": "exists", "message": "Key is required!"},
        )
        assert msg == "Key is required!"

    def test_default_fail_message(self):
        passed, msg, pass_msg = _evaluate({"key": None}, {"key": "mykey", "operator": "exists"})
        assert "mykey" in msg


class TestFailMessageTemplateSubstitution:
    """Bug #17: fail messages should also resolve ${variable} templates."""

    def test_fail_message_substitutes_variable(self):
        parsed = {"status": "error"}
        passed, msg, pass_msg = _evaluate(
            parsed,
            {
                "key": "status",
                "operator": "in",
                "value": ["ok"],
                "message": "Status is ${status}",
            },
        )
        assert passed is False
        assert msg == "Status is error"

    def test_fail_message_multiple_variables(self):
        parsed = {"status": "error", "node": "node1"}
        passed, msg, pass_msg = _evaluate(
            parsed,
            {
                "key": "status",
                "operator": "in",
                "value": ["ok"],
                "message": "${node}: status ${status}",
            },
        )
        assert passed is False
        assert msg == "node1: status error"

    def test_fail_message_missing_variable_replaced_with_empty(self):
        parsed = {"status": "error"}
        passed, msg, pass_msg = _evaluate(
            parsed,
            {
                "key": "status",
                "operator": "in",
                "value": ["ok"],
                "message": "Status ${status} on ${unknown}",
            },
        )
        assert msg == "Status error on "

    def test_fail_message_without_template_unchanged(self):
        parsed = {"key": None}
        passed, msg, pass_msg = _evaluate(
            parsed,
            {"key": "key", "operator": "exists", "message": "No templates here"},
        )
        assert msg == "No templates here"


class TestGtIfExistsOperator:
    """gt_if_exists (review round 2, C6): live-only probes like
    pacemaker_age are absent from every offline replay - the check must
    pass, not fail closed."""

    def test_value_above_threshold_passes(self):
        passed, _msg, pass_msg = _evaluate(
            {"age": "900"},
            {"key": "age", "operator": "gt_if_exists", "value": "300"},
        )
        assert passed is True
        assert pass_msg is None

    def test_value_below_threshold_fails(self):
        passed, msg, _pass_msg = _evaluate(
            {"age": "120"},
            {"key": "age", "operator": "gt_if_exists", "value": "300", "message": "too young"},
        )
        assert passed is False
        assert msg == "too young"

    def test_key_absent_passes(self):
        passed, _msg, pass_msg = _evaluate(
            {},
            {"key": "age", "operator": "gt_if_exists", "value": "300"},
        )
        assert passed is True
        assert pass_msg is None

    def test_none_value_passes(self):
        passed, _msg, _pass_msg = _evaluate(
            {"age": None},
            {"key": "age", "operator": "gt_if_exists", "value": "300"},
        )
        assert passed is True

    def test_non_numeric_present_value_still_fails(self):
        passed, _msg, _pass_msg = _evaluate(
            {"age": "garbage"},
            {"key": "age", "operator": "gt_if_exists", "value": "300"},
        )
        assert passed is False

    def test_gt_operator_still_fails_closed_on_none(self):
        """Plain gt keeps its strict semantics - only the *_if_exists
        variant skips absent keys."""
        passed, _msg, _pass_msg = _evaluate(
            {"age": None},
            {"key": "age", "operator": "gt", "value": "300"},
        )
        assert passed is False


class TestFailureSeverityAggregation:
    """C9 (Review Round 2): the severity of a FAILED check is the highest
    severity among the FAILED expectations - not the rule's own severity
    as an implicit floor. CHK_NODE_STATUS is CRITICAL overall, but its
    standby expectation explicitly declares WARNING: a standby-only
    failure must report WARNING, or the per-expectation severity config
    is dead."""

    def test_standby_only_failure_reports_warning_not_critical(self, monkeypatch):
        import contextlib
        import io

        from sap_cluster_checks.rules.engine import CheckStatus, RulesEngine, Severity

        with contextlib.redirect_stdout(io.StringIO()):
            engine = RulesEngine()
            engine.load_rules()
        rule = next(r for r in engine.rules if r.check_id == "CHK_NODE_STATUS")

        monkeypatch.setattr(
            engine,
            "_check_command_available",
            lambda *args, **kwargs: (True, "OK", []),
        )
        monkeypatch.setattr(
            engine,
            "_execute_command",
            lambda cmd, node, method, user=None: (
                True,
                "* Online: [ node1 node2 ]\n* Standby: [ node2 ]\nSTANDBY_NODE_LIST=node2\n",
            ),
        )

        result = engine._run_check_on_node(rule, "node1", method="ssh")

        assert result.status == CheckStatus.FAILED, (
            "standby_nodes not_exists fails, so the check FAILS"
        )
        assert result.severity == Severity.WARNING, (
            "only the WARNING-declared standby expectation failed - the "
            "CRITICAL rule severity must not act as a floor (the failed "
            "expectations' highest severity defines the report)"
        )

    def test_critical_expectation_failure_still_critical(self, monkeypatch):
        import contextlib
        import io

        from sap_cluster_checks.rules.engine import CheckStatus, RulesEngine, Severity

        with contextlib.redirect_stdout(io.StringIO()):
            engine = RulesEngine()
            engine.load_rules()
        rule = next(r for r in engine.rules if r.check_id == "CHK_NODE_STATUS")

        monkeypatch.setattr(
            engine,
            "_check_command_available",
            lambda *args, **kwargs: (True, "OK", []),
        )
        # Offline nodes: the offline_nodes expectation (no own severity,
        # inherits the CRITICAL rule default) fails
        monkeypatch.setattr(
            engine,
            "_execute_command",
            lambda cmd, node, method, user=None: (
                True,
                "* Online: [ node1 ]\n* Offline: [ node2 ]\n",
            ),
        )

        result = engine._run_check_on_node(rule, "node1", method="ssh")
        assert result.status == CheckStatus.FAILED
        assert result.severity == Severity.CRITICAL, (
            "an expectation without its own severity inherits the rule's "
            "CRITICAL and still reports CRITICAL"
        )


class TestR12InvalidRegexFailsClosed:
    def test_invalid_regex_value_fails_visibly(self):
        """R-12: an invalid regex in the rule value raised re.error in
        the worker - it fails the expectation with a named reason now."""
        passed, msg, _ = _evaluate(
            {"key": "x"}, {"key": "key", "operator": "regex", "value": "[invalid"}
        )
        assert passed is False
        assert "Invalid regex" in msg

    def test_valid_regex_unchanged(self):
        passed, _, _ = _evaluate(
            {"key": "active"}, {"key": "key", "operator": "regex", "value": "act.*"}
        )
        assert passed is True
