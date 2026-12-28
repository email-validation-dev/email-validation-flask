"""The API key as this package holds it (``HiddenKey``), and the calls that need it (``use``). The same file is in each
of our Python integrations that needs it: change it in all of them at once."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")
# every key of ours is one word of printable ASCII
_WORD = re.compile(r"[!-~]+")


class HiddenKey:
    """``HiddenKey(text)``: ``text`` without the spaces around it (as it is with ``strip=False``). Anything that is no
    text, or only spaces, is an empty key, which is false."""

    __slots__ = ("_mask", "_masked")

    def __init__(self, text: object, *, strip: bool = True) -> None:
        if not isinstance(text, str) or not text.strip():
            text = ""
        text = (text.strip() if strip else text).encode("utf-8", "surrogatepass")
        self._mask = os.urandom(len(text))
        self._masked = bytes(a ^ b for a, b in zip(text, self._mask))

    def use(self, work: Callable[[str], T]) -> T:
        """``work(<the plain key>)``: what it returns, or raises."""
        failed: BaseException
        try:
            return work(bytes(a ^ b for a, b in zip(self._masked, self._mask)).decode("utf-8", "surrogatepass"))
        except BaseException as error:  # noqa: BLE001 - raised again below
            failed = error
        failed.__cause__ = failed.__context__ = None
        try:
            raise failed.with_traceback(None)
        finally:
            del failed  # no reference cycle

    def __bool__(self) -> bool:
        return bool(self._masked)

    def sendable(self) -> bool:
        """Whether it is one word of printable ASCII, as every key of ours is."""
        return self.use(lambda plain: _WORD.fullmatch(plain) is not None)

    def __repr__(self) -> str:
        return "HiddenKey(<hidden>)"

    def __deepcopy__(self, memo: dict[int, Any]) -> HiddenKey:
        return self  # never changes: a tool that holds it stays as easy to copy as before

    def __copy__(self) -> HiddenKey:
        return self

    def __reduce_ex__(self, protocol: object) -> Any:
        raise TypeError("email-validation: the API key cannot be pickled")
