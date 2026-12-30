"""``Deliverable()``: a WTForms validator (plain WTForms or Flask-WTF) that refuses addresses that cannot receive email.

Needs WTForms (``pip install "email-validation-flask[wtforms]"``) and an app with ``EmailValidation``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from wtforms.csrf.core import CSRFTokenField
from wtforms.validators import StopValidation, ValidationError

from ._core import EmailCheck, is_address, message_map, on_remove, stop_list
from .extension import checker_for


class Deliverable:
    """Refuses the field when our API gives a stopped status (default: the app's, ``invalid`` and ``disposable``).

    >>> email = EmailField("Email", validators=[DataRequired(), Deliverable()])

    Put it last in the field's list: it sends nothing when an earlier validator of the field already refused the
    value, when the form's CSRF token is missing or wrong (Flask-WTF, or WTForms' own CSRF), when the field is empty
    (``DataRequired`` or ``Optional`` decides that) or when the value is not shaped like an address (refused with
    ``messages["not_an_address"]``). A check that cannot be made passes (fail open) or,
    with the app's ``fail_open=False``, refuses with ``messages["unavailable"]``. After validation the field's
    ``email_check`` holds the ``EmailCheck`` (or ``None`` when nothing was checked). ``stop_statuses``,
    ``messages`` and ``stop_on_remove`` replace the app's for this field.
    """

    def __init__(
        self,
        stop_statuses: Iterable[str] | None = None,
        messages: Mapping[str, str] | None = None,
        stop_on_remove: bool | None = None,
    ) -> None:
        self.stop_statuses = stop_list(stop_statuses)
        self.stop_on_remove = on_remove(stop_on_remove)
        self.messages = message_map(messages)

    def __repr__(self) -> str:
        stops = None if self.stop_statuses is None else list(self.stop_statuses)
        removes = "" if self.stop_on_remove is None else f", stop_on_remove={self.stop_on_remove}"
        return f"Deliverable(stop_statuses={stops!r}{removes})"

    def __call__(self, form: Any, field: Any) -> None:
        field.email_check = None
        if field.errors:
            return  # an earlier validator of this field refused the value: nothing is sent
        value = field.data
        if value is None or (isinstance(value, str) and not value.strip()):
            return  # empty: the field's DataRequired / Optional decides
        if not _csrf_ok(form):
            return  # a forged or tokenless post costs no check; the CSRF field refuses the form itself
        checker = checker_for()
        messages = {**checker.messages, **self.messages}
        if not isinstance(value, str) or not is_address(value.strip()):
            raise ValidationError(messages["not_an_address"])
        outcome: EmailCheck = checker.decide(value.strip(), self.stop_statuses, self.stop_on_remove)
        field.email_check = outcome
        if not outcome.stopped:
            return
        if outcome.checked:
            raise ValidationError(messages[str(outcome.status)])
        raise ValidationError(messages["unavailable"])


def _csrf_ok(form: Any) -> bool:
    """True unless the form has a CSRF field whose token does not validate. WTForms validates that field after the
    declared ones, so without this a post with no token would still be checked (and charged)."""
    fields = getattr(form, "_fields", None)
    if not isinstance(fields, Mapping):
        return True
    for field in fields.values():
        if isinstance(field, CSRFTokenField):
            try:
                field.pre_validate(form)
            except (ValidationError, StopValidation):
                return False
    return True
