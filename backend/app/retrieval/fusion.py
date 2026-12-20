"""Budgeted multi-query retrieval. No reference labels are used here."""
from app.retrieval.calibration import terms

def fuse(primary, secondary):
    """Weighted RRF over two already fused lists. Keep the original branch bounded."""
    if not secondary:
        return primary
    by_id, score = {}, {}
    for weight, group in [(1.,primary),(.68,secondary)]:
        for rank, child in enumerate(group,1):
            key = child.point_id
            if key not in by_id:
                by_id[key] = child.model_copy()
            else:
                by_id[key].variant_agreement = True
            score[key] = score.get(key,0.) + weight/(8 + rank)
    for key, child in by_id.items():
        child.rrf_score = score[key]
    return sorted(by_id.values(),key=lambda c:-c.rrf_score)

def shortlist(query, pool, budget, dual=False):
    """Keep the best hits, then admit fresh parents on ambiguous searches."""
    if len(pool) <= 1:
        return pool
    words = terms(query)
    labels = [terms(c.title+" "+c.sub_topic) for c in pool[:4]]
    strong = len(words)>=2 and len(words & labels[0]) >= max(2,.65*len(words))
    heads = {c.parent_id for c in pool[:4]}
    uncertain = (dual or not strong and
                 (len(heads)>=3 or not any(words & label for label in labels)))
    if strong and len(heads)==1 and not dual:
        limit = max(6,budget-4)
    else:
        limit = budget + (4 if uncertain else 0)
    core = pool[:min(budget,limit)]
    if limit<=len(core):
        return core
    seen = {c.parent_id for c in core}
    extra = []
    for child in pool[len(core):]:
        if child.parent_id not in seen:
            extra.append(child)
            seen.add(child.parent_id)
            if len(extra)==limit-len(core):
                break
    return core + extra

def preserve_consensus(parents, children, limit, threshold):
    """Rescue one high hybrid parent near the boundary when both rankers support it."""
    if len(parents) <= limit or limit < 2:
        return parents[:limit]
    chosen = parents[:limit]
    ranks = {}
    for i,c in enumerate(children,1):
        ranks.setdefault(c.parent_id, len(ranks)+1)
    contenders = [p for p in parents[limit:] if ranks.get(p.parent_id,99)<=2
                  and p.score>=threshold and p.score>=chosen[-1].score-1.75]
    if contenders:
        chosen[-1] = min(contenders,key=lambda p:ranks[p.parent_id])
    return chosen
