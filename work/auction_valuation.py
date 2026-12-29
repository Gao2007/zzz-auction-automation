"""Local, phase-specific blind-box valuation from completed auction logs."""
import argparse
import auction_catalog as catalog
from collections import Counter, defaultdict
import json
from math import exp, isfinite, log, log1p
from pathlib import Path
from statistics import mean, median
from tempfile import NamedTemporaryFile

MIN_SAMPLES = 20
MAX_SAMPLES = 240
PHASES = ("r1", "r2", "r3", "r4", "final")
FEATURES = (
    "low", "high", "unknown", "z_cells", "s_cells", "a_cells",
    "b_cells", "c_cells", "item_count", "exact_value",
)
MAX_VALUE = 50_000_000


def number(value, default=0):
    if type(value) not in (int, float) or not isfinite(value):
        return default
    return value


def phase_for(state):
    stage = state.get("stage")
    if stage == "final_bid":
        return "final"
    r = state.get("round_num", state.get("round"))
    if stage in {"public", "buy", "clue_bid", "rush"} and type(r) is int and 1 <= r <= 4:
        return f"r{r}"
    return None


def snapshot(state, prediction=None, text_clues=()):
    phase = phase_for(state)
    board = state.get("board") or {}
    items = board.get("items")
    if not phase or not isinstance(items, list) or not items or board.get("has_chat_sticker") or state.get("board_occluded"):
        return None
    low = number(state.get("est_low"))
    high = number(state.get("est_high"))
    unknown = number(board.get("unknown_cells"), -1)
    if not (0 <= unknown <= 120 and 0 <= low <= MAX_VALUE and 0 <= high <= MAX_VALUE):
        return None
    cells = Counter()
    exact = 0
    seen = []
    for item in items[:120]:
        if not isinstance(item, dict):
            continue
        rarity = item.get("rarity")
        size = number(item.get("cells"))
        if not (0 < size <= 24):
            continue
        if rarity in ("Z", "S", "A", "B", "C"):
            cells[rarity] += size
        value = number(item.get("exact_value"))
        if 0 < value <= MAX_VALUE:
            exact += value
        seen.append({k: item[k] for k in ("r", "c", "w", "h", "cells", "rarity", "dashed", "category",
                                         "exact_idx", "exact_value") if k in item})
    if not seen:
        return None
    features = dict(low=low, high=high, unknown=unknown, item_count=len(seen), exact_value=exact)
    features.update({f"{r.lower()}_cells": min(120, cells[r]) for r in "ZSABC"})
    prediction = prediction or {}
    return {
        "phase": phase,
        "stage": state["stage"],
        "features": features,
        "spent": max(0, number(state.get("spent"))),
        "legacy_point": number(prediction.get("legacy_ev_total", prediction.get("ev_total"))),
        "legacy_cap": number(prediction.get("legacy_max_bid", prediction.get("max_bid"))),
        "board_items": seen,
        "text_clues": [x for x in text_clues if isinstance(x, str)],
    }


def valid_truth(settle):
    settle = settle or {}
    truth = number(settle.get("box_value"))
    if not 50_000 <= truth <= MAX_VALUE:
        return None
    cost, pnl = number(settle.get("winner_cost")), number(settle.get("winner_pnl"), None)
    if cost > 0 and pnl is not None and abs(cost+pnl-truth) > max(5000, truth*0.005):
        return None
    return int(truth)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        json.dump(content, stream, ensure_ascii=False, indent=2, allow_nan=False)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def legacy_rows(root):
    for path in sorted(root.glob("*/match.json")):
        record = read_json(path)
        if not isinstance(record, dict) or record.get("tier") != "mid":
            continue
        truth = valid_truth(record.get("settle"))
        frame = snapshot(record.get("pre_auction") or {}, record.get("prediction"), record.get("text_clues") or ())
        if truth and frame:
            yield dict(match_id=record.get("match_id") or path.parent.name, timestamp=record.get("timestamp") or path.parent.name,
                       tier="mid", truth=truth, frames={frame["phase"]: frame})


def vector(raw):
    v = [max(0,number(raw.get(name))) for name in FEATURES]
    return (log1p(v[0]/100_000), log1p(v[1]/500_000), v[2]/120,
            *(cell/120 for cell in v[3:8]), v[8]/40, log1p(v[9]/100_000))


def quantile(values, fraction):
    sorted_values = sorted(values)
    position = (len(sorted_values)-1)*fraction
    i = int(position)
    return sorted_values[i]+(sorted_values[min(i+1,len(sorted_values)-1)]-sorted_values[i])*(position-i)


