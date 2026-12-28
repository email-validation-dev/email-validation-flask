"""email-validation.org for Flask: refuse sign-ups with addresses that cannot receive email.

>>> from email_validation_flask import EmailValidation, check_email
>>> from email_validation_flask.forms import Deliverable   # WTForms (the "wtforms" extra)

Docs: https://email-validation.org/docs/
"""

from typing import Any

from ._core import (
    DEFAULT_STOP_STATUSES,
    MESSAGES,
    USER_AGENT,
    EmailCheck,
    EmailRefused,
    EmailUnavailable,
    NotChecked,
)
from ._version import __version__
from .extension import CONFIG_KEYS, EmailValidation, check_email

__all__ = [
    "CONFIG_KEYS",
    "DEFAULT_STOP_STATUSES",
    "MESSAGES",
    "USER_AGENT",
    "EmailCheck",
    "EmailRefused",
    "EmailUnavailable",
    "EmailValidation",
    "NotChecked",
    "__version__",
    "check_email",
]


def __getattr__(name: str) -> Any:
    # Deliverable needs WTForms (an optional extra): imported only when asked for
    if name == "Deliverable":
        try:
            from .forms import Deliverable
        except ModuleNotFoundError as error:
            raise ImportError(
                'email-validation: Deliverable needs WTForms: pip install "email-validation-flask[wtforms]"'
            ) from error

        return Deliverable
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
