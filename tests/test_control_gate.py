import pytest

from server.control.gate import Control, GateInput, control_gate


def g(action="submit_application", **kw):
    return control_gate(GateInput(action=action, **kw))


def test_blocked_source_stops_submit():
    assert g(source_status="blocked", auto_submit=True).control == Control.STOP
    assert g(login_required=True, auto_submit=True).control == Control.STOP


def test_paused_or_stopped_holds_submit():
    assert g(run_state="paused", auto_submit=True).control == Control.HOLD
    assert g("submit_external", run_state="stopped", auto_submit=True).control == Control.HOLD


def test_paused_does_not_block_calendar():
    assert g("create_calendar_event", run_state="paused").control == Control.AUTO


def test_duplicate_is_silent_even_if_approved():
    assert g(already_applied=True, approved_now=True).control == Control.SILENT


def test_send_reply_always_needs_approval():
    assert g("send_reply").control == Control.APPROVAL
    assert g("send_reply", approved_now=True).control == Control.AUTO


def test_first_site_needs_approval():
    r = g("submit_external", site_approved=False, auto_submit=True)
    assert (r.control, r.rule) == (Control.APPROVAL, 5)


def test_calendar_conflict_needs_approval():
    assert g("create_calendar_event", calendar_conflict=True).control == Control.APPROVAL


def test_auto_submit_off_needs_approval_then_auto():
    assert g().control == Control.APPROVAL
    assert g(auto_submit=True).control == Control.AUTO
    assert g(approved_now=True).control == Control.AUTO


def test_rule_order_stop_before_hold():
    assert g(source_status="blocked", run_state="paused").control == Control.STOP


def test_unknown_action_raises():
    with pytest.raises(ValueError):
        g("delete_everything")
