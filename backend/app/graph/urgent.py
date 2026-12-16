"""Emergency policy with a narrow read-only lookup of indexed AU evidence."""
import re
import sqlite3
from pathlib import Path

from app.graph.state import AgentState, CitationItem
from app.guardrails.incident import Incident

REPORT_URL = "https://www.au.bank.in/report-unauthorised-transactions"
SAFETY_URL = "https://www.au.bank.in/safe-banking/fraud-and-scam"

# Only general protective instructions are static. Never invent a phone
# number or claim that a report, block or support ticket has been filed.
POLICY = {
    "en": {
        "device": "Use another trusted device. Ask your network provider to block the SIM immediately and ask AU Bank to secure mobile banking.",
        "card": "Ask AU Bank to block the missing card immediately.",
        "scam": "Stop the interaction. Do not open links, install apps or share your screen.",
        "fraud": "Stop contact with the sender and secure your account from a trusted device.",
        "report": "Contact AU Bank now to report the incident and any unfamiliar transactions. Do not wait for a chat reply. Never share an OTP, PIN, CVV or password. I cannot block access or file a report here.",
        "call": "AU customer care",
        "link": "Report to AU Bank",
    },
    "hi": {
        "device": "किसी दूसरे सुरक्षित डिवाइस से अपने मोबाइल ऑपरेटर को तुरंत सिम बंद करने और AU बैंक को मोबाइल बैंकिंग सुरक्षित करने के लिए कहें।",
        "card": "गुम हुए कार्ड को तुरंत ब्लॉक करने के लिए AU बैंक से कहें।",
        "scam": "बातचीत रोक दें। लिंक न खोलें, ऐप इंस्टॉल न करें और स्क्रीन शेयर न करें।",
        "fraud": "संदिग्ध व्यक्ति से संपर्क रोकें और सुरक्षित डिवाइस से अपना खाता सुरक्षित करें।",
        "report": "घटना और किसी भी अनजान लेनदेन की सूचना अभी AU बैंक को दें। चैट के जवाब का इंतज़ार न करें। OTP, PIN, CVV या पासवर्ड कभी साझा न करें। मैं यहाँ से खाता ब्लॉक या शिकायत दर्ज नहीं कर सकता।",
        "call": "AU ग्राहक सेवा",
        "link": "AU बैंक को रिपोर्ट करें",
    },
    "hinglish": {
        "device": "Doosre trusted device se mobile operator ko turant SIM block karne aur AU Bank ko mobile banking secure karne ko kahein.",
        "card": "Gum hua card turant block karne ke liye AU Bank se kahein.",
        "scam": "Baat rok dein. Link na kholein, app install na karein aur screen share na karein.",
        "fraud": "Suspicious person se contact rok dein aur trusted device se account secure karein.",
        "report": "Incident aur koi bhi unknown transaction abhi AU Bank ko report karein. Chat ka wait na karein. OTP, PIN, CVV ya password kabhi share na karein. Main yahan se block ya report nahi kar sakta.",
        "call": "AU customer care",
        "link": "AU Bank ko report karein",
    },
}


def emergency_evidence(path: Path, incident: Incident) -> tuple[list[CitationItem], str]:
    from contextlib import closing

    if not isinstance(path, Path) or not path.is_file():
        return [], ""
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            rows = db.execute(
                "SELECT url, sub_topic, full_text FROM parent_chunks "
                "WHERE url=base_url AND base_url IN (?, ?) ORDER BY sub_topic LIMIT 30",
                (REPORT_URL, SAFETY_URL),
            ).fetchall()
    except (sqlite3.Error, OSError):
        return [], ""
    citations = []
    numbers = set()
    for url, section, body in rows:
        if not body or not section:
            continue
        if url == SAFETY_URL and incident == "scam" and "otp" in body.lower():
            citations.append(CitationItem(title="AU Bank fraud prevention", url=url, sub_topic=section))
        if url != REPORT_URL or not section.lower().startswith("report unauthorised transactions"):
            continue
        if not re.search(r"report.*?unauthorised transactions.*?call", body, re.I):
            continue
        citations.append(CitationItem(title="AU Bank reporting instructions", url=url, sub_topic=section))
        # Extract only the official customer-care field. Never use a
        # number from the question, an arbitrary PDF or a search snippet.
        match = re.search(r"customer care toll free number:\s*(1800(?:[ -]?[0-9]){7,8})(?![0-9])", body, re.I)
        if match:
            numbers.add(match[1])
    return citations, numbers.pop() if len(numbers) == 1 else ""


def urgent_response(state: AgentState, path: Path) -> dict:
    incident = state.incident
    assert incident is not None
    policy = POLICY.get(state.language, POLICY["en"])
    citations, phone = emergency_evidence(path, incident)
    text = f"{policy[incident]}\n\n{policy['report']}"
    if phone:
        text += f"\n\n{policy['call']} · {phone}"
    text += f"\n\n[{policy['link']}]({REPORT_URL})"
    return dict(answer=text, citations=citations, diagnostic_turn_count=0, diagnostic_notes=[],
                offer_support_choice=False, answer_source="local_excerpt" if citations else "local_prompt")
