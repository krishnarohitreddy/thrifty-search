"""
Text that can always be written out.

Pages and JSON can carry half of a surrogate pair. Python holds it happily, but
it cannot be encoded as UTF-8, and one reaching the MCP transport ends the
server.
"""

from __future__ import annotations

from typing import Any


def clean(value: Any) -> Any:
    """`value` with every string in it, keys included, safe to encode."""
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode(
            "utf-16", "replace")
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value
