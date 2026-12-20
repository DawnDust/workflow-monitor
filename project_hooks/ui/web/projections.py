"""Pure projections used by the local Web Dashboard.

The functions in this module never read files or mutate workflow state.  They
only transform an existing Dashboard snapshot so the same rules can be tested
without a browser or WebView2 runtime.
"""

from __future__ import annotations


def web_snapshot(snapshot: dict, *, view: str | None = None) -> dict:
    """Return a shallow copy for the requested 4-page Dashboard view without altering input."""
    return dict(snapshot)
