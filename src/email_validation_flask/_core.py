"""The app's client, one check per address per request, the decision and the refusals.

Every check is one ``POST /v1/validate`` through the official Python SDK (``email-validation-sdk``), which builds the
request, keeps the key out of every repr and error and bounds the attempt. This module adds: the key only to our two
origins, this package's ``User-Agent``, one attempt (never a retry: the person is waiting), a short timeout, fail
open, and a per-request memo so an address is checked and charged once however many times the request asks.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import threading
import unicodedata
import weakref
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from email_validation import (
    DEFAULT_BASE_URL,
    EU_BASE_URL,
    STATUSES,
    EmailValidation as SyncClient,
    EmailValidationError,
    HttpRequest,
    HttpResponse,
    HttpxTransport,
    RateLimitError,
    ServiceUnavailableError,
)
from email_validation import __version__ as sdk_version
from flask import g, has_app_context, has_request_context, request
from werkzeug.exceptions import ServiceUnavailable, UnprocessableEntity

from ._hidden_key import HiddenKey
from ._version import __version__

USER_AGENT = f"email-validation-flask/{__version__} (email-validation-python/{sdk_version})"

#: The statuses refused when nothing else is chosen.
DEFAULT_STOP_STATUSES: tuple[str, ...] = ("invalid", "disposable")
#: ``unknown`` reasons that mean our side could not finish: they never refuse, even with ``unknown`` listed.
NEVER_REFUSE_REASONS = frozenset({"timeout", "internal_error"})

#: The sentences a refusal shows, by verdict. Pass ``messages=`` to replace one. They never show our API's own text.
MESSAGES: Mapping[str, str] = {
    "invalid": "This address cannot receive email. Please check it for typos.",
    "disposable": "Please use a permanent email address, not a disposable one.",
    "catch_all": "We could not confirm that this address can receive email. Please use another address.",
    "unknown": "We could not confirm that this address can receive email. Please try again or use another address.",
    "valid": "Please use a different email address.",
    "unavailable": "We could not check this address right now. Please try again in a moment.",
    "missing": "Please enter your email address.",
    "not_an_address": "Please enter a valid email address.",
}

Why = Literal[
    "missing",
    "not_an_address",
    "no_api_key",
    "timeout",
    "network_error",
    "rate_limited",
    "api_error",
    "unexpected_response",
    "internal_error",
]

LOGGER = logging.getLogger("email_validation_flask")

# where a request keeps its answers: its WSGI environ (one per request, even when the app context is shared)
_ENVIRON_KEY = "email_validation.answers"
_G_KEY = "_email_validation_answers"
_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+\Z")
# our two API origins, or plain http to this machine (local testing); the key never goes anywhere else
_LOOPBACK = re.compile(r"^http://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?\Z")


_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
_REQUEST_ID = re.compile(r"^req_[A-Za-z0-9]{1,60}\Z")
_REASON = re.compile(r"^[a-z_]{1,64}\Z")  # a reason is kept only in this shape


def _shares_key(text: str, key: str) -> bool:
    """True when ``text`` holds 12 or more characters of the key in a row: such a value is never kept."""
    run = 12
    if len(key) < run:
        return key != "" and key in text
    return any(key[i : i + run] in text for i in range(len(key) - run + 1))


def _code_of(value: object, key: str) -> str:
    """Our error code as sent (lowercase, digits, ``_``), never cleaned into shape: anything else is no code."""
    return value if isinstance(value, str) and _CODE.match(value) and not _shares_key(value, key) else ""


def _request_id_of(value: object, key: str) -> str | None:
    """A request id of our shape (``req_`` and letters or digits), else None."""
    return value if isinstance(value, str) and _REQUEST_ID.match(value) and not _shares_key(value, key) else None


def _without_key(value: Any, key: str) -> Any:
    """A copy of a value without any string that holds a run of the key (dropped from mappings and lists)."""
    if isinstance(value, str):
        return None if _shares_key(value, key) else value
    if isinstance(value, (list, tuple)):
        return [kept for v in value if (kept := _without_key(v, key)) is not None or v is None]
    if isinstance(value, Mapping):
        copy: dict[Any, Any] = {}
        for name, v in value.items():
            kept = _without_key(v, key)
            if (kept is not None or v is None) and not (isinstance(name, str) and _shares_key(name, key)):
                copy[name] = kept
        return copy
    return value


def _key_free(result: Mapping[str, Any], key: str) -> dict[str, Any]:
    """The API's result without anything that quotes the key (a broken or hostile proxy in front of our API): such a
    field is dropped (``did_you_mean`` becomes None), the reason kept only in our shape, the request id only as ours."""
    copy: dict[str, Any] = _without_key(result, key)
    reason = copy.get("reason")
    if "reason" in result:  # kept as a field (None) also when its value quoted the key
        copy["reason"] = reason if isinstance(reason, str) and _REASON.match(reason) else None
    if "request_id" in copy:
        copy["request_id"] = _request_id_of(copy["request_id"], key)
    if "did_you_mean" in result and "did_you_mean" not in copy:
        copy["did_you_mean"] = None
    return copy


def is_address(value: str) -> bool:
    """Shaped ``x@y``, no spaces, at most 254 characters: anything else is never sent."""
    return len(value) <= 254 and _SHAPE.match(value) is not None


def stop_list(value: Iterable[str] | None, name: str = "stop_statuses") -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TypeError(f"email-validation: {name} must be a list of statuses, e.g. ['invalid', 'disposable']")
    picked = tuple(dict.fromkeys(value))
    for status in picked:
        if status not in STATUSES:
            raise ValueError(f"email-validation: {name} takes {', '.join(STATUSES)}; got {status!r}")
    return picked


def on_remove(value: bool | None) -> bool | None:
    if value is not None and not isinstance(value, bool):
        raise TypeError("email-validation: stop_on_remove must be True or False")
    return value


def message_map(messages: Mapping[str, str] | None) -> dict[str, str]:
    if messages is None:
        return {}
    if not isinstance(messages, Mapping):
        raise TypeError("email-validation: messages must be a mapping of verdict to sentence")
    unknown = set(messages) - set(MESSAGES)
    if unknown:
        raise ValueError(f"email-validation: messages has no {', '.join(sorted(unknown))}")
    for verdict, sentence in messages.items():
        if not isinstance(sentence, str) or not sentence.strip():
            raise TypeError(f"email-validation: messages[{verdict!r}] must be a non-empty string")
    return dict(messages)


def checked_origin(base_url: str) -> str:
    url = base_url.rstrip("/") if isinstance(base_url, str) else ""
    if url in (DEFAULT_BASE_URL, EU_BASE_URL) or _LOOPBACK.match(url):
        return url
    raise ValueError(
        f"email-validation: base_url must be {DEFAULT_BASE_URL} or {EU_BASE_URL} "
        "(plain http only to localhost, for local testing)"
    )


def empty_endpoint(name: str) -> ValueError:
    return ValueError(
        f"email-validation: {name} is set but empty; unset it to use {DEFAULT_BASE_URL}, or set it to {EU_BASE_URL} "
        "for EU data residency"
    )


def endpoint_of(base_url: str | None) -> str:
    """``base_url=``, else ``EV_BASE_URL``, else the US endpoint. Only an absent value means the default: one that is
    set but empty is refused, so an EU setting that came through empty never sends an address to the US."""
    name = "base_url"
    if base_url is None:
        name, base_url = "EV_BASE_URL", os.environ.get("EV_BASE_URL")
    if base_url is None:
        return DEFAULT_BASE_URL
    if isinstance(base_url, str) and not base_url.strip():
        raise empty_endpoint(name)
    return checked_origin(base_url)


@dataclasses.dataclass(frozen=True)
class NotChecked:
    """Why an address was not checked. Never holds the address or the key."""

    why: Why
    code: str | None = None
    http_status: int | None = None
    request_id: str | None = None
    retry_after: int | None = None


@dataclasses.dataclass(frozen=True)
class EmailCheck:
    """The outcome of one address's check.

    ``checked``: our API answered with a result. ``stopped``: the address is refused (``check_email`` never returns
    one: it answers 422 or 503 instead). ``result``: the API's result as it sent it (``status``, ``reason``,
    ``action``, ``did_you_mean`` …), or ``None``. ``not_checked``: why there is no result, or ``None``.
    ``by_action``: True when only ``stop_on_remove`` refuses it, not its status. ``result`` holds the address: it is left out of ``repr`` so a logged outcome does not carry it.
    """

    checked: bool
    stopped: bool
    result: Mapping[str, Any] | None = dataclasses.field(default=None, repr=False)
    not_checked: NotChecked | None = None
    by_action: bool = False

    @property
    def status(self) -> str | None:
        """The result's status (``valid``, ``invalid``, ``catch_all``, ``unknown``, ``disposable``), or ``None``."""
        return None if self.result is None else self.result.get("status")


