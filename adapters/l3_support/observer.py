"""Fail-closed provider coverage assessment."""

from .evidence import Blocked

PREDICATE = ("A mandatory zero-provider assertion passes only when the full case window has complete, "
             "attributable coverage of harness and descendant provider attempts and ingress across enabled "
             "transports, and the attributable ingress count is zero. If completeness, attribution, or "
             "observer integrity cannot be established, the assertion is BLOCKED. Endpoint-only counts "
             "may be reported as diagnostics and cannot satisfy that assertion.")


def require_zero():
    raise Blocked("descendant_observer_unavailable")
