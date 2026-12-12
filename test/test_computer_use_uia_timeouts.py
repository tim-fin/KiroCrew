"""The Windows UI Automation client bounds every call, and a timeout is read two ways.

* **The client.** ``windows_ffi.automation`` builds ``CUIAutomation8`` as
  ``IUIAutomation2`` and sets its connection and transaction timeouts, so no call into a
  provider waits past ``UIA_TRANSACTION_TIMEOUT_MS``.
* **A read that times out** (resolving the window, a cache refresh, a live property, a
  pattern lookup, a pre-read, the enabled read and a scroll's position reads) comes
  before anything is sent, so it raises ``UiaTimedOut`` and the call is refused as not
  responding. A scroll's position read after its last page is the one read that follows
  an action, so the scroll reports that the app stopped answering instead.
* **An action that times out** (``Invoke``, ``SetValue``, ``Scroll``...) may have landed,
  so it ends the ladder with an ok result whose Effect carries the ``timed_out`` reason.

Runs on every platform: ``ole32`` and every vtable call are fakes, so no COM object is
ever dereferenced.
"""

from __future__ import annotations

import ctypes
import logging
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from typing import Any, Callable, Iterator

import pytest

from kiro_crew.computer_use import (
    disabled_windows,
    effect,
    snapshot_windows,
    stuck_windows,
    windows_ffi,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    READBACK_TIMED_OUT,
    AppRef,
    ClickRequest,
    ComputerUseUnsupported,
    EffectFact,
    ElementRec,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend

_TIMEOUT = windows_ffi.UIA_E_TIMEOUT
_E_FAIL = -2147467259
_APP = AppRef(name="pad", pid=8, bundle_id="pad.exe", window_id=0x4D0, window_title="Pad")
_REC = ElementRec(index=3, role="Button", title="Go")
_NOT_RESPONDING = stuck_windows.ERR_NOT_RESPONDING.format(app="pad.exe")
_TIMED_OUT_FACT = EffectFact(readback=READBACK_TIMED_OUT, same_handle=False)


def _value(ptr: Any) -> Any:
    return ptr.value if isinstance(ptr, ctypes.c_void_p) else ptr


class _Com:
    """A fake vtable: each method answers from *answers*, every call is recorded.

    An answer is an HRESULT, or a callable taking the call's arguments and returning
    one, which is where an out parameter gets written.
    """

    def __init__(self, monkeypatch, **answers: "int | Callable[..., int]") -> None:
        self.answers = answers
        self.calls: list[tuple[Any, str]] = []
        self.released: list[Any] = []
        monkeypatch.setattr(windows_ffi, "vcall", self.vcall)
        monkeypatch.setattr(windows_ffi, "release", lambda p: self.released.append(_value(p)))

    def vcall(self, ptr: Any, interface: str, method: str) -> Callable[..., int]:
        def call(*args: Any) -> int:
            self.calls.append((_value(ptr), method))
            answer = self.answers.get(method, windows_ffi.S_OK)
            return answer(*args) if callable(answer) else answer

        return call

    def methods(self) -> list[str]:
        return [method for _, method in self.calls]


def _out(value: Any, hr: int = windows_ffi.S_OK) -> Callable[..., int]:
    """An answer that writes *value* to the call's last (out) argument."""

    def answer(*args: Any) -> int:
        args[-1]._obj.value = value
        return hr

    return answer


# ── The client ──


class TestTheClientIsBounded:
    @pytest.fixture
    def ole32(self, monkeypatch) -> list[str]:
        guids: list[str] = []

        class _Ole32:
            @staticmethod
            def CLSIDFromString(text, out):  # noqa: N802 - the native name
                guids.append(text)
                return windows_ffi.S_OK

            @staticmethod
            def CoCreateInstance(clsid, outer, context, iid, out):  # noqa: N802
                out._obj.value = 0x7700
                return windows_ffi.S_OK

        monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"ole32": _Ole32()})
        monkeypatch.setattr(windows_ffi, "_ensure_apartment", lambda: None)
        monkeypatch.setattr(windows_ffi._thread_state, "automation", None, raising=False)
        monkeypatch.setattr(windows_ffi, "_clients", [])
        return guids

    def test_it_is_cuiautomation8_asked_for_iuiautomation2(self, monkeypatch, ole32) -> None:
        com = _Com(monkeypatch)
        client = windows_ffi.automation()
        assert client.value == 0x7700
        assert ole32 == [windows_ffi.CLSID_CUIAutomation8_STR, windows_ffi.IID_IUIAutomation2_STR]
        assert windows_ffi.CLSID_CUIAutomation8_STR == "{e22ad333-b25f-460c-83d0-0581107395c9}"
        assert windows_ffi.IID_IUIAutomation2_STR == "{34723aff-0c9d-49d0-9896-7ab52df8cd8a}"
        assert com.calls == [
            (0x7700, "put_ConnectionTimeout"),
            (0x7700, "put_TransactionTimeout"),
        ]

    def test_both_timeouts_are_set_in_milliseconds(self, monkeypatch, ole32) -> None:
        put: list[tuple[str, int]] = []
        _Com(
            monkeypatch,
            put_ConnectionTimeout=lambda client, ms: put.append(("connection", ms)) or 0,
            put_TransactionTimeout=lambda client, ms: put.append(("transaction", ms)) or 0,
        )
        windows_ffi.automation()
        assert put == [("connection", 2000), ("transaction", 5000)]
        assert (windows_ffi.UIA_CONNECTION_TIMEOUT_MS, windows_ffi.UIA_TRANSACTION_TIMEOUT_MS) == (
            2000,
            5000,
        )

    def test_a_failed_put_is_logged_and_the_client_kept(self, monkeypatch, ole32, caplog) -> None:
        """The client still carries the interface's own defaults, which bound a call."""
        _Com(monkeypatch, put_TransactionTimeout=_E_FAIL)
        caplog.set_level(logging.WARNING, logger=windows_ffi.logger.name)
        assert windows_ffi.automation().value == 0x7700
        assert any("put_TransactionTimeout" in r.getMessage() for r in caplog.records)

    def test_the_two_setters_sit_at_their_type_library_slots(self) -> None:
        """Their getters sit beside them, so a wrong index would read, not set."""
        assert windows_ffi._VTABLE[("IUIAutomation2", "put_ConnectionTimeout")] == (
            61,
            ctypes.c_long,
            [wintypes.DWORD],
        )
        assert windows_ffi._VTABLE[("IUIAutomation2", "put_TransactionTimeout")] == (
            63,
            ctypes.c_long,
            [wintypes.DWORD],
        )

    def test_the_timeout_hresult_is_the_signed_uia_e_timeout(self) -> None:
        assert windows_ffi.UIA_E_TIMEOUT & 0xFFFFFFFF == 0x80131505
        # A Windows ``c_long`` is 32 bits on both bitnesses, as ``c_int32`` is everywhere.
        assert windows_ffi.UIA_E_TIMEOUT == ctypes.c_int32(0x80131505).value