def _json_body(payload: object) -> str:
    # compact, one line and a newline at the end, as Flask's own JSON answers outside debug mode
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"


class EmailRefused(UnprocessableEntity):
    """422: an address the app refuses (a stopped status, missing or not an address).

    A Werkzeug ``HTTPException``: raised in a view, Flask answers it as JSON, ``{"detail": [...]}``, unless the app has
    an error handler that matches it first (``EmailRefused``, ``422``, ``UnprocessableEntity`` or ``HTTPException``):
    that handler answers, and ``errors()`` (or ``data["detail"]``) gives it the refusals. Each error: ``type``
    (``email_<status>``, ``email_refused`` for a ``valid`` address refused only for its action, ``email_missing`` or
    ``email_not_an_address``), ``loc``, ``msg`` and, for a status, ``ctx``
    with ``status`` and ``did_you_mean`` (the API's suggested correction of a likely typo, or ``None``). ``str()`` leaves ``ctx`` out, so
    a logged error never holds an address.
    """

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        super().__init__(description="The email address was refused.")
        self._errors = [{**error, "loc": list(error["loc"])} for error in errors]
        # as webargs-style 422 handlers read it (err.data)
        self.data = {"detail": self.errors()}

    def errors(self) -> list[dict[str, Any]]:
        """The refusals, as the JSON answer's ``detail`` holds them."""
        return [dict(error) for error in self._errors]

    def get_body(self, environ: Any = None, scope: Any = None) -> str:
        return _json_body({"detail": self._errors})

    def get_headers(self, environ: Any = None, scope: Any = None) -> list[tuple[str, str]]:
        return [("Content-Type", "application/json")]

    def __str__(self) -> str:
        parts = [f"{error['type']} at {'.'.join(str(p) for p in error['loc'])}" for error in self._errors]
        return f"email-validation refused the request: {', '.join(parts)}"

    def __repr__(self) -> str:
        return f"<EmailRefused: {self}>"


