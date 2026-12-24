"""``yaml.safe_load`` whose failures never quote the text (PMSERV-266).

PyYAML reports a syntax error as a ``yaml.YAMLError``, whose text quotes the
offending line, so callers describe it by type and position only
(``lineage.error_summary``). But an explicit tag on a scalar that does not fit
it (``!!int``, ``!!float``, ``!!bool``, ``!!timestamp``) makes PyYAML's
constructor raise a plain ``ValueError``, ``KeyError`` or ``AttributeError``
whose message quotes the value, and that slips past every ``except
yaml.YAMLError``. :func:`safe_load` turns any such failure into
:class:`UnreadableValueError`, a ``YAMLError`` that names only the exception
type, raised ``from None`` so the original is never printed.

What it returns can also be sent: every string is valid Unicode
(:class:`_TextLoader`).
"""

from __future__ import annotations

import yaml


class UnreadableValueError(yaml.YAMLError):
    """A value PyYAML could not construct, described by exception type only."""

    def __init__(self, kind: str) -> None:
        super().__init__(
            f"a value could not be read ({kind}); check explicit tags such as !!int, "
            "!!float or !!bool"
        )


class _TextLoader(yaml.SafeLoader):
    """``yaml.SafeLoader`` whose strings can all be encoded as UTF-8.

    In double quotes ``\\ud83d`` is half of a surrogate pair. PyYAML keeps it as
    it is, and no tool response can carry it: one in the name of a project made
    pm_list fail for every project. Two halves become the character they stand
    for, a single one U+FFFD.
    """

    def scan_flow_scalar(self, style: str) -> yaml.ScalarToken:
        token = super().scan_flow_scalar(style)
        if not token.value.isascii():
            utf16 = token.value.encode("utf-16-le", "surrogatepass")
            token.value = utf16.decode("utf-16-le", "replace")
        return token


def safe_load(text: str) -> object:
    """``yaml.safe_load(text)``, raising only YAMLError subclasses.

    Strings that cannot be encoded as UTF-8 are repaired (:class:`_TextLoader`).

    Raises:
        yaml.YAMLError: The text is not valid YAML (the original error), or a
            value could not be constructed (:class:`UnreadableValueError`).
    """
    try:
        loader = _TextLoader(text)  # what yaml.safe_load does, with this loader
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()
    except yaml.YAMLError:
        raise
    except Exception as exc:  # noqa: BLE001 - every constructor failure, whatever its type
        raise UnreadableValueError(type(exc).__name__) from None


def compose(text: str) -> yaml.Node | None:
    """The document's nodes, each scalar with its text as written, or None when empty.

    For a file where the words matter more than YAML's types: ``safe_load``
    reads ``0120`` as 80 and ``yes`` as True, and keeps only the last of two
    equal keys.

    Raises:
        yaml.YAMLError: The text is not valid YAML.
    """
    try:
        return yaml.compose(text, Loader=_TextLoader)
    except yaml.YAMLError:
        raise
    except Exception as exc:  # noqa: BLE001 - e.g. RecursionError on deep nesting
        raise UnreadableValueError(type(exc).__name__) from None