def solve(matrix, rhs):
    rows = [list(a)+[b] for a,b in zip(matrix,rhs)]
    n = len(rows)
    for i in range(n):
        pivot = max(range(i,n), key=lambda k: abs(rows[k][i]))
        rows[i], rows[pivot] = rows[pivot], rows[i]
        divisor = rows[i][i]
        rows[i] = [x/divisor for x in rows[i]]
        for k in range(n):
            if i != k:
                factor = rows[k][i]
                rows[k] = [x-factor*y for x,y in zip(rows[k],rows[i])]
    return [row[-1] for row in rows]


def enrich(frame):
    if "catalog_vector" not in frame["features"] and frame.get("board_items"):
        frame["features"]["catalog_vector"] = catalog.profile(frame)["vector"]


def expanded(frame):
    raw = frame["features"]
    extra = raw.get("catalog_vector") or [0]*14
    return (*vector(raw),log1p(number(frame.get("legacy_point"))/1e6),
            *(max(-1,min(10,x/1e6)) for x in extra))


def fit_regression(rows, target=log, penalty=12, inputs=None):
    xs = [inputs(frame) if inputs else vector(frame["features"]) for frame,_ in rows]
    ys = [target(truth) for _,truth in rows]
    center = tuple(mean(col) for col in zip(*xs))
    scales = tuple(max(0.08,(mean((v-m)**2 for v in col))**0.5) for col,m in zip(zip(*xs),center))
    standardized = [(1.0, *(max(-3,min(3,(v-m)/s)) for v,m,s in zip(x,center,scales))) for x in xs]
    n = len(center)+1
    weights = [1.0]*len(rows)
    for _ in range(4):
        matrix = [[sum(w*x[i]*x[j] for w,x in zip(weights,standardized)) for j in range(n)] for i in range(n)]
        for i in range(1,n):
            matrix[i][i] += penalty
        coef = solve(matrix, [sum(w*x[i]*y for w,x,y in zip(weights,standardized,ys)) for i in range(n)])
        errors = [abs(y-sum(a*b for a,b in zip(coef,x))) for x,y in zip(standardized,ys)]
        weights = [min(1.0,0.64/max(e,0.001)) for e in errors]
    return center, scales, coef


def predict_log(coefficients, features):
    center, scales, coef = coefficients
    inputs = (1.0, *(max(-3,min(3,(v-m)/s)) for v,m,s in zip(vector(features) if isinstance(features,dict) else features,center,scales)))
    return sum(a*b for a,b in zip(coef,inputs))


METHODS = ("legacy", "offset", "residual", "blend", "board", "median", "catalog", "catalog_blend")
TAIL_THRESHOLD = 5_000_000
MIN_PROFIT_RESERVE = 75_000


def base_value(frame, fallback):
    value = number(frame.get("legacy_point"))
    return log(value) if value > 0 else fallback


def fit_candidates(rows):
    fallback = median(log(y) for _,y in rows)
    anchor_errors = [log(y)-base_value(frame,fallback) for frame,y in rows]
    offset = median(anchor_errors) * len(rows)/(len(rows)+8)
    board = fit_regression(rows)
    board_bias = median(log(y)-predict_log(board,frame["features"]) for frame,y in rows)
    residual_rows = [(frame,error) for (frame,_),error in zip(rows,anchor_errors)]
    residual = fit_regression(residual_rows, target=float, penalty=24)

    enriched = fit_regression(rows, penalty=18, inputs=expanded)
    def points(frame):
        anchor = base_value(frame,fallback)
        estimate = predict_log(enriched,expanded(frame))
        structural = predict_log(board,frame["features"])+board_bias
        correction = max(-0.8,min(0.8,predict_log(residual,frame["features"])))
        return {
            "catalog":estimate, "catalog_blend":(estimate+anchor+offset)/2,
            "legacy": anchor, "offset": anchor+offset, "residual": anchor+correction,
            "blend": (anchor+offset+structural)/2, "board": structural, "median": fallback,
        }
    return points


def weighted_quantile(weighted, fraction):
    target = sum(weight for _,weight in weighted)*fraction
    for value, weight in sorted(weighted):
        target -= weight
        if target <= 0:
            return value
    return max(value for value,_ in weighted)


def reserve_cap(lower_value, midpoint, fee, spent):
    reserve = max(MIN_PROFIT_RESERVE, 0.035*midpoint)
    return max(0,lower_value-reserve-fee-spent)


