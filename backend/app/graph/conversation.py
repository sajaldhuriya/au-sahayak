import re
from typing import Literal

ConversationKind = Literal["greeting", "thanks", "goodbye", "identity", "capabilities", "acknowledgement", "resolved"]

CONVERSATION_PATTERNS: dict[ConversationKind, re.Pattern[str]] = {
    "greeting": re.compile(
        r"(?:(?:he+l+o+|hi+|he+y+|hy+|hlo)(?: there| again| friend| bro)?|good (?:morning|afternoon|evening)|"
        r"namaste|namaskar|नमस्ते|नमस्कार)(?: how are you)?|"
        r"how are you(?: doing)?|how's it going|what's up|nice to meet you|kaise ho|आप कैसे हैं"
    ),
    "thanks": re.compile(
        r"(?:thanks|thank you)(?: so much| very much| a lot| for (?:your help|helping))?|"
        r"thx|thankyou|dhanyavaad|shukriya|धन्यवाद|शुक्रिया"
    ),
    "goodbye": re.compile(r"bye|goodbye|good night|see you(?: later)?|take care|alvida|अलविदा"),
    "identity": re.compile(
        r"who are you|what are you|where are you from|from where are you|where do you come from|"
        r"where (?:are you|are you based)|where do you live|are you (?:a (?:bot|human)|human)|"
        r"aap kaun hain|(?:aap|tum) (?:kahan|kaha) se (?:hain|ho)|आप कौन हैं|आप कहाँ से हैं"
    ),
    "capabilities": re.compile(
        r"what (?:all )?can you do|what do you do|"
        r"how can you help(?: me)?|what can you help(?: me)? with|"
        r"tell me about yourself|can (?:we|i) (?:chat|talk)(?: with you)?|"
        r"(?:tum|aap) kya(?: kya)? (?:kar|kr) s[ae]?k(?:te|ti) (?:ho|hain|hai)|"
        r"आप क्या(?: क्या)? कर सकते हैं"
    ),
    "acknowledgement": re.compile(r"ok(?:ay)?|got it|understood|sounds good|theek hai|ठीक है"),
    "resolved": re.compile(
        r"(?:(?:thanks|thank you) )?(?:(?:it|the app|the issue|the problem) "
        r"(?:works now|is (?:resolved|fixed|solved|working now))|"
        r"(?:that|this|i) fixed it|i figured it out|(?:issue |problem )?(?:fixed|resolved)(?: now)?|"
        r"it(?:'s|’s) (?:fixed|resolved|working now)|ab kaam kar raha hai|अब काम कर रहा है)"
        r"(?: thanks| thank you)?"
    ),
}


def conversation_kind(query: str) -> ConversationKind | None:
    normalized = " ".join(re.sub(r"[,!.?;:।👋🙂😊\ufe0f]+", " ", query.casefold()).split())
    return next((kind for kind, pattern in CONVERSATION_PATTERNS.items() if pattern.fullmatch(normalized)), None)


RESPONSES: dict[str, dict[ConversationKind, str]] = {
    "en": {
        "greeting": "Hi! I’m AU Sahayak. How can I help you with AU Bank today?",
        "thanks": "You’re welcome! Let me know if you need anything else.",
        "goodbye": "Take care! I’m here if you need help with AU Bank again.",
        "identity": "I’m AU Sahayak, AU Small Finance Bank’s virtual assistant. I don’t have a hometown, but I’m here to help with AU Bank questions.",
        "capabilities": "I’m AU Sahayak, AU Small Finance Bank’s support assistant. I can answer questions about products and services, find official sources, and help troubleshoot digital banking issues.",
        "acknowledgement": "Got it. Let me know if you’d like to continue.",
        "resolved": "Glad it’s working again. Let me know if you need any more help.",
    },
    "hi": {
        "greeting": "नमस्ते! मैं AU Sahayak हूँ। AU बैंक से जुड़ी किस चीज़ में आपकी मदद करूँ?",
        "thanks": "आपका स्वागत है! अगर और मदद चाहिए, तो बताइए।",
        "goodbye": "फिर मिलेंगे! AU बैंक से जुड़ी मदद चाहिए, तो मैं यहीं हूँ।",
        "identity": "मैं AU Small Finance Bank का वर्चुअल सहायक, AU Sahayak हूँ। मेरा कोई गृह नगर नहीं है। मैं बैंक से जुड़े सवालों में मदद कर सकता हूँ।",
        "capabilities": "मैं AU Sahayak हूँ। मैं AU बैंक के उत्पादों और सेवाओं की जानकारी दे सकता हूँ और डिजिटल बैंकिंग की समस्याओं में मदद कर सकता हूँ।",
        "acknowledgement": "ठीक है। आगे मदद चाहिए, तो बताइए।",
        "resolved": "अच्छा लगा कि अब काम कर रहा है। अगर और मदद चाहिए, तो बताइए।",
    },
    "hinglish": {
        "greeting": "Namaste! Main AU Sahayak hoon. AU Bank mein main aapki kaise madad kar sakta hoon?",
        "thanks": "Aapka swagat hai! Aur koi madad chahiye toh bataiye.",
        "goodbye": "Phir milenge! AU Bank ke liye madad chahiye toh main yahin hoon.",
        "identity": "Main AU Sahayak hoon, AU Small Finance Bank ka virtual assistant. Mera koi hometown nahi hai. Main AU Bank se jude sawaalon mein madad kar sakta hoon.",
        "capabilities": "Main AU Sahayak hoon. Main AU Bank ke products aur services ki jaankari de sakta hoon aur digital banking issues solve karne mein madad kar sakta hoon.",
        "acknowledgement": "Theek hai. Aage madad chahiye toh bataiye.",
        "resolved": "Achha laga ki ab kaam kar raha hai. Aur madad chahiye toh bataiye.",
    },
}
