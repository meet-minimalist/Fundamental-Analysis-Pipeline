from stockintel.extract.base import TextWindow
from stockintel.extract.guidance import GuidanceExtractor, GuidanceOutput
from stockintel.extract.speakers import (
    ANALYST,
    MANAGEMENT,
    MODERATOR,
    annotate,
    norm_name,
    role_of,
    speaker_roles,
)

HEAD = """“ABC Ltd Q2 FY27 Earnings Conference Call”
MANAGEMENT: MR. B.R. PREETHAM – JOINT MANAGING DIRECTOR – ABC LIMITED
MR. VIKAS GOEL – CHIEF FINANCIAL OFFICER – ABC LIMITED
MODERATOR:
MS. VIDHI VASA – MUFG INTIME
"""
BODY = """Moderator:
Good morning.
Pratik Jain:
So should we assume 25% margin next year?
B. R. Preetham:
We expect revenue growth of 18% to 20% for FY27.
Scrip Code: 543358
"""


def test_roles_and_annotation():
    roles = speaker_roles([HEAD, BODY])
    assert roles[norm_name("B.R. PREETHAM")] == MANAGEMENT and roles["vikas goel"] == MANAGEMENT
    assert role_of("B. R. Preetham", roles) == MANAGEMENT
    assert role_of("Moderator", roles) == MODERATOR and role_of("Pratik Jain", roles) == ANALYST
    body = annotate([HEAD, BODY], roles)[1]
    assert "B. R. Preetham [management]:" in body and "Pratik Jain [analyst]:" in body
    assert "Scrip Code: 543358" in body  # not a speaker line


def test_guidance_filters_analyst_and_vague_items():
    pages = [HEAD, BODY]
    out = GuidanceOutput.model_validate({"guidance": [
        {"metric": "revenue_growth", "target_text": "revenue growth of 18% to 20%", "period_text": "FY27",
         "evidence": {"quote": "We expect revenue growth of 18% to 20% for FY27.", "page": 2}},
        {"metric": "ebitda_margin", "target_text": "25% margin", "period_text": "next year",
         "evidence": {"quote": "So should we assume 25% margin next year?", "page": 2}},
        {"metric": "other", "target_text": "a very strong order book", "period_text": None,
         "evidence": {"quote": "We expect revenue growth of 18% to 20% for FY27.", "page": 2}},
    ]})
    from stockintel.extract.base import ExtractionInput

    inp = ExtractionInput(pages=pages, doc_type="transcript")
    drafts = GuidanceExtractor().items(out, TextWindow("document", [1, 2], ""), inp)
    assert [d.key for d in drafts] == ["revenue_growth"]


def test_moderator_turn_is_not_a_participant_list():
    pages = ["Moderator:\nLadies and gentlemen, welcome. I hand over to Mr. Srinivasan Ravi – Chairman and\n"
             "Managing Director. Over to you sir.\n\nSrinivasan Ravi:\nGood afternoon."]
    assert speaker_roles(pages) == {"moderator": "moderator"}


def test_initials_and_generic_management_speaker():
    roles = speaker_roles(["MANAGEMENT: MR. VP NANDAKUMAR – MANAGING DIRECTOR\nMODERATOR: MS. A SHAH – XYZ"])
    assert role_of("V. P. Nandakumar", roles) == "management"
    assert role_of("Management", roles) == "management"
    assert role_of("Gaurav", roles) == "analyst"
