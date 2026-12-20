"""Local banking search vocabulary. This module never generates customer answers."""
from dataclasses import dataclass
import re
import unicodedata

# Phrase-level translations take precedence over their components. Preserve unknown
# product labels, numeric conditions and negation in the original search branch.
_VOCAB = """
AU=एयू|एयु
bank=बैंक|बैंकों
banking=बैंकिंग
account=खाता|खाते|खातों|अकाउंट|khata|khaata|khate
savings=बचत|सेविंग्स|bachat
current=चालू|करंट
joint=संयुक्त|जॉइंट|जॉइंटली|जॉइन्‍ट
fixed deposit=सावधि जमा|एफडी|एफ डी|फिक्स्ड डिपॉजिट
recurring deposit=आवर्ती जमा|आरडी|आर डी
deposit=जमा|डिपॉजिट|jama
withdrawal=निकासी|nikasi
balance=बैलेंस|शेष राशि|शेषराशि|बैलन्स
average=औसत
minimum=न्यूनतम|कम से कम|kam se kam
maximum=अधिकतम|ज्यादा से ज्यादा
amount=राशि|रकम|rakam
interest=ब्याज|ब्याज़|byaj|byaaj
rate=दर|दरें
tenure=अवधि
annual=सालाना|वार्षिक|har saal
monthly=मासिक|हर महीने
daily=रोज|रोज़|दैनिक|roz
day=दिन|din
night=रात|raat
weekend=सप्ताहांत|वीकेंड
saturday=शनिवार|shanivar
sunday=रविवार|ravivar
operating hours=चलती|खुली|चालू रहती
today=आज|aaj
tomorrow=कल|kal
submit=भरूं|भरूँ|bharun|bharu
key=चाबी|chaabi|chabi
lock=ताला|taala
lost=खो दी|खो गया|गुम|गुम हो|kho gaya|kho di
repair=ठीक कराने|मरम्मत
cost=खर्च|खर्चा|kharcha
inform=बताऊँ|बताएं|बताऊं|bataun
share=बताना|बताऊं क्या|batana
call=कॉल
OTP=ओटीपी|ओ टी पी
officer=अधिकारी
screen=स्क्रीन
displayed=दिख रहा|दिखाई|dikh raha
name=नाम|naam
different=अलग|alag
replace=बदल|बदलना|badal|badalna
new=नया|नई|naya|nayi
sent=भेजा|bheja
ask=मांग|माँग|maang
if=अगर|agar
one=ek
two accounts=do accounts
years=साल|वर्ष|saal
age=उम्र|आयु
kids=बच्चे|बच्चों|बच्चे का|बच्ची|बेटी|बेटा|बच्चा|bachchon
Vikas=विकास
digital=डिजिटल
credit=क्रेडिट
debit=डेबिट
card=कार्ड|कार्डों
loan=ऋण|लोन|कर्ज|कर्ज़|कर्ज़|karz
home=गृह|होम
education=शिक्षा|एजुकेशन|पढ़ाई|पढाई|padhai
personal=पर्सनल|व्यक्तिगत
gold=सोना|गोल्ड|स्वर्ण
vehicle=वाहन|गाड़ी
collateral=गिरवी|गिरवी रखना|girvi
guarantor=गारंटर|जमानतदार
overdraft=ओवरड्राफ्ट
payment=भुगतान|पेमेंट|bhugtan
transaction=लेनदेन|लेन-देन|ट्रांजैक्शन
transfer=ट्रांसफर|अंतरण
failed=असफल|विफल|फेल
impact=असर|प्रभाव
charges=शुल्क|चार्ज|चार्जेस|shulk
fee=फीस|फ़ीस
processing=प्रोसेसिंग|प्रसंस्करण
documentation fees=दस्तावेज शुल्क|दस्तावेज़ शुल्क
documents=दस्तावेज़|दस्तावेज|कागज़|कागज|दस्तावेजों|दस्तावेज़ों
limit=सीमा|लिमिट
penalty=जुर्माना
required=ज़रूरी|जरूरी|आवश्यक|अनिवार्य|चाहिए|zaroori|jaruri|chahiye
eligibility=पात्रता|योग्यता
available=उपलब्ध|मिल|मिलता|मिलती|milegi|milega|mil|milta|milti
open=खोल|खोलें|खोले|खोलिए|खोलने|खोलना|खुल|खुलवा|khulwa|khol|kholna|khul|khole|kholen|kholu|kholun|khulwaun|khulwaye
close=बंद|बन्द|band
apply=आवेदन|अप्लाई
check=देखना|देख|देखूँ|देखूं|जाँच|जांच|चेक|देखें|पता
use=उपयोग|इस्तेमाल|इस्तेमाल कर
pay=भुगतान कर|भर|चुकाना
start=शुरू|शुरुआत
bill=बिल|बिलों
branch=शाखा|ब्रांच
locker=लॉकर
ATM=एटीएम
UPI=यूपीआई
PIN=पिन
KYC=केवाईसी
Aadhaar=आधार
app=ऐप|एप|एप्लिकेशन
video=वीडियो
online=ऑनलाइन
mobile=मोबाइल
business=बिजनेस|बिज़नेस|बिज़नेस
net banking=नेट बैंकिंग|नेटबैंकिंग
FASTag=फास्टैग|फास्ट टैग
recharge=रिचार्ज
menu=मेन्यू|मेनू
wallet=वॉलेट|वालेट
Bharat Connect=भारत कनेक्ट
PM=पीएम|प्रधानमंत्री
Vishwakarma=विश्वकर्मा
scheme=योजना
WhatsApp=व्हाट्सएप|व्हाट्सऐप
service=सेवा|सेवाएं|सर्विस
customer=ग्राहक
support=सहायता|मदद
complaint=शिकायत
fraud=धोखाधड़ी|फ्रॉड
refund=रिफंड|वापसी
wrong=गलत
block=ब्लॉक
number=नंबर|संख्या
money=पैसे|पैसा|धन|पैसों|paise|paisa
receive=मिलेंगे|आए|मिले|आएगा|aayega|mila
home=घर|ghar
valid=चलेगा|chalega
keep=रख|rakhna
accept=स्वीकार|मंजूर
phone=फोन|फ़ोन
missed call=मिस्ड कॉल
renewal=नवीनीकरण|रिन्यूअल
senior citizen=वरिष्ठ नागरिक
send=भेज|भेजना|भेजें
request=अनुरोध
activate=चालू करना|सक्रिय
register=पंजीकरण|रजिस्ट्रेशन
tax=कराधान|टैक्स
penalty=दंड|पेनल्टी
premature=समय से पहले
statement=स्टेटमेंट|विवरण
payment=पेमेंट|पेमेंट्स
cancel=रद्द
duplicate=दोहरा|दूसरी बार
time=समय|टाइम
before=पहले|पहले से|pehle
after=बाद|baad
without=बिना|bina
not=नहीं|नही|न|मत|nahi|nahin|nhi|mat
two=दो
one=एक
again=फिर से|दोबारा|phir se|dobara
same=एक ही
interest payout=ब्याज भुगतान|ब्याज का भुगतान
monthly=प्रति माह|हर महीने|मासिक|har mahine|har mahina
quarterly=तिमाही|हर तिमाही
annual=वार्षिक|सालाना|saalana
maturity=परिपक्वता|मैच्योरिटी
different=अलग|अलग-अलग|alag
verify=सत्यापित|जांचें|जाँचें
address=पते|एड्रेस
lost=खो दी|खो गया|गुम|खोई|gum
change=बदल|बदलना|बदलें|badal|badalna
delivery=डिलीवरी|वितरण
linked=जुड़ा|जुड़े|लिंक्ड
weekend=सप्ताहांत|वीकेंड
also=भी|bhi
or=या|ya
and=और|aur
"""
def _normal(s):
    return unicodedata.normalize("NFKC", s).casefold().replace("\u200d","").replace("\u200c","")

