"""Price ambiguity of visible cards. Catalogue variety is not drop frequency."""
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from statistics import median

DATA = "ATTACH_CARDS"
CARDS = json.loads(DATA if DATA.startswith("[") else Path(__file__).with_name("original_items.json").read_text(encoding="utf8"))
CATEGORIES = sorted({x["type"] for x in CARDS})
GRADES = "ZSABC"


@lru_cache(maxsize=2048)
def candidates(grades, category, w, h):
    rows = [(x["rarity"],x["type"],(x["w"],x["h"]),x["value"]) for x in CARDS
            if x["rarity"] in grades and (not category or x["type"] == category)
            and (not w or (x["w"],x["h"]) == (w,h))]
    if not rows:
        return None
    prices = [x[3] for x in rows]
    center = median(prices)
    # How much absolute price ambiguity would revealing each field resolve?
    spread = sum(abs(v-center) for v in prices)
    gains = []
    for field in range(3):
        groups = defaultdict(list)
        for row in rows:
            groups[row[field]].append(row[3])
        residual = 0
        for group in groups.values():
            m = median(group)
            residual += sum(abs(v-m) for v in group)
        gains.append((spread-residual)/len(rows))
    return center, min(prices), spread/len(rows), gains, {x[1] for x in rows}


def profile(frame):
    texts = ''.join(frame.get('text_clues') or []).replace(' ','').replace('，',',')
    highest = re.search(r'最高品质为([ZSABC])',texts)
    grades = GRADES[GRADES.index(highest[1]):] if highest else GRADES
    counts = {g:int(n) for g,n in re.findall(r'([ZS])级藏品的总数量为(\d{1,2})件',texts) if int(n)<=30}
    sums = defaultdict(float)
    uncertainty = defaultdict(float)
    gains = [0.,0.,0.]
    cats = defaultdict(float)
    minimum = 0
    resolved = 0
    n = 0
    for item in frame.get("board_items",()):
        grade = item.get("rarity") or "U"
        exact = item.get("exact_value") or 0
        if exact > 0:
            sums[grade] += exact
            minimum += exact
            resolved += 1
            continue
        w,h = (0,0) if item.get('dashed') else (item.get('w'),item.get('h'))
        match = candidates(grade if grade in GRADES else grades,item.get('category'),w,h)
        if not match:
            n += 1
            continue
        price,low,spread,parts,types = match
        sums[grade] += price
        minimum += low
        if not spread:
            resolved += 1
            continue
        n += 1
        uncertainty[grade] += spread
        for j,v in enumerate(parts):
            gains[j] += v
        for cat in types:
            cats[cat] += spread/len(types)
    # Once A/B/C outlines are shown, unseen cells have different implications.
    hidden = frame["features"].get("unknown",0)
    abc = all(f"显示所有{g}级藏品的轮廓" in texts for g in "ABC")
    shapes = sum(1 for x in frame["board_items"] if x.get("rarity") in ("Z","S") and not x.get("dashed"))
    features = [hidden*50000 if abc else 0, shapes*400000,
                max(sums["Z"],sums["S"]),sum(gains),minimum,sum(sums.values()),sums['Z'],sums['S'],sums['A'],sums['U'],
                sum(uncertainty.values()),counts.get('Z',-1)*1e6,counts.get('S',-1)*3e5,
                1e6 if highest and highest[1]=='S' else 0]
    return dict(vector=[round(v) for v in features], gains=gains, categories=dict(cats),
                spread=sum(uncertainty.values()), unresolved=n, resolved=resolved)


def adjust(text, ctx, score, reason):
    p = ctx.get("catalog")
    if not p or score<=0:
        return score,reason
    facts = ctx.get("facts") or {}
    if facts.get("all_cell_avg_locked"):
        return 0,"已锁定总价"
    t = text.replace("轮廊","轮廓").replace("服饰日用","日用服饰").replace(" ","")
    cat = next((c for c in CATEGORIES if c in t),None)
    g = re.search(r"([ZSABC])级",t)
    size = re.search(r"恰好为(\d+)格",t)
    if "所有藏品" in t and "每格" in t and "平均" in t:
        return score,reason
    if "随机" not in t:
        if "最高品质为" in t and facts.get("max_rarity") in tuple(GRADES):
            return 0,"最高品质已知"
        for label,key in [("总价值","total"),("平均单件","avg"),("总数量","count"),("总占格","cells")]:
            if label not in t:
                continue
            for prefix,id_ in (("cat",cat),("rarity",g and g[1]),("size",size and size[1])):
                known = facts.get(prefix+"_"+key) or {}
                if id_ and isinstance(known,dict) and (known.get(id_) is not None or
                        (prefix=="size" and known.get(int(id_)) is not None)):
                    return 0,"该统计已知"
        if cat and ("轮廓" in t and cat in (facts.get("cat_outline_cats") or []) or
                    cat in (facts.get("full_cats") or [])):
            return 0,"该类已揭晓"
    unknown = max(0,min(120,ctx.get('unknown_cells') or 0))/120
    spread = p["spread"]
    if not spread and not unknown and not p["unresolved"] and p["resolved"] and ctx.get("unknown_cells")==0:
        return 0,"图鉴候选价格已确定"
    if score>=110:
        return score,reason
    factor = 1.
    if cat and spread:
        share = p["categories"].get(cat,0)/spread
        factor = 1+(1-unknown)*max(-.40,min(.28,1.8*(share-1/6)))
    elif "随机" in t and "最高" not in t and "最多" not in t and spread:
        if "完整信息" in t:
            factor = 1.08
        else:
            fields = [v for name,v in zip(("品质","品类","轮廓"),p["gains"]) if name in t]
            if fields:
                factor = 1+(1-unknown)*(min(1,sum(fields)/spread)*.65-.38)
    elif ("Z级" in t or "S级" in t) and ("总价值" in t or "总数量" in t):
        factor = 1.12
    if factor==1:
        return score,reason
    return round(min(109,score*factor),1),reason+f" 图鉴×{factor:.2f}"