# ── Reads that time out raise ──


class TestAReadThatTimesOutRaises:
    def test_resolving_the_window(self, monkeypatch) -> None:
        _Com(monkeypatch, ElementFromHandle=_TIMEOUT)
        monkeypatch.setattr(windows_ffi, "held_automation", lambda: nullcontext("CLIENT"))
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.element_from_hwnd(0x4D0)

    def test_a_window_that_fails_otherwise_is_still_unsupported(self, monkeypatch) -> None:
        _Com(monkeypatch, ElementFromHandle=_E_FAIL)
        monkeypatch.setattr(windows_ffi, "held_automation", lambda: nullcontext("CLIENT"))
        with pytest.raises(ComputerUseUnsupported) as raised:
            windows_ffi.element_from_hwnd(0x4D0)
        assert not isinstance(raised.value, windows_ffi.UiaTimedOut)

    def test_a_live_property_and_the_secure_read_built_on_it(self, monkeypatch) -> None:
        """A timed-out secure read is not an answer: the call is refused instead."""
        _Com(monkeypatch, GetCurrentPropertyValueEx=_TIMEOUT)
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.prop_value_ex("E", windows_ffi.UIA_IsPasswordPropertyId)
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.is_secure_element("E")
        with pytest.raises(windows_ffi.UiaTimedOut):
            snapshot_windows._secure_for_role("E", "Text")

    def test_the_enabled_read_is_not_passed_over_as_unreadable(self, monkeypatch) -> None:
        """Every other failed read sends the call; one that got no answer must not."""
        _Com(monkeypatch, GetCurrentPropertyValueEx=_TIMEOUT)
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        with pytest.raises(windows_ffi.UiaTimedOut):
            disabled_windows.reports_disabled("E")
        _Com(monkeypatch, GetCurrentPropertyValueEx=_E_FAIL)
        assert disabled_windows.reports_disabled("E") is False

    @pytest.mark.parametrize(
        "answers",
        [
            {"GetCurrentPattern": _TIMEOUT},
            {"GetCurrentPattern": _out(0x6000), "get_CurrentVerticalScrollPercent": _TIMEOUT},
        ],
        ids=["pattern", "position"],
    )
    def test_both_halves_of_a_scroll_position_read(self, monkeypatch, answers) -> None:
        """A failed read stays a failed read the scroll names; only a timeout raises."""
        com = _Com(monkeypatch, **answers)
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.scroll_percent("E", horizontal=False)
        assert com.released in ([], [0x6000]), "the pattern reference leaked"
        _Com(monkeypatch, GetCurrentPattern=_E_FAIL)
        assert windows_ffi.scroll_percent("E", horizontal=False) == (
            _E_FAIL,
            windows_ffi.UIA_ScrollPatternNoScroll,
        )

    def test_the_focus_read_after_set_focus_answers_false_instead(self, monkeypatch) -> None:
        """It follows the SetFocus request, so raising would claim nothing was sent."""
        _Com(monkeypatch, GetCurrentPropertyValueEx=_TIMEOUT)
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        assert windows_ffi.element_has_focus("E") is False

    def test_a_pattern_lookup_is_not_read_as_unsupported(self, monkeypatch) -> None:
        """Read as unsupported, it would send the ladder on to a different gesture."""
        _Com(monkeypatch, GetCurrentPattern=_TIMEOUT)
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.pattern("E", windows_ffi.UIA_InvokePatternId)
        _Com(monkeypatch, GetCurrentPattern=_E_FAIL)
        assert windows_ffi.pattern("E", windows_ffi.UIA_InvokePatternId) is None

    @pytest.mark.parametrize(
        ("read", "act", "run"),
        [
            (
                "get_CurrentIsReadOnly",
                "SetValue",
                lambda: windows_ffi.set_element_value("E", "text"),
            ),
            (
                "get_CurrentExpandCollapseState",
                "Expand",
                lambda: windows_ffi.expand_element("E", expand=True),
            ),
            (
                "get_CurrentVerticalScrollPercent",
                "Scroll",
                lambda: windows_ffi.scroll_element(
                    "E",
                    horizontal=windows_ffi.ScrollAmount_NoAmount,
                    vertical=windows_ffi.ScrollAmount_LargeIncrement,
                ),
            ),
        ],
    )
    def test_a_pre_read_raises_before_its_action_is_sent(
        self, monkeypatch, read: str, act: str, run: Callable[[], Any]
    ) -> None:
        com = _Com(monkeypatch, GetCurrentPattern=_out(0x6000), **{read: _TIMEOUT})
        with pytest.raises(windows_ffi.UiaTimedOut):
            run()
        assert act not in com.methods()
        assert 0x6000 in com.released, "the pattern reference leaked"

    def test_a_cache_refresh_releases_everything_the_walk_held(self, monkeypatch) -> None:
        """The root's children are walked; the first grandchild refresh times out."""
        children = iter([0x300, 0x301])

        def refresh(parent, cache, out):
            if _value(parent) == "ROOT":
                out._obj.value = 0x100
                return windows_ffi.S_OK
            return _TIMEOUT

        com = _Com(
            monkeypatch,
            BuildUpdatedCache=refresh,
            GetCachedChildren=_out(0x200),
            get_Length=_out(2),
            GetElement=lambda arr, i, out: _out(next(children))(out),
        )
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.walk_bounded(
                "ROOT", "CACHE", max_nodes=50, max_depth=5, max_children_per_node=8
            )
        assert sorted(com.released) == [0x100, 0x200, 0x300, 0x301]
        assert len(com.released) == 4, "a reference was released twice"


