from .pronunciation import voice_for
from .text_processor import prepare


def test_voice_and_pronunciation():
    assert voice_for("Aap online apply kar sakte hain") == "hi"
    assert voice_for("Online application", "hinglish") == "hi"
    assert voice_for("Welcome to AU Bank") == "en"
    assert voice_for("\u0928\u092e\u0938\u094d\u0924\u0947", "en") == "hi"
    assert prepare("AU Bank") == "A U Bank"
    assert prepare("Namaste", "hinglish") == "\u0928\u092e\u0938\u094d\u0924\u0947"
    assert prepare("INR 1,25,000") == "125000 rupees"
    assert prepare("KYC 7.50%", "hi").startswith("\u0915\u0947 \u0935\u093e\u0908 \u0938\u0940 7 ")
    assert "https" not in prepare("Details [here](https://www.au.bank.in)")
