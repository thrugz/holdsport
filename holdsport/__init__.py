"""Python client and MCP server for Holdsport (holdsport.dk), the Danish team sports platform.

Holdsport has no public, documented API. This uses two surfaces a normal user login can reach:

- the JSON API at https://api.holdsport.dk/v1 (HTTP Basic, the same login as the app)
- the website at https://www.holdsport.dk, for declining activities, changing answers,
  reading the message center, and listing chat rooms

Both are undocumented and can change without notice. Every call raises HoldsportError on
anything unexpected, so a caller notices a change instead of failing silently.
"""

from .client import (
    DECLINE_REASONS,
    DECLINED,
    JOINED,
    Holdsport,
    HoldsportAuthError,
    HoldsportError,
    HoldsportNotFoundError,
    member_name,
)

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "DECLINED",
    "DECLINE_REASONS",
    "JOINED",
    "Holdsport",
    "HoldsportAuthError",
    "HoldsportError",
    "HoldsportNotFoundError",
    "member_name",
]