@contextmanager
def _fake_variant() -> Iterator[Any]:
    yield windows_ffi.VARIANT()


# ── The driver: a read refuses, an action reports ok and timed out ──


@pytest.fixture
def window(monkeypatch) -> list[str]:
    """``addressed`` reduced to its responsiveness checks, yielding element ``"E"``.

    The lookup walk is pinned elsewhere; here the element is found, so what runs is
    the verb's own reads and actions, inside the real ``_answering``.
    """
    lookups: list[str] = []

    @contextmanager
    def addressed(app, rec, req, *, for_write: bool = False):
        with snapshot_windows._answering(app):
            lookups.append("E")
            yield "E"

    @contextmanager
    def addressed_chain(app, rec, req):
        with snapshot_windows._answering(app):
            lookups.append("E")
            yield (snapshot_windows.ChainElement("E", rec.index, rec.role, False),)

    monkeypatch.setattr(windows_ffi, "window_is_live", lambda h: True)
    monkeypatch.setattr(windows_ffi, "window_responds", lambda h: True)
    monkeypatch.setattr(snapshot_windows, "addressed", addressed)
    monkeypatch.setattr(snapshot_windows, "addressed_chain", addressed_chain)
    return lookups


def _press() -> Any:
    return WindowsBackend().click(_APP, _REC, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))


