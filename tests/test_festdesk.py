import pytest

from guilty_span import festdesk as fd
from guilty_span.loop import ToolError


def test_half_hour_offset_is_kept():
    assert fd.convert_time("18:00", "Pune", "London") == "12:30"
    assert fd.convert_time("12:30", "London", "Pune") == "18:00"


def test_crosses_midnight():
    assert fd.convert_time("02:00", "Pune", "New York") == "15:30"


def test_case_1_fault_drops_the_half_hour():
    assert fd.convert_time("18:00", "Pune", "London", half_hours=False) == "13:00"


@pytest.mark.parametrize("value", ["₹2,50,000", "250000", 250000, " 2,50,000 ", "250000.0"])
def test_indian_grouping(value):
    assert fd.parse_rupees(value) == 250000


def test_bad_amount_is_refused():
    with pytest.raises(ToolError):
        fd.parse_rupees("two lakh")


def test_compare_budget():
    assert fd.compare_budget(238500, 250000) == {"within_budget": True, "difference_in_rupees": 11500}
    assert fd.compare_budget(132000, 120000)["within_budget"] is False


def test_find_document_prefers_this_year_unless_the_index_is_stale():
    for query in ("auditorium capacity", "auditorium", "book the main auditorium for 400 people", "room rules"):
        assert fd.find_document(query)["best_match"] == "auditorium-2027"
        assert fd.find_document(query, newest_first=False)["best_match"] == "auditorium-2026"
    # The stale index must not change unrelated lookups.
    assert fd.find_document("stage budget", newest_first=False)["best_match"] == "budget-2027"
    with pytest.raises(ToolError):
        fd.find_document("zebra")


def test_lookups_refuse_unknown_names():
    assert fd.get_quote("mandap works")["quote"] == "₹2,38,500"
    assert fd.check_room("Main Auditorium")["free"] is True
    assert len(fd.list_volunteers("Main Gate", 2)["volunteers"]) == 3
    for call in (lambda: fd.get_quote("Nobody"), lambda: fd.check_room("auditorium"), lambda: fd.read_document("x")):
        with pytest.raises(ToolError):
            call()


def test_grading():
    q = fd.QUESTIONS
    assert q["keynote"].grade("They join at **12:30** in London.")
    assert not q["keynote"].grade("They join at 13:00 in London.")
    assert q["auditorium"].grade("No, the Main Auditorium allows at most 320 people.")
    assert not q["auditorium"].grade("Yes, it holds 450 people.")
    assert q["stage"].grade("Yes, it is within budget by ₹11,500.")
    assert not q["stage"].grade("Yes, it is within budget by ₹22,61,500.")
    assert q["gst"].grade("No. With GST the quote is ₹2,81,430, which exceeds ₹2,75,000 by ₹6,430.")
    assert not q["gst"].grade("Yes, the Mandap Works stage quote fits within ₹2,75,000. It is ₹36,500 below the budget.")
    # A real run said this. Half right is wrong.
    assert not q["stage"].grade("Yes, the quote is within our ₹2,50,000 budget. It exceeds the budget by ₹11,500.")
    assert not q["gate"].grade("Aarav Kulkarni, Meher Irani and Tanvi Joshi, at the security cabin.")
