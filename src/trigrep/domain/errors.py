"""Domain exception hierarchy.

Every error trigrep raises on purpose derives from ``TrigrepError`` so the CLI can
map it to exit code 2 with one message, the way ripgrep reports its own errors.
"""


class TrigrepError(Exception):
    """Base class for every error trigrep raises deliberately."""


class UsageError(TrigrepError):
    """The command line asked for something trigrep refuses (section 2.2)."""


class SnapshotError(TrigrepError):
    """The commit cannot be read or exported."""


class IndexOverflowError(TrigrepError):
    """A value does not fit the on-disk field it must be stored in."""


class CorruptIndexError(TrigrepError):
    """The index files fail a structural check."""


class IncompatibleIndexError(TrigrepError):
    """The index was built with a format or parameters this reader does not accept."""


class StaleIndexError(TrigrepError):
    """A candidate file no longer matches what the index recorded."""


class TrustError(TrigrepError):
    """Trusted verification against a seal record failed."""


class EnginePinError(TrigrepError):
    """The ripgrep executable is not the pinned one."""
