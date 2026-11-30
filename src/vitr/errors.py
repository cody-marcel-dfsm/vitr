"""Errors and exit codes shared by every command."""

EXIT_APPROVED = 0
EXIT_REJECTED = 1
EXIT_INCOMPLETE = 2
EXIT_ERROR = 3
EXIT_POLICY = 4


class VitrError(Exception):
    """A step could not run. Reported as ERROR with exit code 3."""


class ConfigError(VitrError):
    """`vitr.toml` or a file it names is missing or invalid."""


class PolicyError(VitrError):
    """The project's determinism policy does not allow the step in this context."""


class EngineError(VitrError):
    """The reviewer process failed or returned an unusable answer."""


class EngineTimeout(VitrError):
    """The reviewer process exceeded its budget. Reported as INCOMPLETE."""


class InvalidAnswer(VitrError):
    """A reviewer's answer does not match its step schema. The run stays open for a corrected answer."""
