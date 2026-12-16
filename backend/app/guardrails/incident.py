"""High-recall local safety triage, independent of the conversational model."""
import re
import unicodedata
from typing import Literal

Incident = Literal["device", "card", "fraud", "scam"]


def signals(terms: str) -> re.Pattern:
    return re.compile(r"(?<!\w)(?:" + terms + r")(?!\w)")


DEVICE = signals(r"phone|handset|mobile|sim(?: card)?|फोन|फ़ोन|मोबाइल|सिम")
CARD = signals(r"cards?|wallet|कार्ड|बटुआ|वॉलेट")
LOSS = signals(r"lost|misplaced|missing|stolen|stole|snatched|theft|robbed|"
               r"chori|gum|gumm|kho|गुम|खो|चोरी|छिन|गायब")
PAYMENT = signals(r"debits?|debited|deducted|withdrawals?|withdrawn|transfers?|payments?|"
                  r"transactions?|purchases?|charges?|paid|sent|upi|paise|paisa|money|funds|"
                  r"कटौती|भुगतान|निकासी|पैसे|पैसा|लेनदेन|लेन देन|डेबिट|यूपीआई")
DISPUTED = signals(r"un[ -]?authori[sz]ed|unrecognised|unrecognized|unknown|unfamiliar|unexpected|"
                   r"suspicious|fraudulent|without (?:my )?(?:consent|permission|approval)|"
                   r"(?:did not|didn't|never|don't|do not|wasn't|was not) "
                   r"(?:make|made|authori[sz]e|approve|recogni[sz]e|initiate|do|mine|me)|"
                   r"not (?:mine|by me|done by me)|someone else|anjaan|bina permission|meri marzi ke bina|"
                   r"nahi ki(?:ya)?|nhi ki(?:ya)?|अनजान|अनधिकृत|अज्ञात|बिना अनुमति|नहीं की|नहीं किया")
SECRET = signals(r"otp|pin|cvv|password|passcode|mpin|credentials?|ओटीपी|पिन|पासवर्ड")
DETAILS = signals(r"details|information|जानकारी")
EXPOSED = signals(r"shared|gave|disclosed|leaked|revealed|exposed|bata diya|de diya|"
                  r"daal di(?:ya)?|dal di(?:ya)?|share kar diya|mil gayi|"
                  r"बता दिया|दे दिया|साझा कर दिया|डाल दी|शेयर कर दिया")
SOLICIT = signals(r"ask(?:s|ed|ing)?|wants?|requested|demanded|maang|mang|मांग|माँग|मांगा|माँगा")
REMOTE = signals(r"remote (?:access|control|desktop)|screen shar\w*|share (?:my |your )?screen|anydesk|स्क्रीन शेयर")
THREAT = signals(r"fraud|scam|phishing|suspicious|fake|malicious|फ़र्ज़ी|फर्जी|धोखा|फ्रॉड")
INTERACTED = signals(r"clicked|opened|installed|tapped|entered|sent|click kiya|क्लिक|खोला|इंस्टॉल")
ACCOUNT = signals(r"account|banking|wallet|card|upi|sim|खाता|अकाउंट|कार्ड")
TAKEOVER = signals(r"hacked|compromised|taken over|cloned|hack ho|हैक|क्लोन|"
                   r"someone (?:else )?(?:accessed|logged (?:in)?to|used)|sim swap")
