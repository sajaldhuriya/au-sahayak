"""Offline language signals for routing only. No product facts or answer lookup."""
import re
import unicodedata

from app.graph.conversation import conversation_kind

# Unicode \b splits Devanagari vowel signs. Keep combining marks with their words.
def normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(
        c if c.isalnum() or unicodedata.category(c).startswith("M") else " "
        for c in text).split())


BANK = frozenset("""
au एयू एयु बैंक बैंकों बैंकिंग खाता खाते खातों अकाउंट अकाउंट्स बचत जमा सावधि आवर्ती
निकासी भुगतान लेनदेन चेक चेकबुक पासबुक ब्याज शुल्क चार्ज चार्जेस बैलेंस शेषराशि
कर्ज ऋण लोन किश्त किस्त ईएमआई गिरवी ओवरड्राफ्ट डिपॉजिट एफडी आरडी कार्ड डेबिट क्रेडिट
केवाईसी केवाइसी नॉमिनी नामांकन शाखा शाखाओं लॉकर लॉकरों कार्डों ऋणों खाताधारक एटीएम यूपीआई एनईएफटी आरटीजीएस
आईएमपीएस आईएफएससी फास्टैग एनआरआई एनआरई एनआरओ बीएसबीडीए
khata khaata khaate khaton bachat byaaj byaj jama nikasi bhugtan
kist kisht karz udhaar shakha shulk rakam bank banks banking netbanking savings
account accounts acct accnt txns txn deposits deposit depositor depositors debit credit
atm upi imps rtgs neft ifsc kyc ekyc rekyc cif cibil fastag nri nre nro bsbda
fd fds rd rds amb aqb emi emis locker lockers cheque cheques chequebook
overdraft overdrafts loan loans mortgage collateral repayment foreclosure
nominee nomination remittance passbook cardholder cardholders chargeback
forex swiftcode payee beneficiary beneficiaries ombudsman
""".split())

# Generic terms need another signal or dialogue context.
WEAK = frozenset("""
accounting branch branches balance minimum rates rate tenure annual monthly quarterly
fees fee charge charges penalty interest transfer transaction transactions limit limits
payment payments documents document eligibility eligible proof renewal close closure
opening complaint grievance dispute joint holders holder rent card cards scheme schemes
दर दरें दरों सालाना न्यूनतम मासिक अवधि दस्तावेज पात्रता जुर्माना शिकायत शिकायतों सीमा
किराया बंद खोलना खोलने पैसा पैसे हस्ताक्षर मंजूरी ब्याजदर
khulwana kholna khulega lagega kitna kitni shikayat khate paisa paise
renew renewals contractual clause clauses docs benefits धाराएं धारा राशि नवीनीकरण चुकाने
पहचान पते प्रमाण पासपोर्ट
""".split())
FOLLOW = frozenset("""
it its them those both these that this same one instead also another cheaper
iska iski isme ismein uska uski usme dono bhi wala wali aur
इस इसका इसकी इसमें उस उसमें दोनों कौनसी वही और भी इनके उनकी इसे उसे उसपे उसको वह
""".split())
OTHER = frozenset("""
cricket football weather movie movies recipe recipes poem sports coding python
llm llms chatgpt jokes joke horoscope politics क्रिकेट मौसम फिल्म कविता रेसिपी
""".split())
UNRELATED = re.compile(
    r"\b(?:social media|instagram|gmail|facebook|github|gaming|email|google) accounts?\b|"
    r"\b(?:playing|birthday|greeting|graphics|report|sim|memory) cards?\b|"
    r"\b(?:river bank|work life balance|credit scene|phone charge|college fees|school fees)\b")
ASK = {
    "hi": "आप AU बैंक के किस खाते, कार्ड या सेवा के बारे में पूछ रहे हैं?",
    "hinglish": "Aap AU Bank ke kis account, card ya service ke baare mein pooch rahe hain?",
    "en": "Which AU Bank account, card or service do you mean?",
}


def small_talk(text):
    simple = re.sub(r" (?:ji|जी|waise|please|au sahayak|here)$", "", text)
    simple = re.sub(r"^(?:hi+|hy|hey+|hello|namaste|नमस्ते) ", "", simple)
    kind = conversation_kind(simple)
    if kind:
        return kind
    if re.fullmatch(r"(?:what|how) can you help(?: me)?(?: do| with)?"
                    r"|(?:आप|तुम) (?:मेरी )?(?:कैसे|किस तरह|क्या) मदद कर सकत[ेी] (?:हैं|हो)", simple):
        return "capabilities"
    if re.fullmatch(r"(?:आप|तुम) (?:कहाँ|कहां) से (?:हैं|हो)"
                    r"|(?:आपका|तुम्हारा) (?:घर|शहर) (?:किस शहर में|कहाँ|कहां) है", simple):
        return "identity"
    first, _, rest = simple.partition(" और ")
    if rest and conversation_kind(first) == "identity" and "मदद" in rest and "किस बैंक" in rest:
        return "identity"


def outside(text):
    words = set(text.split())
    return not (words & (BANK - {"bank", "account", "accounts", "बैंक"})) and bool(
        UNRELATED.search(text) or words & OTHER)


def signals(text):
    words = set(text.split())
    phrase = re.search(r"\b(?:working capital|credit line|fixed income|proof of address|ए यू)\b", text)
    return bool(words & BANK or phrase), len(words & WEAK)


def follow_up(text):
    words = text.split()
    return len(words) <= 12 and (bool(set(words) & FOLLOW) or
                                 bool(re.search(r"^(?:and |for |what about |how about |under |और |कितन)"
                                                r"|\b(?:which|konsa|kaunsa|usko|कौन)\b", text)))


def previous_topic(state):
    # Never search past a new user topic to resurrect an older one.
    previous = next((t["content"] for t in reversed(state.chat_history[-6:])
                     if t.get("role") == "user" and t.get("content")
                     and conversation_kind(t["content"]) not in {"thanks", "acknowledgement"}),
                    state.prior_query)
    if previous:
        text = normalize(previous)
        strong, count = signals(text)
        if not outside(text) and (strong or count >= 2 or set(text.split()) & {"card", "cards", "balance"}):
            return previous
    return state.product_context