_TERMS = {}
for _row in _VOCAB.strip().splitlines():
    _word, _variants = _row.split("=")
    for _variant in _variants.split("|"):
        _TERMS[_normal(_variant)] = _word
_FILLER = set(_normal("""
है हैं हूँ हूं हो होता होती होते हुई गया गई गए जाएगा होगी होगा सकता सकते सकती
का की के को में मैं मुझे मेरा मेरी अपने इसे इससे उसे उसके इसका इस यह लिए से पर
कर करें कैसे किस कौन कब क्या कितने कितना कितनी कौनसे कहाँ कहां तो तक रखना मैंने किसे देगा करने अपना
चाहता तैयार रखूँ लगते लगता होगी होगा पड़ेगा पड़ता जाता अपनी अपने करें करूँ कुछ हुए होना मेरे कृपया
hai hain ho hu hun hota hoti tha ka ke ki ko mein me par pe kya kar karu karun kisi ne toh hi jayega lene
karo kaise kaha kahan kitna kitni kitne liye mujhe mera meri mere wala wali
batao sakta sakti sakte padega hoga gaya hua uske iske ise uski kyu kyun se kis kiya raha karne hona
""").split())
_CUES = (
    (r"कहाँ|कहां|\bkahan?\b", "where"),
    (r"कैसे|\bkaise\b", "how"),
    (r"कितन|कितन[ाीे]|\bkitn[aei]\b", "how much"),
    (r"कब|\bkab\b", "when"),
    (r"कौन|\bkis\b", "which"),
    (r"क्यों|\bkyu[n]?\b", "why"),
    (r"सकत|\bsakt[aei]\b", "can I"),
    (r"क्या|\bkya\b", "what"),
)
_ROMAN = re.compile(r"\b(?:kya|kaise|kahan?|karo|karu[n]?|hai[n]?|kitn[aei]|liye|milta|nahi[n]?|chahiye|batao|sakt[aei]|hoga|kyun?|mujhe|khata|bachat|hota|khaata|padega|uske|iske|shanivar|ravivar|aaj|raat|badalna)\b",re.I)
_DEV = re.compile(r"[\u0900-\u0963]")
_ANAPHORA = re.compile(r"\b(?:it|its|that|them|these|those|this|also|uske|iske|usey|uski|bhi)\b|उसके|इसका|उसे|उसकी|उसमें|इसके|भी")
_SWITCH = re.compile(r"\b(?:instead|forget|different|another topic|switch|actually|other question|rather)\b|छोड़|दूसरा")
_TOPIC = re.compile(r"\b(?:loan|deposit|account|fastag|upi|locker|insurance|mortgage|pension|forex|fd|rd|bsbda|emi|credit card)\b",re.I)
_SYNONYMS = (
    (r"\b(?:study|student|educational) loans?\b", "education loan"),
    (r"\b(?:fd|fds)\b", "fixed deposit"),
    (r"\brd\b", "recurring deposit"),
    (r"\bamb\b", "average monthly balance"),
    (r"\baqb\b", "average quarterly balance"),
    (r"\bca\b", "chartered accountant"),
    (r"\ba/c\b", "account"),
    (r"\btxn[s]?\b", "transaction"),
    (r"\bforeclose\b", "foreclosure"),
)