class EmailUnavailable(ServiceUnavailable):
    """503: the check could not be made and the app fails closed (``fail_open=False``). JSON, with ``Retry-After``
    when our API gave one."""

    def __init__(self, locs: list[tuple[Any, ...]], message: str, retry_after: int | None) -> None:
        super().__init__(description=message, retry_after=retry_after)
        self._errors = [{"type": "email_unavailable", "loc": list(loc), "msg": message} for loc in locs]
        self.data = {"detail": self.errors()}

    def errors(self) -> list[dict[str, Any]]:
        return [dict(error) for error in self._errors]

    def get_body(self, environ: Any = None, scope: Any = None) -> str:
        return _json_body({"detail": self._errors})

    def get_headers(self, environ: Any = None, scope: Any = None) -> list[tuple[str, str]]:
        headers = [("Content-Type", "application/json")]
        if self.retry_after:
            headers.append(("Retry-After", str(self.retry_after)))
        return headers


def _tag(request: HttpRequest, origin: str) -> HttpRequest:
    if not request.url.startswith(origin + "/"):
        raise ValueError("email-validation: refusing to send the API key to another host")
    headers = {name: value for name, value in request.headers.items() if name.lower() != "user-agent"}
    headers["user-agent"] = USER_AGENT
    return dataclasses.replace(request, headers=headers)


class _Tagged:
    """Names this package in the User-Agent and lets requests reach only the configured origin. Closes the inner
    transport only when this package built it: a caller's own transport is the caller's to close."""

    def __init__(self, inner: Any, origin: str, owned: bool) -> None:
        self._inner = inner
        self._origin = origin
        self._owned = owned

    @property
    def keyed_requests(self) -> bool:
        """True when the transport under this one takes the SDK's keyed requests, as its httpx transport does. An SDK
        before 1.1.1 does not read this."""
        return getattr(self._inner, "keyed_requests", False) is True

    def send(self, request: HttpRequest) -> HttpResponse:
        return self._inner.send(_tag(request, self._origin))

    def close(self) -> None:
        if self._owned:
            self._inner.close()


