"""``EmailValidation`` (the Flask extension: one client and rule set per app) and ``check_email`` for JSON routes."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from flask import Flask, current_app, has_app_context, has_request_context, request

from ._core import (
    DEFAULT_BASE_URL,
    DEFAULT_STOP_STATUSES,
    Checker,
    EmailCheck,
    EmailRefused,
    NotChecked,
    empty_endpoint,
    hidden,
    is_address,
    on_remove,
    stop_list,
)

#: ``app.extensions`` key of an app's ``Checker``.
EXTENSION_KEY = "email_validation"
#: The ``app.config`` keys this reads, by option. A key that is set (not ``None``) wins over the constructor's value.
CONFIG_KEYS: Mapping[str, str] = {
    "api_key": "EMAIL_VALIDATION_API_KEY",
    "base_url": "EMAIL_VALIDATION_BASE_URL",
    "stop_statuses": "EMAIL_VALIDATION_STOP_STATUSES",
    "stop_on_remove": "EMAIL_VALIDATION_STOP_ON_REMOVE",
    "fail_open": "EMAIL_VALIDATION_FAIL_OPEN",
    "check_timeout": "EMAIL_VALIDATION_CHECK_TIMEOUT",
    "timeout": "EMAIL_VALIDATION_TIMEOUT",
    "messages": "EMAIL_VALIDATION_MESSAGES",
}



class _Unset:
    def __repr__(self) -> str:
        return "<from the request>"


_UNSET: Any = _Unset()


class _NotAnObject:
    def __repr__(self) -> str:
        return "<a JSON body that is not an object>"


# a JSON body that is not an object (a list, a string, unparsable JSON): not an address, refused as malformed
_NOT_AN_OBJECT: Any = _NotAnObject()


class EmailValidation:
    """The email-validation.org check for Flask apps.

    >>> ev = EmailValidation(app)       # or ev = EmailValidation(); ev.init_app(app) in an app factory

    Each app gets its own client and rules, from these arguments overlaid by its ``app.config``
    (``EMAIL_VALIDATION_API_KEY``, ``_BASE_URL``, ``_STOP_STATUSES``, ``_STOP_ON_REMOVE``, ``_FAIL_OPEN``,
    ``_CHECK_TIMEOUT``, ``_TIMEOUT``, ``_MESSAGES``). ``api_key``: your key (default: the ``EV_API_KEY`` environment variable, read at
    the first check). ``base_url``: ``EV_BASE_URL``, else ``https://api.email-validation.org``; ``EU_BASE_URL`` for
    EU data residency (the same key works). Only our two origins (plain ``http://`` only to localhost); anything else
    raises here. ``stop_statuses``: the statuses that refuse (default ``invalid`` and ``disposable``).
    ``stop_on_remove``: ``True`` also refuses every result whose action is ``remove``, whatever its status, such as a
    known spam trap (default ``False``). ``fail_open``:
    a check that cannot be made lets the request go on (default) or, with ``False``, refuses it. ``check_timeout``:
    seconds our API may spend (5 to 15, default 5); ``timeout``: seconds this app waits (default ``check_timeout`` +
    3). ``messages``: replaces refusal sentences by verdict (see ``MESSAGES``). ``transport``: the SDK's synchronous
    transport (a proxy, or a test's stub). ``logger``: where the one-line warnings go.
    """

    def __init__(
        self,
        app: Flask | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        stop_statuses: Iterable[str] = DEFAULT_STOP_STATUSES,
        stop_on_remove: bool = False,
        fail_open: bool = True,
        check_timeout: int = 5,
        timeout: float | None = None,
        messages: Mapping[str, str] | None = None,
        transport: Any = None,
        logger: logging.Logger | None = None,
    ) -> None:
        key = hidden(api_key)
        del api_key
        self._options: dict[str, Any] = {
            "api_key": key,
            "base_url": base_url,
            "stop_statuses": stop_statuses,
            "stop_on_remove": stop_on_remove,
            "fail_open": fail_open,
            "check_timeout": check_timeout,
            "timeout": timeout,
            "messages": messages,
            "transport": transport,
            "logger": logger,
        }
        early = dict(self._options)
        if base_url is None and not os.environ.get("EV_BASE_URL", DEFAULT_BASE_URL).strip():
            # init_app refuses the empty variable, unless the app's config names the endpoint
            early["base_url"] = DEFAULT_BASE_URL
        Checker(**early)  # a mistake raises here, at import, never on a request
        if app is not None:
            self.init_app(app)

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    def init_app(self, app: Flask) -> None:
        """Gives ``app`` its client and rules: these arguments, then the app's ``EMAIL_VALIDATION_*`` config.

        A mistake in either raises a ``TypeError`` or ``ValueError`` here, at start-up. The client itself is built at
        the first check (in each worker process) and kept for every request after.
        """
        options = dict(self._options)
        for name, key in CONFIG_KEYS.items():
            if app.config.get(key) is not None:
                options[name] = hidden(app.config[key]) if name == "api_key" else app.config[key]
        url = app.config.get(CONFIG_KEYS["base_url"])
        if isinstance(url, str) and not url.strip():
            raise empty_endpoint(CONFIG_KEYS["base_url"])
        app.extensions[EXTENSION_KEY] = Checker(**options)

    def checker(self, app: Flask | None = None) -> Checker:
        """The app's ``Checker`` (default: the current app)."""
        return checker_for(app)

    def close(self, app: Flask | None = None) -> None:
        """Closes the app's client (its connections), e.g. at the end of a script or a test. The next check builds a
        new one."""
        checker_for(app).close()


def checker_for(app: Flask | None = None) -> Checker:
    if app is None:
        if not has_app_context():
            raise RuntimeError(
                "email-validation: no Flask app here; check addresses inside a request (or an app context)"
            )
        app = current_app._get_current_object()  # type: ignore[attr-defined]
    found = app.extensions.get(EXTENSION_KEY)
    if not isinstance(found, Checker):
        raise RuntimeError(
            "email-validation: this app has no EmailValidation; call EmailValidation(app) or ev.init_app(app) first"
        )
    return found


def check_email(
    field: str = "email",
    *,
    email: Any = _UNSET,
    stop_statuses: Iterable[str] | None = None,
    stop_on_remove: bool | None = None,
    missing: Literal["next", "refuse"] = "next",
    malformed: Literal["refuse", "next"] = "refuse",
) -> EmailCheck:
    """Checks the request's address and returns an ``EmailCheck``, or answers 422 (or 503) for you.

    Call it in a view. It reads ``field`` of a JSON object body or a form; pass ``email=`` to check a value from
    anywhere else (``email=request.args.get("email")``). A stopped status raises ``EmailRefused`` (422, JSON) and the
    rest of the view does not run. ``missing`` (absent, null or blank): ``"next"`` returns an unchecked
    ``EmailCheck`` for your view to answer, ``"refuse"`` answers 422 ``email_missing``. ``malformed`` (not a string,
    two form values, a JSON body that is not an object, or not shaped ``x@y``): ``"refuse"`` answers 422
    ``email_not_an_address``, ``"next"`` returns an unchecked ``EmailCheck``. Neither is sent. ``stop_statuses`` and
    ``stop_on_remove`` replace the app's for this call.
    """
    if not isinstance(field, str) or not field:
        raise TypeError("email-validation: field must be a non-empty string")
    if missing not in ("next", "refuse"):
        raise ValueError("email-validation: missing must be 'next' or 'refuse'")
    if malformed not in ("refuse", "next"):
        raise ValueError("email-validation: malformed must be 'refuse' or 'next'")
    stops = stop_list(stop_statuses)
    removes = on_remove(stop_on_remove)
    checker = checker_for()
    if email is _UNSET:
        value = _read_field(field)
        loc: tuple[Any, ...] = ("body", field)
    else:
        value = email
        loc = (field,)
    if value is None or (isinstance(value, str) and not value.strip()):
        if missing == "refuse":
            raise EmailRefused([checker.plain_refusal(loc, "missing")])
        return EmailCheck(checked=False, stopped=False, not_checked=NotChecked("missing"))
    if not isinstance(value, str) or not is_address(value.strip()):
        if malformed == "refuse":
            raise EmailRefused([checker.plain_refusal(loc, "not_an_address")])
        return EmailCheck(checked=False, stopped=False, not_checked=NotChecked("not_an_address"))
    outcome = checker.decide(value.strip(), stops, removes)
    checker.raise_for(loc, outcome)
    return outcome


def _read_field(field: str) -> Any:
    """``field`` of a JSON object body or a form; ``None`` when there is none (an empty body included)."""
    if not has_request_context():
        raise RuntimeError("email-validation: check_email() reads the request; outside one, pass email=")
    if request.is_json:
        if not request.get_data(cache=True):
            return None
        body = request.get_json(silent=True)
        return body.get(field) if isinstance(body, dict) else _NOT_AN_OBJECT
    # get_json(force=True) in a view reads JSON whatever the type says, and so does this. A multipart form is parsed
    # first: only a body that is none is still there after it, so an upload is not kept in memory
    values: list[Any] = []
    if request.mimetype == "multipart/form-data":
        values = request.form.getlist(field)
    other = _json_field(field)
    if request.mimetype != "multipart/form-data":
        values = request.form.getlist(field)
    if other is not None:
        values = [*values, other]
    if not values:
        return None
    return values[0] if len(values) == 1 else values  # two values are not an address


def _json_field(field: str) -> Any:
    """``field`` of a body that is a JSON object under another type, when it may hold an address; else ``None``. The body
    is kept for the view."""
    if not request.get_data(cache=True):
        return None
    try:
        body = request.get_json(force=True, silent=True, cache=False)
    except RecursionError:
        return None
    value = body.get(field) if isinstance(body, dict) else None
    return value if _holds_address(value) else None


def _holds_address(value: Any) -> bool:
    """Whether there may be an address in a value: a text with an ``@``, or a list that holds one. An object
    never becomes an address as text."""
    waiting = [value]  # not by recursion: a visitor decides how deep it goes
    while waiting:
        one = waiting.pop()
        if isinstance(one, str) and "@" in one:
            return True
        if isinstance(one, list):
            waiting += one
    return False
