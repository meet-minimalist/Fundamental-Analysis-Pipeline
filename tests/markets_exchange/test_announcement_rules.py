"""Classification of real NSE / BSE announcement lines (from the saved samples)."""

import collections

import pytest

from stockintel.markets.india.announcement_rules import classify_announcement
from stockintel.markets.india.bse import parse_announcements as bse_parse
from stockintel.markets.india.nse import parse_announcements as nse_parse

# (category, subcategory, subject, expected doc_type, expected tag or None)
CASES = [
    ("Outcome of Board Meeting", None, "Craftsman Automation Limited has submitted to the Exchange, the financial "
     "results for the period ended September 30, 2026.", "results", "results"),
    ("Result", "Financial Results", "Outcome Of The Board Meeting Held On 28Th October, 2026 Pursuant To Regulation 30",
     "results", "results"),
    ("Board Meeting Intimation", None, "CRAFTSMAN AUTOMATION LIMITED has informed the Exchange about Board Meeting to "
     "be held on 28-Oct-2026 to consider and approve the Half Yearly Unaudited Financial results", "board_meeting",
     "board_meeting_intimation"),
    ("Board Meeting", "Board Meeting", "Board Meeting Intimation for Notice Of The Board Meeting To Be Held On A",
     "board_meeting", "board_meeting_intimation"),
    ("Outcome of Board Meeting", None, "Outcome of Board Meeting held on December 10, 2026.", "board_meeting",
     "board_outcome"),
    ("Analysts/Institutional Investor Meet/Con. Call Updates", None,
     "Craftsman Automation Limited has informed the Exchange about Transcript", "transcript", "earnings_call"),
    ("Analysts/Institutional Investor Meet/Con. Call Updates", None,
     "Craftsman Automation Limited has informed the Exchange about Link of Recording", "concall_audio", "earnings_call"),
    ("Analysts/Institutional Investor Meet/Con. Call Updates", None,
     "Craftsman Automation Limited has informed the Exchange about Outcome", "other", "analyst_meet"),
    ("Company Update", "Analyst / Investor Meet", "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - "
     "Intimation", "other", "analyst_meet"),
    ("Investor Presentation", None, "Craftsman Automation Limited has informed the Exchange about Investor Presentation",
     "presentation", "investor_presentation"),
    ("Clarification - Financial Results", None, "The Exchange has sought clarification from the company with respect "
     "to the financial results", "other", "results_clarification"),
    ("Reasons for Delayed/Non-submission of Financial Results", None, "Reasons for delay in submission of financial "
     "results", "other", "results_delay"),
    ("Credit Rating", None, "Arvind Fashions Limited has informed the Exchange about Credit Rating", "rating_rationale",
     "rating"),
    ("Credit Rating- Revision", None, "LLOYDS ENGINEERING WORKS LIMITED has informed the Exchange about Credit Rating "
     "upgradation.", "rating_rationale", "rating_upgrade"),
    ("Company Update", "Credit Rating", "Announcement under Regulation 30 (LODR)-Credit Rating", "rating_rationale",
     "rating"),
    ("Monitoring Agency Report", None, "Pursuant to Regulation 32(6) ... monitoring agency report issued by CARE "
     "Ratings Limited", "other", "use_of_proceeds"),
    ("Resignation of Statutory Auditor", None, "Ashapura Intimates Fashion Limited has informed the Exchange about "
     "Resignation of Statutory Auditor", "reg30_event", "auditor_resignation"),
    ("General Updates", None, "Appointment of M/s ABC & Co. as Secretarial Auditor of the Company", "reg30_event",
     "auditor_appointment"),
    ("Resignation of Director/KMP/SMP", None, "Prime Focus Limited has informed the Exchange about Resignation of "
     "Director/KMP/SMP", "reg30_event", "director_resignation"),
    ("Resignation", None, "Vishnu Prakash R Punglia Limited has informed the Exchange regarding Resignation of Mr X as "
     "Independent Director", "reg30_event", "independent_director_resignation"),
    ("Cessation", None, "Godrej Consumer Products Limited has informed the Exchange regarding Cessation of Mr Vishal "
     "Kedia as Chief Financial Officer", "reg30_event", "cfo_change"),
    ("Cessation", None, "Parin Enterprises Limited has informed the Exchange regarding Cessation of Mrs Binika Jalpesh "
     "Chudasama as Company Secretary", "reg30_event", "cs_change"),
    ("Company Update", "Change in Management", "Announcement under Regulation 30 (LODR)-Change in Management",
     "reg30_event", "kmp_change"),
    ("Company Update", "Resignation of Company Secretary / Compliance Officer", "Announcement under Regulation 30 "
     "(LODR)-Resignation of Company Secretary / Compliance Officer", "reg30_event", "kmp_resignation"),
    ("Appointment", None, "BEML Limited has informed the Exchange regarding Appointment of Mr Akhilesh Kumar as "
     "Director (Finance) of the company", "reg30_event", "kmp_change"),
    ("Bagging/Receiving of orders/contracts", None, "Rossell Techsys Limited has informed the Exchange regarding "
     "receipt of order from an overseas customer", "reg30_event", "order_win"),
    ("Others", None, "Announcement under Regulation 30 (LODR) - Bagging/receiving of order(s) or contract(s)",
     "reg30_event", "order_win"),
    ("Acquisition", None, "TVS Motor Company Limited has informed the Exchange about Acquisition", "reg30_event",
     "acquisition"),
    ("Amalgamation/Merger", None, "The Ramco Cements Limited has informed the Exchange about Effective date of Scheme "
     "of Amalgamation", "reg30_event", "merger"),
    ("Demerger", None, "HFCL Limited has informed the Exchange about Demerger", "reg30_event", "merger"),
    ("Sale or disposal", None, "Bharat Forge Limited has informed the Exchange about Sale or disposal", "reg30_event",
     "divestment"),
    ("Corporate Insolvency Resolution Process", None, "Shirpur Gold Refinery Limited has informed the Exchange about "
     "Corporate Insolvency Resolution Process", "reg30_event", "insolvency"),
    ("Action(s) taken or orders passed", None, "Kalpataru Projects International Limited has informed the Exchange "
     "about Action(s) taken or orders passed", "regulatory_order", "regulatory_action"),
    ("Pendency of Litigation(s)/dispute(s) or the outcome impacting the Company", None, "Cummins India Limited has "
     "informed the Exchange about Pendency of Litigation(s)", "reg30_event", "litigation"),
    ("Commencement of commercial production/operations", None, "Craftsman Automation Limited has informed the Exchange "
     "about Commencement of commercial production/operations", "reg30_event", "capacity_expansion"),
    ("Qualified Institutional Placement", None, "Craftsman Automation Limited has informed the Exchange about "
     "qualified Institutional Placement", "reg30_event", "fund_raising"),
    ("Buyback", None, "Sukhjit Starch & Chemicals Limited has informed the Exchange about the Letter of Offer for the "
     "Buyback.", "offer_document", "buyback"),
    ("Shareholders meeting", None, "Craftsman Automation Limited has informed the Exchange regarding Notice of Annual "
     "General Meeting to be held on July 23, 2026", "agm_notice", "agm"),
    ("Shareholders meeting", None, "Craftsman Automation Limited has submitted the Exchange a copy Srutinizers report "
     "of Annual General Meeting", "other", "voting_results"),
    ("General Updates", None, "Craftsman Automation Limited has informed the Exchange about Business Responsibility "
     "and Sustainability Report", "annual_report", "brsr"),
    ("Annual Report", None, "Annual Report for the financial year 2025-26", "annual_report", "annual_report"),
    ("Copy of Newspaper Publication", None, "Craftsman Automation Limited has informed the Exchange about Copy of "
     "Newspaper Publication", "other", "newspaper_publication"),
    ("Trading Window", None, "Trading Window closure pursuant to SEBI (PIT) Regulations", "other", "trading_window"),
    ("Spurt in Volume", None, "The Exchange has sought clarification on spurt in volume", "other",
     "exchange_clarification"),
    ("Disclosure under SEBI Takeover Regulations", None, "Srinivasan Ravi has Submitted to the Exchange a copy of "
     "Disclosure under Regulation 31(4)", "other", "sast_disclosure"),
    ("Related Party Transactions", None, "Disclosure of related party transactions for the half year ended September "
     "30, 2026", "rpt_disclosure", "related_party"),
    ("ESOP/ESOS/ESPS", None, "Allotment of equity shares under the Employee Stock Option Scheme", "other", "esop"),
    ("Press Release", None, "Press release on the launch of a new product", "other", "press_release"),
]


@pytest.mark.parametrize("category,subcategory,subject,doc_type,tag", CASES)
def test_real_lines(category, subcategory, subject, doc_type, tag):
    got_type, conf, tags = classify_announcement(
        {"category": category, "subcategory": subcategory, "subject": subject})
    assert got_type == doc_type, (got_type, tags)
    assert 0 < conf <= 0.98
    if tag:
        assert tag in tags, tags


def test_unknown_is_other_with_low_confidence():
    assert classify_announcement({"category": None, "subject": "Something else"}) == ("other", 0.3, [])


def test_samples_mostly_classified(jload):
    recs = nse_parse(jload("nse", "announcements.json")) + nse_parse(jload("nse", "announcements_CRAFTSMAN.json"))
    recs += bse_parse(jload("bse", "announcements.json"), {})[0]
    types = collections.Counter(classify_announcement(r)[0] for r in recs)
    assert types["results"] >= 4 and types["transcript"] >= 3 and types["presentation"] >= 5
    low = [r for r in recs if classify_announcement(r)[1] < 0.5]
    assert len(low) / len(recs) < 0.35  # mostly "General Updates" without a clear subject