class PhaseEstimator:
    def __init__(self, rows):
        for frame,_ in rows:
            enrich(frame)
        # Expanding chronological folds. Validation outcomes never fit their own point.
        start = max(10,len(rows)//2)
        step = max(4,(len(rows)-start+3)//4)
        errors = {method:[] for method in METHODS}
        for i in range(start,len(rows),step):
            points = fit_candidates(rows[:i])
            for frame, y in rows[i:i+step]:
                forecasts = points(frame)
                for method in METHODS:
                    estimate = forecasts[method]
                    errors[method].append((estimate,log(y)-estimate,abs(exp(estimate)-y)))
        maes = {method:mean(e[2] for e in samples) for method,samples in errors.items()}
        old = min(METHODS[:-2],key=maes.get)
        old = old if maes[old] < 0.98*maes["legacy"] else "legacy"
        best = min(maes,key=maes.get)
        self.baseline = old
        if maes[best] >= .98*maes[old] or sum("catalog_vector" in f["features"] for f,_ in rows)<20:
            best = old
        self.method = best if maes[best] < 0.98*maes["legacy"] else "legacy"
        self.points = fit_candidates(rows)
        self.errors = [(point,residual) for point,residual,_ in errors[self.method]]
        self.events = sum(y>=TAIL_THRESHOLD for _,y in rows)
        self.sample_count = len(rows)
        self.event_prior = (self.events+1)/(self.sample_count+2)
        self.metrics = {
            "samples":len(rows), "validation_samples":len(self.errors),
            "candidate_validation_mae":{key:round(value) for key,value in maes.items()},
            "selected_method":self.method, "high_value_samples":self.events,
        }

    def estimate(self, frame):
        enrich(frame)
        features = frame["features"]
        center = self.points(frame)[self.method]
        weighted = [(error,0.25+0.75/(1+(abs(p-center)/0.55)**2)) for p,error in self.errors]
        residual_center = weighted_quantile(weighted,0.5)
        values = [exp(center+weighted_quantile(weighted,q)-residual_center)
                  for q in (0.15,0.25,0.50,0.75,0.90)]
        low, high = number(features.get("low")), number(features.get("high"))
        exact = number(features.get("exact_value"))
        floor = max(exact,low if low <= high or (not high and low <= values[4]) else 0)
        result = dict(zip(("p15","p25","median","p75","p90"),(round(max(floor,v)) for v in values)))
        denom = sum(weight for _,weight in weighted)
        exceed = sum(weight for err,weight in weighted if max(floor,exp(center+err-residual_center))>=TAIL_THRESHOLD)
        result["p_ge_5m"] = (exceed+8*self.event_prior)/(denom+8)
        return result


def fit_records(records):
    groups = defaultdict(list)
    seen = set()
    for record in sorted(records, key=lambda row: (row.get("timestamp",""),row["match_id"])):
        unique = record["match_id"]
        if unique in seen or record.get("tier") != "mid" or not 50_000 <= number(record.get("truth")) <= MAX_VALUE:
            continue
        seen.add(unique)
        for phase, frame in (record.get("frames") or {}).items():
            if phase in PHASES and isinstance(frame,dict) and isinstance(frame.get("features"),dict):
                groups[phase].append((frame,record["truth"]))
    counts = {phase: len(groups[phase]) for phase in PHASES}
    models = {phase: PhaseEstimator(groups[phase][-MAX_SAMPLES:]) for phase in PHASES if counts[phase]>=MIN_SAMPLES}
    return models, counts


def backtest(root, holdout=8):
    rows = sorted(legacy_rows(root), key=lambda row: row["timestamp"])
    if len(rows)-holdout < MIN_SAMPLES:
        raise ValueError(f"Need at least {MIN_SAMPLES+holdout} usable matches, found {len(rows)}")
    train, test = rows[:-holdout],rows[-holdout:]
    model = fit_records(train)[0]["final"]
    evaluations = []
    for row in test:
        frame = row["frames"]["final"]
        pred = model.estimate(frame)
        evaluations.append(dict(timestamp=row["timestamp"], truth=row["truth"], legacy=frame["legacy_point"], **pred))
    return {
        "training_matches": len(train), "holdout_matches": len(test),
        "method": model.method, "fit_summary": model.metrics,
        "legacy_mae": round(mean(abs(row["legacy"]-row["truth"]) for row in evaluations)),
        "new_mae": round(mean(abs(row["median"]-row["truth"]) for row in evaluations)),
        "legacy_bias": round(mean(row["legacy"]-row["truth"] for row in evaluations)),
        "new_bias": round(mean(row["median"]-row["truth"] for row in evaluations)),
        "holdout_rows": evaluations,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("match_logs", type=Path)
    parser.add_argument("--holdout", type=int, default=8)
    parser.add_argument("--collected", action="store_true", help="Read a valuation_data directory and report fitted phases")
    args = parser.parse_args()
    if args.collected:
        paths = (args.match_logs/"matches").glob("*.json")
        models, counts = fit_records(row for path in paths if isinstance(row := read_json(path),dict) and row.get("match_id"))
        report = {"samples": counts, "models": {phase:model.metrics for phase,model in models.items()}}
    else:
        if args.holdout < 1:
            parser.error("--holdout must be positive")
        report = backtest(args.match_logs, args.holdout)
    print(json.dumps(report, ensure_ascii=False, indent=2))