class TestAnActionThatTimesOutMayHaveLanded:
    def test_an_invoke_ends_the_ladder_ok_and_unconfirmed(self, monkeypatch, window) -> None:
        com = _Com(monkeypatch, GetCurrentPattern=_out(0x6000), Invoke=_TIMEOUT)
        result = _press()
        assert result.ok is True, result.text
        assert result.text == "pressed element 3 via Invoke"
        assert result.effect == _TIMED_OUT_FACT
        assert com.methods().count("GetCurrentPattern") == 1, "the ladder went past Invoke"
        assert effect.resolve(result.effect) == (
            effect.COULD_NOT_CONFIRM,
            effect.REASON_TIMED_OUT,
        )

    def test_a_pattern_lookup_that_times_out_refuses_with_nothing_sent(
        self, monkeypatch, window
    ) -> None:
        """The live ``IsEnabled`` read comes first and answers, then the lookup times
        out and nothing follows it. The VARIANT is faked so the read reaches the fake
        vtable on every host, not only where the real ``oleaut32`` loads."""
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        com = _Com(monkeypatch, GetCurrentPattern=_TIMEOUT)
        result = _press()
        assert result.ok is False
        assert result.text == _NOT_RESPONDING
        assert com.methods() == [
            "GetCurrentPropertyValueEx",
            "GetCurrentPattern",
        ], "a later rung was tried"
        assert _APP.window_id not in stuck_windows._held

    @pytest.mark.parametrize(
        ("action", "method"),
        [("toggle", "Toggle"), ("select", "Select"), ("collapse", "Collapse")],
    )
    def test_every_named_action(self, monkeypatch, window, action: str, method: str) -> None:
        _Com(
            monkeypatch,
            GetCurrentPattern=_out(0x6000),
            get_CurrentExpandCollapseState=_out(windows_ffi.ExpandCollapseState_Expanded),
            **{method: _TIMEOUT},
        )
        result = WindowsBackend().perform_action(_APP, _REC, action)
        assert result.ok is True, result.text
        assert result.effect == _TIMED_OUT_FACT

    def test_another_failure_still_refuses(self, monkeypatch, window) -> None:
        _Com(monkeypatch, GetCurrentPattern=_out(0x6000), Invoke=_E_FAIL)
        result = _press()
        assert result.ok is False and "0x80004005" in result.text
        assert result.effect is None

    def test_a_set_value(self, monkeypatch, window) -> None:
        _Com(
            monkeypatch,
            GetCurrentPattern=_out(0x6000),
            get_CurrentIsReadOnly=_out(0),
            SetValue=_TIMEOUT,
        )
        monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"oleaut32": _Oleaut()})
        result = WindowsBackend().set_value(_APP, _REC, "hello")
        assert result.ok is True, result.text
        assert result.text == "set element 3"
        assert result.effect == _TIMED_OUT_FACT

    def test_a_set_value_whose_read_only_check_times_out_is_refused(
        self, monkeypatch, window
    ) -> None:
        com = _Com(monkeypatch, GetCurrentPattern=_out(0x6000), get_CurrentIsReadOnly=_TIMEOUT)
        result = WindowsBackend().set_value(_APP, _REC, "hello")
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "SetValue" not in com.methods()


class _Oleaut:
    @staticmethod
    def SysAllocString(value):  # noqa: N802 - the native name
        return 0x9000

    @staticmethod
    def SysFreeString(bstr):  # noqa: N802
        return None