def _not_checked(error: EmailValidationError, key: HiddenKey) -> NotChecked:
    if error.code == "timeout":
        why: Why = "timeout"
    elif error.code == "connection_error":
        why = "network_error"
    elif error.code == "unexpected_response":
        why = "unexpected_response"
    elif isinstance(error, (RateLimitError, ServiceUnavailableError)) and error.code != "key_daily_cap":
        why = "rate_limited"
    else:
        why = "api_error"
    # only our short code and request id are kept: a broken or hostile proxy could fill them with the key
    return NotChecked(
        why,
        code=key.use(lambda plain: _code_of(error.code, plain)) or None,
        http_status=error.status or None,
        request_id=key.use(lambda plain: _request_id_of(error.request_id, plain)),
        retry_after=error.retry_after,
    )


# every Checker, so a forked child starts with a fresh lock and no client (a lock held by another thread at the fork
# would never be released in the child)
_CHECKERS: weakref.WeakSet[Checker] = weakref.WeakSet()


def _after_fork_in_child() -> None:
    for checker in list(_CHECKERS):
        checker._lock = threading.Lock()
        checker._client = None
        checker._client_pid = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)


def _address_key(address: str) -> str:
    """The form under which two addresses count as one: before the ``@`` A to Z in lower case, the domain in lower
    case."""
    text = address.strip()
    at = text.rfind("@") + 1
    name = text[:at].translate({c: c + 32 for c in range(65, 91)})
    domain = unicodedata.normalize("NFC", text[at:]).lower()
    own = "\u03c2" in domain or domain != unicodedata.normalize("NFC", domain)
    return name + (text[at:] + " " if own else domain)


def _answers() -> dict[tuple[str, str], Mapping[str, Any] | NotChecked] | None:
    """This request's answers: kept in its WSGI environ; outside a request, in ``g`` (one app context)."""
    if has_request_context():
        environ = request.environ
        answers = environ.get(_ENVIRON_KEY)
        if answers is None:
            answers = environ[_ENVIRON_KEY] = {}
        return answers  # type: ignore[no-any-return]
    if has_app_context():
        return g.setdefault(_G_KEY, {})  # type: ignore[no-any-return]
    return None


def hidden(api_key: object) -> HiddenKey | None:
    return api_key if api_key is None or isinstance(api_key, HiddenKey) else HiddenKey(api_key)