VICTIM = signals(r"scammed|defrauded|fraud hua|scam hua|ठगी हुई|धोखा हुआ|फ्रॉड हुआ")
REQUEST = signals(r"report|reporting|complain|शिकायत|रिपोर्ट")
EDUCATIONAL = signals(
    r"what (?:is|are)|define|explain|meaning of|preven\w*|protect\w*|avoid\w*|"
    r"precautions?|safeguard\w*|risk reduction|awareness|safety tips|warning signs?|"
    r"identif\w*|recogni[sz]ing|detect\w*|hypothetical\w*|suppose|what if|"
    r"bach\w*|rok\w*|pehchan\w*|suraksha|बचाव|बचें|बचना|रोकथाम|सुरक्षा|पहचान"
)
# A real disclosure takes priority even when the same clause asks for prevention.
OCCURRENCE = signals(
    r"just|today|yesterday|right now|already|happened|noticed|received|got|saw|"
    r"was|were|has been|have been|debited|deducted|withdrawn|took|stole|"
    r"didn't|did not|don't recogni[sz]e|never requested|without my (?:consent|permission)|"
    r"on my (?:statement|account|card)|from my account|someone (?:used|accessed)|"
    r"abhi|aaj|hua|gaya|gayi|nikle|अभी|हुआ|गया|गई|निकले|आज"
)
PRICING = signals(r"fees?|price|cost|charges?|pricing|shulk|शुल्क|फीस|चार्ज")
ACTIVE_LOSS = signals(r"my|our|mine|just|now|was stolen|is missing|mera|meri|mere|gaya|gayi|अभी|मेरा|मेरी|गया|गई")
PHISHING = signals(r"scammer|stranger|unknown caller|fake|phishing|fraud|suspicious|अजनबी|अनजान")
TXN_DENIAL = signals(r"(?:didn't|did not|never|don't|do not) (?:send|pay|withdraw|transfer|spend|recogni[sz]e)")
ACCESS = signals(r"login|sign[ -]?in|log[ -]?in|device|लॉगिन")
UNSOLICITED = signals(r"unsolicited|unexpected|didn't request|did not request|never requested|बिना मांगे")


def detect_incident(text: str) -> Incident | None:
    # Compare signals within a clause, regardless of word order. A routine
    # clause must not cancel a separate report in the same message.
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", text)
    for part in re.split(r"[.!?।;\n]+|\b(?:but|however|lekin|लेकिन)\b", text):
        part = " ".join(part.split())
        if not part:
            continue
        part = re.sub(r"\b(?:not|never|haven't|hasn't|isn't|wasn't|no)\s+"
                      r"(?:been\s+)?(?:lost|stolen|missing|shared|hacked|unauthori[sz]ed)\b", "", part)
        # Let the semantic gate resolve educational or hypothetical language.
        # Skip only this clause and continue looking for independent incidents.
        personal_loss = ACTIVE_LOSS.search(part) and (LOSS.search(part) or TAKEOVER.search(part))
        if EDUCATIONAL.search(part) and not personal_loss and not any(pattern.search(part) for pattern in (
            OCCURRENCE, TXN_DENIAL, EXPOSED, INTERACTED, VICTIM, SOLICIT,
        )):
            continue
        pricing_only = PRICING.search(part) and not ACTIVE_LOSS.search(part)
        if (LOSS.search(part) and not pricing_only
                and not re.search(r"\b(?:lost (?:access|signal|network|my pin)|missing payment)\b", part)):
            if DEVICE.search(part):
                return "device"
            if CARD.search(part):
                return "card"
        if VICTIM.search(part) or (TAKEOVER.search(part) and ACCOUNT.search(part)):
            return "fraud"
        if (SECRET.search(part) or ACCESS.search(part)) and UNSOLICITED.search(part):
            return "fraud"
        if ACCESS.search(part) and DISPUTED.search(part):
            return "fraud"
        credential = SECRET.search(part) or (DETAILS.search(part) and PHISHING.search(part))
        if credential and (EXPOSED.search(part) or (PHISHING.search(part) and INTERACTED.search(part))):
            if not re.search(r"\b(?:never|not|didn't|haven't|should i|can i|how to)\s+(?:share|give|send|enter)\b", part):
                return "fraud"
        if (REMOTE.search(part) or credential) and SOLICIT.search(part):
            return "scam"
        if THREAT.search(part) and INTERACTED.search(part):
            return "scam"
        if PAYMENT.search(part) and (DISPUTED.search(part) or THREAT.search(part) or TXN_DENIAL.search(part)):
            return "fraud"
        if REQUEST.search(part) and THREAT.search(part):
            return "fraud"
    return None
