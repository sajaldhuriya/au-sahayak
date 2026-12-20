"""Piper pronunciation hints for the spoken copy only."""
import re

_HINT = re.compile(r'\b(aap|aapko|aapka|apna|apne|apni|hai|hain|karne|karein|sakte|ke|liye|mein|chahiye|kya|kaise|nahi|hoga|hogi|karen|mujhe|bataiye|khata|kholna|aapki|aapke|karna|milta|kholne)\b', re.I)
_LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ए बी सी डी ई एफ जी एच आई जे के एल एम एन ओ पी क्यू आर एस टी यू वी डब्ल्यू एक्स वाई ज़ेड".split()))
_ACRONYMS = set("AU EMI UPI IFSC KYC ATM FD RD NEFT RTGS IMPS RBI PAN OTP PIN NRI NRE NRO SMS GST TDS APR CVV QR CIF VPA PDF ECS SIP".split())
# Use Hindi spellings for common Roman Hindi and banking loanwords.
_WORDS = dict(pair.split(':') for pair in """
namaste:नमस्ते namaskar:नमस्कार
aap:आप ap:आप aapki:आपकी aapka:आपका aapko:आपको aapke:आपके aapse:आपसे aapne:आपने
apne:अपने apna:अपना apni:अपनी hum:हम ham:हम hamari:हमारी hamare:हमारे
hai:है hain:हैं ho:हो hoga:होगा hogi:होगी hoti:होती hota:होता hote:होते
kya:क्या kaise:कैसे kab:कब kahan:कहाँ kaun:कौन kaunsa:कौनसा
ka:का ki:की ke:के ko:को se:से mein:में mai:मैं main:मैं me:में ya:या aur:और par:पर
liye:लिए bhi:भी lekin:लेकिन agar:अगर to:तो tak:तक baad:बाद
kar:कर karna:करना karne:करने karke:करके kijiye:कीजिए kare:करें karein:करें karen:करें
sakte:सकते sakti:सकती sakta:सकता sakenge:सकेंगे karte:करते chahiye:चाहिए
khata:खाता khate:खाते khol:खोल kholne:खोलने kholna:खोलना bachat:बचत
nahi:नहीं nahin:नहीं haan:हाँ ji:जी zaroori:ज़रूरी jaruri:ज़रूरी zaruri:ज़रूरी
ja:जा jaye:जाए jayega:जाएगा jayegi:जाएगी jata:जाता jati:जाती jaayein:जाएँ
jaakar:जाकर jakar:जाकर jayein:जाएँ jaayen:जाएँ jaana:जाना jana:जाना
is:इस iss:इस ise:इसे iske:इसके iski:इसकी isme:इसमें us:उस ye:ये yeh:यह yah:यह
ek:एक do:दो teen:तीन din:दिन mahine:महीने saal:साल samay:समय kuch:कुछ sabhi:सभी
naam:नाम pata:पता mujhe:मुझे mera:मेरा meri:मेरी batayein:बताएँ bata:बता
kripya:कृपया dhyan:ध्यान rakhein:रखें rakhen:रखें paas:पास najdeeki:नज़दीकी
mil:मिल milta:मिलता milti:मिलती lena:लेना le:ले dena:देना de:दे dene:देने
rashi:राशि rupaye:रुपये rahe:रहे neeche:नीचे diye:दिए gaye:गए gaya:गया
jankari:जानकारी jaankari:जानकारी adhik:अधिक sampark:संपर्क
bank:बैंक banking:बैंकिंग small:स्मॉल finance:फाइनेंस account:अकाउंट accounts:अकाउंट्स
saving:सेविंग savings:सेविंग्स current:करंट balance:बैलेंस minimum:मिनिमम
credit:क्रेडिट debit:डेबिट card:कार्ड cards:कार्ड्स loan:लोन loans:लोन्स
education:एजुकेशन personal:पर्सनल interest:इंटरेस्ट rate:रेट rates:रेट्स
fixed:फिक्स्ड deposit:डिपॉज़िट deposits:डिपॉज़िट्स aadhaar:आधार aadhar:आधार
mobile:मोबाइल video:वीडियो number:नंबर branch:ब्रांच nearest:नियरेस्ट
online:ऑनलाइन offline:ऑफ़लाइन apply:अप्लाई app:ऐप website:वेबसाइट
open:ओपन opening:ओपनिंग visit:विज़िट click:क्लिक select:सेलेक्ट option:ऑप्शन
check:चेक step:स्टेप steps:स्टेप्स follow:फॉलो customer:कस्टमर care:केयर
support:सपोर्ट call:कॉल contact:कॉन्टैक्ट details:डिटेल्स documents:डॉक्यूमेंट्स
charges:चार्जेस fees:फीस fee:फी annual:एनुअल payment:पेमेंट transfer:ट्रांसफर
verify:वेरिफ़ाई verification:वेरिफ़िकेशन complete:कम्प्लीट digital:डिजिटल
""".split())
_DIGITS = "शून्य एक दो तीन चार पाँच छह सात आठ नौ".split()
MONTHS = "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split()


def voice_for(text, language="auto"):
    if re.search(r'[\u0904-\u0939\u0958-\u0961]',text) or language in ('hi','hinglish') or _HINT.search(text):
        return 'hi'
    return 'en'


def pronounce(text, hi):
    mixed = bool(_HINT.search(text))
    def word(m):
        token = m[0]
        upper = token.upper()
        if upper in _ACRONYMS and (token.isupper() or upper not in ('PIN','PAN','AU')):
            return ' '.join(_LETTERS[c] for c in upper) if hi else ' '.join(upper)
        if hi and (mixed or token.lower() not in {'is','us','me','to','do','main'}):
            return _WORDS.get(token.lower(),token)
        return token
    text = re.sub(r'(?<![A-Za-z0-9])[A-Za-z]+(?![A-Za-z0-9])',word,text)
    if hi:
        text = re.sub(r'(?<![\d.])(\d+)\.([0-9]+)(?!\d|\.\d)',lambda m:
                      m[1]+' दशमलव '+' '.join(_DIGITS[int(c)] for c in m[2]),text)
    return text
