"""custom_check handler registry.

Resolution: a rule whose validation_logic carries type: detection or
a custom_check name is dispatched to its handler here; every other
rule is operator-expressible and never needs a handler. Adding a
new mechanism means: a new module with the handler (and its mixin,
when the engine must expose the method), a register entry below,
and the schema enum in schema/rule.schema.json - nothing inside the
execution path changes.
"""

from .clone_max import handle_clone_max
from .detection import handle_detection
from .hadr import handle_hadr

CUSTOM_CHECK_HANDLERS = {
    "detection": handle_detection,
    "clone_max_validation": handle_clone_max,
    "hadr_hooks_validation": handle_hadr,
}


def resolve_handler(validation_logic):
    """The handler for a rule's validation_logic, or None when the
    rule is operator-expressible (expectations only)."""
    if validation_logic.get("type") == "detection":
        return CUSTOM_CHECK_HANDLERS["detection"]
    return CUSTOM_CHECK_HANDLERS.get(validation_logic.get("custom_check"))


def register_handler(name, handler):
    """Extension seam: register a custom_check by name."""
    CUSTOM_CHECK_HANDLERS[name] = handler