def local_english(text):
    """Translate search terms only. Preserve amounts, product identifiers and unknown words."""
    norm = _normal(text)
    if not (_DEV.search(norm) or _ROMAN.search(norm) or re.search(r"\b(?:ke liye|ki |ka |mein |ko |bhi |phir se|uske|ghar|aayega|bharna)\b",norm)):
        return text.strip()
    norm = norm.translate(str.maketrans("०१२३४५६७८९","0123456789"))
    words = re.findall(r"[a-z0-9\u0900-\u0963]+(?:[.,:/-][a-z0-9\u0900-\u0963]+)*%?|[₹$<>≤≥]", norm)
    tokens = []
    i = 0
    while i < len(words):
        for width in (3,2,1):
            if i+width > len(words):
                continue
            value = _TERMS.get(" ".join(words[i:i+width]))
            if value:
                tokens.append(value)
                i += width
                break
        else:
            if words[i] not in _FILLER:
                tokens.append(words[i])
            i += 1
    if not tokens or not any(re.search("[a-z]", t, re.I) for t in tokens):
        return text.strip()
    cue = next((v for pattern,v in _CUES if re.search(pattern,norm)),"")
    # Hindi and Hinglish usually put the object before the verb.
    # Keep product qualifiers in order and avoid rewriting negative clauses.
    if (cue=="how" and len(tokens)>=2 and tokens[-1] in {"open","close","check","activate","register","change","apply","send","pay"}
            and not set(tokens)&{"not","without","or","and","before","after"}):
        verb=tokens[-1]
        obj=" ".join(tokens[:-1])
        article=("an " if obj[0].lower() in "aeiou" else "a ") if verb=="open" else ""
        return "how to "+verb+(" for " if verb=="apply" else " ")+article+obj
    return " ".join([cue,*tokens]).strip()

