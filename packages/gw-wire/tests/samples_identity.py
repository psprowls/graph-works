"""Contract-test inputs for `gw_wire.identity`."""

from __future__ import annotations

from collections.abc import Callable

from gw_wire import identity

IDENTITY: dict[str, tuple[Callable[[], object], ...]] = {
    "identity.version_payload": (lambda: identity.version_payload("gw-cli", "0.1.0"),),
}
