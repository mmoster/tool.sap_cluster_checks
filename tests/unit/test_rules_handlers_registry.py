"""rules/handlers/__init__.py: the custom_check handler registry."""

from sap_cluster_checks.rules import handlers

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.handlers"


def test_detection_type_resolves_to_detection_handler():
    assert handlers.resolve_handler({"type": "detection"}) is handlers.handle_detection


def test_custom_check_names_resolve():
    assert (
        handlers.resolve_handler({"custom_check": "clone_max_validation"})
        is handlers.handle_clone_max
    )
    assert (
        handlers.resolve_handler({"custom_check": "hadr_hooks_validation"}) is handlers.handle_hadr
    )


def test_operator_rule_has_no_handler():
    assert handlers.resolve_handler({"expectations": []}) is None
    assert handlers.resolve_handler({"custom_check": "unknown"}) is None


def test_register_handler_extends_the_registry(monkeypatch):
    monkeypatch.setattr(handlers, "CUSTOM_CHECK_HANDLERS", dict(handlers.CUSTOM_CHECK_HANDLERS))
    sentinel = object()
    handlers.register_handler("my_check", sentinel)
    assert handlers.resolve_handler({"custom_check": "my_check"}) is sentinel