class TestAScrollThatStopsAnswering:
    """``scroll_windows`` reads the scroller's position once, then each page reads it again
    inside ``scroll_element`` before its ``Scroll``."""

    @staticmethod
    def _scroll(monkeypatch, reads: "list[int]", scrolls: "list[int]") -> tuple[_Com, Any]:
        """Position reads answer *reads* in order (the first is the pick's), pages *scrolls*."""
        read_answers = iter(reads)
        scroll_answers = iter(scrolls)
        com = _Com(
            monkeypatch,
            GetCurrentPattern=_out(0x6000),
            get_CurrentVerticalScrollPercent=lambda pat, out: next(read_answers),
            Scroll=lambda pat, h, v: next(scroll_answers),
        )
        monkeypatch.setattr(windows_ffi, "cached_prop", lambda element, prop: True)
        result = WindowsBackend().scroll(_APP, _REC, "down", 3)
        return com, result

    def test_a_page_that_times_out_ends_ok_and_counts_what_was_sent(
        self, monkeypatch, window
    ) -> None:
        ok = windows_ffi.S_OK
        com, result = self._scroll(monkeypatch, [ok, ok, ok], [ok, _TIMEOUT])
        assert result.ok is True, result.text
        assert result.text == (
            "sent 2 of 3 page(s) down to element 3, then pad.exe stopped answering"
        )
        assert result.effect == _TIMED_OUT_FACT
        assert com.methods().count("Scroll") == 2

    def test_a_read_that_times_out_after_a_page_was_sent_is_not_a_refusal(
        self, monkeypatch, window
    ) -> None:
        ok = windows_ffi.S_OK
        com, result = self._scroll(monkeypatch, [ok, ok, _TIMEOUT], [ok])
        assert result.ok is True, result.text
        assert result.text.startswith("sent 1 of 3 page(s)")
        assert result.effect == _TIMED_OUT_FACT
        assert com.methods().count("Scroll") == 1

    def test_a_read_that_times_out_before_the_first_page_refuses(self, monkeypatch, window) -> None:
        com, result = self._scroll(monkeypatch, [windows_ffi.S_OK, _TIMEOUT], [])
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "Scroll" not in com.methods()

    def test_the_position_read_that_picks_the_scroller_refuses(self, monkeypatch, window) -> None:
        com, result = self._scroll(monkeypatch, [_TIMEOUT], [])
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "Scroll" not in com.methods()

    def test_the_reading_after_the_last_page_is_not_a_refusal(self, monkeypatch, window) -> None:
        """Every page went out, so "nothing was sent" would be false."""
        ok = windows_ffi.S_OK
        com, result = self._scroll(monkeypatch, [ok, ok, ok, ok, _TIMEOUT], [ok, ok, ok])
        assert result.ok is True, result.text
        assert result.text == "sent 3 page(s) down to element 3, then pad.exe stopped answering"
        assert result.effect == _TIMED_OUT_FACT
        assert com.methods().count("Scroll") == 3
        assert _APP.window_id not in stuck_windows._held


class TestAnEnabledReadThatTimesOut:
    """The enabled read comes before every state-changing call, so its timeout refuses
    the call as not responding, with nothing sent."""

    @pytest.mark.parametrize(
        ("run", "action"),
        [
            (_press, "Invoke"),
            (lambda: WindowsBackend().perform_action(_APP, _REC, "toggle"), "Toggle"),
            (lambda: WindowsBackend().set_value(_APP, _REC, "hello"), "SetValue"),
            (lambda: WindowsBackend().scroll(_APP, _REC, "down", 1), "Scroll"),
        ],
        ids=["press", "toggle", "set-value", "scroll"],
    )
    def test_nothing_is_sent(self, monkeypatch, window, run, action: str) -> None:
        com = _Com(
            monkeypatch,
            GetCurrentPattern=_out(0x6000),
            GetCurrentPropertyValueEx=_TIMEOUT,
            get_CurrentVerticalScrollPercent=_out(10.0),
        )
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        monkeypatch.setattr(windows_ffi, "cached_prop", lambda element, prop: True)
        result = run()
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "GetCurrentPropertyValueEx" in com.methods()
        assert action not in com.methods(), f"{action} was sent past a read that timed out"
        assert _APP.window_id not in stuck_windows._held


class TestAFocusRequestThatTimesOut:
    def test_typing_is_refused_and_focus_may_have_moved(self, monkeypatch, window) -> None:
        _Com(monkeypatch, SetFocus=_TIMEOUT)
        sent: list[str] = []
        monkeypatch.setattr(windows_ffi, "send_text", lambda text: sent.append(text) or 0)
        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", _null_scope)
        result = WindowsBackend().type_text(_APP, _REC, "hi")
        assert result.ok is False
        assert "0x80131505" in result.text
        assert result.took_focus is None, "the provider may have moved focus"
        assert sent == [], "keystrokes were sent past a focus that did not answer"


@contextmanager
def _null_scope() -> Iterator[None]:
    yield