def intent_terms(text):
    """Disambiguate the requested operation. Never infer the outcome."""
    def has(pattern):
        return re.search(r"\b(?:" + pattern + r")\b", text, re.I)
    if has("night|saturday|sunday|weekend|operating hours") and not has("overnight|charges?|rates?"):
        return "service availability timings working hours"
    if has("emi|instalments?|installments?|loan") and has("pay|repay|payment") and has("how|ways?|mode|method") and not has("schedule|when|due|late|much"):
        return "repayment modes methods"
    if has("fixed deposit|recurring deposit") and has("minimum") and not has("tenure|days?|interest|rate|period"):
        return "minimum deposit amount to open"
    if has("close|closure|withdraw|withdrawal") and has("early|before maturity|partway"):
        return "premature withdrawal restrictions exceptions"
    if has("monthly") and has("interest") and has("fixed deposit|quarterly"):
        return "monthly interest payout rates calculation"
    if has("debit[s]?|charged|deducted") and has("twice|two|double|second"):
        return "duplicate transaction dispute chargeback"
    if has("windscreen|windshield"):
        return "windshield replacement removal"
    if has("ordered|order|dispatched") and has("arrived|collect|delivered|received"):
        return "delivery address dispatch"
    if has("freeze|misplaced|temporarily") and has("card"):
        return "temporary block card"
    if has("nominee|nominate"):
        return "nomination facility individual eligibility" if has("own name|individual") else "nomination facility"
    if has("reactivate|reactivation|dormant|inoperative"):
        return "activation inoperative account charges" if has("cost|pay|fees?|charge") else "activation inoperative account"
    if has("at home|cannot travel|home collection"):
        return "doorstep banking services"
    if has("positive pay") and has("verify|today|when"):
        return "submission validation timing"
    if has("upi") and has("different|mismatch|wrong") and has("name"):
        return "beneficiary name verify safety"
    if has("share|ask|receive") and has("otp|pin|qr"):
        return "frauds safety precautions"
    if has("overseas|abroad|outside india"):
        return "location eligibility requirements"
    if has("missed call|missed-call") and has("linked|accounts|transactions"):
        return "missed call service eligibility"
    if has("locker") and has("lost|missing|stolen"):
        return "loss reporting expenses"
    if has("whatsapp") and has("number|registration"):
        return "WhatsApp banking registration"
    if has("kyc") and has("camera|device|laptop"):
        return "video banking requirements"
    if has("average monthly balance") and has("closing|opening|calculate|calculated"):
        return "AMB calculation"
    return ""


def expand(text):
    for pattern, replacement in _SYNONYMS:
        text = re.sub(pattern, replacement, text, flags=re.I)
    return re.sub(r"\ba education loan\b", "an education loan", text, flags=re.I)


