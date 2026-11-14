"""Domain exceptions presented cleanly by the CLI."""


class FireflyError(Exception):
    """Base class for expected Firefly errors."""


class TraceValidationError(FireflyError):
    """Raised when an input trace is malformed or inconsistent."""


class StorageError(FireflyError):
    """Raised when local trace storage cannot be accessed."""
