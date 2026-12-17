"""Parsers that turn tool output into the typed models in `fpga_mcp.models`."""

from __future__ import annotations

import functools
from collections.abc import Callable

from fpga_mcp.models import Diagnostic


def count_severity(diagnostics: list[Diagnostic], severity: str) -> int:
    return sum(1 for d in diagnostics if d.severity == severity)


def take(diagnostics: list[Diagnostic], limit: int) -> tuple[list[Diagnostic], bool]:
    """Keep the first `limit` diagnostics, errors before warnings."""
    ordered = sorted(diagnostics, key=lambda d: {"error": 0, "warning": 1}.get(d.severity, 2))
    return ordered[:limit], len(ordered) > limit


class MalformedDocumentError(ValueError):
    """A machine-readable tool output did not have the expected shape."""


def strict_document[**P, R](parser: Callable[P, R]) -> Callable[P, R]:
    """Make a JSON parser fail in exactly one way.

    The documents come from files in the workspace, which a job can overwrite,
    so a parser must not trust their shape. Any lookup that goes wrong on an
    unexpected shape surfaces as `MalformedDocumentError`, which callers handle by
    falling back to the text log.
    """

    @functools.wraps(parser)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return parser(*args, **kwargs)
        except MalformedDocumentError:
            raise
        except (KeyError, TypeError, AttributeError, IndexError, ValueError, OverflowError) as exc:
            raise MalformedDocumentError(
                f"unexpected document shape: {type(exc).__name__}"
            ) from exc

    return wrapped
