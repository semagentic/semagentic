"""Error types, mirroring the original ``Error`` enum's variants that
matter for the core engine."""

from __future__ import annotations


class EigenError(Exception):
    """Base error."""


class ConfigError(EigenError):
    """Bad or missing configuration."""


class ProviderError(EigenError):
    """A provider (LLM backend) failed — network, auth, or bad response."""


class ToolError(EigenError):
    """A tool failed to execute. The message is surfaced back to the model
    as an ``is_error`` tool_result so it can recover."""


class SandboxError(EigenError):
    """A file path escaped the working-directory sandbox."""


class SecretStoreError(EigenError):
    """Raised when the OS keychain cannot be accessed."""
