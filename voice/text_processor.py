import datetime, re
from .pronunciation import MONTHS, pronounce, voice_for


def prepare(text, language="auto"):
    text=re.sub(r'\[([^]]+)\]\([^)]+\)',r'\1',text)
    text=re.sub(r'https?://\S+|www\.\S+|\[\d+(?:,\s*\d+)*\]|【[^】]*】|[*#_~`]+','',text)
    hi = voice_for(text, language) == "hi"
    def date(m):
        try:
            d = datetime.date.fromisoformat(m[0])
            month = MONTHS[d.month-1] if hi else d.strftime("%B")
            return f"{d.day} {month} {d.year}"
        except ValueError:return m[0]
    text=re.sub(r'(?i:\bINR|\bRs\.?)\s*(?=\d)', '\u20b9', text)
    text=re.sub(r'(?<=\d),(?=(?:\d{2},)*\d{3}\b)', '', text)
    text=re.sub(r'\b\d{4}-\d\d-\d\d\b',date,text)
    text=re.sub(r'₹\s*([+-]?[\d,]+(?:\.\d+)?)',r'\1 रुपये' if hi else r'\1 rupees',text)
    text=text.replace('%',' प्रतिशत' if hi else ' percent').replace('$',' dollars ')
    return pronounce(re.sub(r"\s+", " ", text).strip(), hi)