class Checker:
    """One app's client and rules (``EmailValidation.init_app`` makes one per app)."""

    def __init__(
        self,
        api_key: str | HiddenKey | None = None,
        *,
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
        if key is not None and not key:
            raise ValueError("email-validation: api_key is empty; leave it out to read EV_API_KEY")
        if isinstance(check_timeout, bool) or not isinstance(check_timeout, int) or not 5 <= check_timeout <= 15:
            raise ValueError("email-validation: check_timeout must be a whole number of seconds from 5 to 15")
        wait = float(check_timeout + 3) if timeout is None else timeout
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not wait > check_timeout:
            raise ValueError("email-validation: timeout must be a number of seconds above check_timeout")
        if not isinstance(fail_open, bool):
            raise TypeError("email-validation: fail_open must be True or False")
        sync = callable(getattr(transport, "send", None)) and callable(getattr(transport, "close", None))
        if transport is not None and not sync:
            raise TypeError("email-validation: transport must be the SDK's synchronous transport (send and close)")
        stops = stop_list(stop_statuses)
        assert stops is not None
        removes = on_remove(stop_on_remove)
        self._api_key = key
        self.base_url = endpoint_of(base_url)
        self.stop_statuses = stops
        self.stop_on_remove = bool(removes)
        self.fail_open = fail_open
        self.check_timeout = check_timeout
        self.timeout = float(wait)
        self.messages: dict[str, str] = {**MESSAGES, **message_map(messages)}
        self._transport = transport
        self._logger = logger or LOGGER
        self._lock = threading.Lock()
        self._client: SyncClient | None = None
        self._client_pid: int | None = None
        _CHECKERS.add(self)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self.base_url!r}, stop_statuses={list(self.stop_statuses)!r})"

    # the client: one per app (and per process), built on first use

    def _key(self) -> HiddenKey:
        return self._api_key if self._api_key is not None else HiddenKey(os.environ.get("EV_API_KEY"))

    def _client_for(self, key: HiddenKey) -> SyncClient:
        pid = os.getpid()
        with self._lock:
            if self._client is None or self._client_pid != pid:
                # a client is never shared across a fork (a server's worker processes): each process builds its own
                owned = self._transport is None
                inner = HttpxTransport() if owned else self._transport
                tagged = _Tagged(inner, self.base_url, owned)
                self._client = key.use(
                    lambda plain: SyncClient(
                        plain,
                        base_url=self.base_url,
                        timeout=self.timeout,
                        # a person is waiting: one attempt, never a retry (a retried check may be charged twice)
                        max_retries=0,
                        transport=tagged,
                    )
                )
                self._client_pid = pid
            return self._client

    def close(self) -> None:
        """Closes the client (its connections; a ``transport=`` you passed stays open: yours to close). The next check
        builds a new one."""
        with self._lock:
            client, self._client, self._client_pid = self._client, None, None
        if client is not None:
            client.close()

    # one answer per address per request

    def _answer(self, email: str) -> Mapping[str, Any] | NotChecked:
        answers = _answers()
        if answers is None:
            return self._ask(email)
        key = (self.base_url, _address_key(email))
        if key not in answers:
            answers[key] = self._ask(email)
        return answers[key]

    def _ask(self, email: str) -> Mapping[str, Any] | NotChecked:
        try:
            return self._result(email)
        except Exception as error:  # noqa: BLE001 - whatever failed here, the address was not checked
            return self._unfinished(NotChecked("internal_error", code=type(error).__name__))
        except BaseException as error:  # noqa: BLE001 - raised again below
            stopped = error
        stopped.__cause__ = stopped.__context__ = None
        try:
            raise stopped.with_traceback(None)
        finally:
            del stopped  # no reference cycle

    def _result(self, email: str) -> Mapping[str, Any] | NotChecked:
        api_key = self._key()
        if not api_key:
            return self._unfinished(NotChecked("no_api_key"))
        if not api_key.sendable():
            return self._unfinished(NotChecked("internal_error", code="bad_api_key"))
        try:
            result: Any = self._client_for(api_key).validate(email, timeout=self.check_timeout)
        except EmailValidationError as error:
            return self._unfinished(_not_checked(error, api_key))
        if not isinstance(result, Mapping) or result.get("status") not in STATUSES:
            return self._unfinished(NotChecked("unexpected_response"))
        return api_key.use(lambda plain: _key_free(result, plain))

    def _unfinished(self, why: NotChecked) -> NotChecked:
        # the reason, our error code, the HTTP status and the request id: never the address or the key
        self._logger.warning(
            "email-validation: the address could not be checked; the request %s "
            "(why=%s code=%s http_status=%s request_id=%s)",
            "went on (fail open)" if self.fail_open else "was refused (fail closed)",
            why.why,
            why.code,
            why.http_status,
            why.request_id,
        )
        return why

    def decide(
        self, email: str, stops: tuple[str, ...] | None = None, removes: bool | None = None
    ) -> EmailCheck:
        """The outcome for a well-shaped address: checked once per request, then judged by ``stops`` and ``removes``."""
        answer = self._answer(email)
        if isinstance(answer, NotChecked):
            return EmailCheck(checked=False, stopped=not self.fail_open, not_checked=answer)
        status = answer["status"]
        refused = status in (self.stop_statuses if stops is None else stops)
        if status == "unknown" and answer.get("reason") in NEVER_REFUSE_REASONS:
            refused = False
        # an answer without an action, or with one we do not know, is never refused for it; nor is an unknown result
        action = (self.stop_on_remove if removes is None else removes) and answer.get("action") == "remove"
        by_action = action and not refused and status != "unknown"
        return EmailCheck(checked=True, stopped=refused or by_action, result=answer, by_action=by_action)

    # refusals

    def refusal(self, loc: tuple[Any, ...], check: EmailCheck) -> dict[str, Any]:
        result = check.result or {}
        status = str(result.get("status"))
        # a valid address refused only for its action: the answer says neither (``check.result`` has both, for your code)
        neutral = check.by_action and status == "valid"
        return {
            "type": "email_refused" if neutral else f"email_{status}",
            "loc": loc,
            "msg": self.messages[status],
            "ctx": {"status": None if neutral else status, "did_you_mean": result.get("did_you_mean")},
        }

    def plain_refusal(self, loc: tuple[Any, ...], kind: Literal["missing", "not_an_address"]) -> dict[str, Any]:
        return {"type": f"email_{kind}", "loc": loc, "msg": self.messages[kind]}

    def raise_for(self, loc: tuple[Any, ...], check: EmailCheck) -> None:
        """422 for a refused address, else 503 when the check could not be made and the app fails closed."""
        if not check.stopped:
            return
        if check.checked:
            raise EmailRefused([self.refusal(loc, check)])
        wait = check.not_checked.retry_after if check.not_checked else None
        raise EmailUnavailable([loc], self.messages["unavailable"], wait or None)