def aspect_query(query):
    """Condense narrative requests for a second ranking of the same children.

    Only use vocabulary supported by the service and intent in the request.
    This query is a relevance signal, never a substitute for the user text.
    """
    focus = intent_terms(query)
    if not focus:
        return ""
    scope = re.findall(r"\b(?:whatsapp|mobile banking|internet banking|video banking|netbanking|"
                       r"upi|(?:credit|debit|prepaid) card|(?:fixed|recurring) deposit|"
                       r"tax[- ]sav(?:er|ing|ings)|locker|life certificate|pension|cheque|"
                       r"loan|account|card|senior citizen|business|nri|[0-9]+(?:[.,][0-9]+)*%?)\b",
                       query.split(" | ")[0], re.I)
    if not scope:
        return ""
    core = " ".join(dict.fromkeys(w.casefold() for w in scope))
    if "temporary block" in focus and "card" in core:
        return core + " temporarily block"
    if "availability" in focus and "banking" in query.lower():
        return core + " banking service availability hours"
    if "premature" in focus and "deposit" in core:
        return core + " premature redemption withdrawal exception"
    if "inoperative" in focus and "account" in core:
        return focus
    if "doorstep" in focus:
        return "doorstep banking " + core
    return ""


def retry_query(query, candidates):
    """One compact reformulation when the leading hits lack the requested aspect."""
    from app.retrieval.calibration import terms
    focus = intent_terms(query)
    if not focus:
        return ""
    aspect = terms(focus)
    main = query.removesuffix(" | " + focus)
    scope = re.findall(r"\b(?:[\w-]+ loan|(?:fixed|recurring) deposit|missed[ -]call|"
                       r"positive pay|(?:video|mobile|internet) banking|whatsapp|upi|fastag|"
                       r"locker|billpay|emi|tax[- ]sav\w*|debit card|credit card|life certificate|"
                       r"pension|cheque|otp|kyc|account|[0-9]+(?:[.,][0-9]+)*%?)\b", main, re.I)
    if not scope:
        return ""
    key = " ".join(dict.fromkeys(word.lower() for word in scope))
    for c in candidates[:4]:
        tokens = terms(c.text)
        if len(tokens & aspect) >= min(len(aspect), 2) and terms(key) & tokens:
            return ""
    return aspect_query(query) or key + " " + focus

@dataclass(frozen=True)
class Plan:
    primary: str
    secondary: str | None
    linked: bool

def plan(query, previous="", original=None):
    raw = query.strip()
    primary = local_english(raw)
    linked = False
    if previous and not _SWITCH.search(_normal(raw)):
        from app.graph import dialogue
        from app.guardrails.input_guard import validate_user_input
        prior = validate_user_input(previous[:350])
        reference = _ANAPHORA.search(_normal(raw))
        followup = re.search(r"\b(?:documents?|fees?|charges?|limits?|eligibility|tenure|timing|interest rate|how long|how much|requirements?|procedure|penalty|minimum|maximum)\b",primary,re.I)
        fragment = reference or (len(raw.split()) <= 7 and (dialogue.REFERENCE.search(raw) or followup))
        related_feature = reference and not _TOPIC.search(expand(primary))
        if (fragment and not prior.blocked and not prior.pii_redacted and not prior.incident and
                not (followup and not reference and re.search(r"\b(?:card|cheque|transfer|whatsapp|netbanking|atm|branch|draft|mortgage|payment)\b",primary,re.I)) and
                not dialogue.private_request(prior.sanitized_query) and
                not dialogue.resolved(prior.sanitized_query) and
                not dialogue.SWITCH.search(raw) and
                (related_feature or not dialogue.switched(raw, prior.sanitized_query))):
            topic = expand(local_english(prior.sanitized_query))
            if not _TOPIC.search(expand(primary)) and (not followup or _TOPIC.search(topic) or dialogue.topics(prior.sanitized_query)):
                focus = re.sub(r"(?i)\b(?:what|which|when|are|do|can|how|i|have|much|need|to|keep|is|the|a|an|for|in)\b", " ", topic)
                focus = " ".join(focus.strip(" ?").split())
                if not focus:
                    return Plan(primary, original or None, False)
                primary = primary + " | " + focus
                linked = True
    secondary = (original or raw).strip()
    expanded = expand(primary)
    if expanded != primary:
        primary = expanded
    focus = intent_terms(primary)
    if focus and focus not in primary:
        primary += " | " + focus
    if _normal(secondary) == _normal(primary):
        secondary = None
    return Plan(primary, secondary, linked)
