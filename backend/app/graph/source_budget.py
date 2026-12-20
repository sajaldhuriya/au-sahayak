"""Prefer complete evidence units over severing terms from conditions."""
import re
from app.retrieval.calibration import terms
from app.retrieval.web_search_tool import is_au_bank_url


def _focused(body,query,limit):
    """Compress only independent FAQ units, keeping the question and its full answer."""
    if not query or len(body)<=limit:
        return body
    sections=re.split(r"(?m)(?=^#{2,5}\s+)",body)
    intro=sections[0].strip()
    # Don't separate clauses or table headings from their qualifiers.
    if len(sections)<3 or len(intro)>450 or "|" in body or "[FILTERED]" in body:
        return body
    units=list(dict.fromkeys(s.strip() for s in sections[1:] if s.strip()))
    if any(not re.match(r"^#{2,5}\s+[^?\n]{3,280}\?",s) for s in units):
        return body
    keys=terms(query)
    def weight(s):
        return 3*len(terms(s.split("?",1)[0])&keys)+len(terms(s)&keys)
    ranked=sorted(units,key=weight,reverse=True)
    if not ranked or weight(ranked[0])<4:
        return body
    picked=[]
    for unit in ranked:
        # Preserve every closely competing FAQ and all explicit limitations.
        if (not picked or weight(unit)>=weight(ranked[0])*.65
                or re.search(r"\b(?:except|unless|excluding|effective from|subject to)\b",unit,re.I)
                or len(unit)+sum(map(len,picked))+len(intro)+6<=limit):
            picked.append(unit)
    return "\n\n".join(s for s in (intro,*picked) if s)

def prepare(sources, *, preserve=False, budget=18000, query=""):
    chosen=[]
    seen=set()
    for item,body in sources:
        if not is_au_bank_url(item.url) or not body.strip():
            continue
        if not preserve and ".pdf" not in item.url.lower():
            body=_focused(body,query,2400)
        key=(item.url, " ".join(body.split()))
        if key in seen:
            continue
        seen.add(key)
        if len(body)>budget:
            if preserve:
                return []  # a conflict cannot be resolved by dropping one side
            continue
        chosen.append((item,body))
        budget-=len(body)
    return chosen
