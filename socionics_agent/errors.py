"""Errors shared by public package boundaries."""


class ValidationError(ValueError):
    """Raised when a serialized or model-produced object violates its contract."""


class DataValidationError(ValidationError):
    """Raised for invalid or unsafe dataset records."""


class SchemaError(ValidationError):
    """Raised when an adapter response cannot be parsed safely."""


class LeakageError(DataValidationError):
    """Raised when a visible case contains hidden metadata."""


class FactGateError(ValidationError):
    """Raised when inference receives data that has not crossed the fact gate."""
