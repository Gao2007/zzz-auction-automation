"""Bridge the auction collector and phase estimator to the existing overlay."""
from datetime import datetime
from functools import wraps
import os
from pathlib import Path
import re

import auction_valuation as val
import auction_catalog as catalog


class Collection:
    def __init__(self, root, seed_records=()):
        self.root = Path(root)
        self.seed_records = {row["match_id"]:row for row in seed_records}
        self.samples = self.root / "matches"
        self.samples.mkdir(parents=True, exist_ok=True)
        self.latest = None
        self.error = ""
        self.refresh()
        val.write_json(self.root/"summary.json",self.summary())

    def refresh(self):
        local = {row["match_id"]:row for path in self.samples.glob("*.json")
                 if isinstance(row := val.read_json(path),dict) and row.get("match_id")}
        rows = list((self.seed_records | local).values())
        self.models, self.counts = val.fit_records(rows)
        truths = [row["truth"] for row in rows if row.get("tier") == "mid" and row.get("truth") and "final" in (row.get("frames") or {})]
        self.observed_final = {
            "count": len(truths),
            "at_least_5m": sum(value >= 5_000_000 for value in truths),
            "median": round(val.quantile(truths, 0.5)) if truths else None,
        }

    def write_result(self, match_id, frames, settle, stamp=None):
        truth = val.valid_truth(settle)
        if not truth or not frames or not re.fullmatch(r"match_[0-9]{8}_[0-9]{6}", match_id or ""):
            return False
        path = self.samples / f"{match_id}.json"
        if path.exists() or match_id in self.seed_records:
            return False
        record = {
            "schema": 1, "match_id": match_id, "tier": "mid",
            "timestamp": stamp or datetime.now().isoformat(timespec="seconds"),
            "truth": truth, "frames": frames,
            "settle": {k:settle.get(k) for k in ("winner_cost","winner_pnl","won","my_pnl")},
        }
        val.write_json(path,record)
        self.refresh()
        val.write_json(self.root/"summary.json",self.summary())
        return True

    def summary(self):
        return {"minimum_per_phase": val.MIN_SAMPLES, "seed_matches": len(self.seed_records), "samples": self.counts,
                "observed_final_boxes": self.observed_final, "models": {phase:model.metrics for phase,model in self.models.items()}}

    def calculate(self, engine_result, state, sample, get_rule):
        model = self.models.get(sample["phase"])
        if not model:
            return engine_result
        q = model.estimate(sample)
        model_info = {**q, "method":model.method, "samples":self.counts[sample["phase"]]}
        result = dict(engine_result, calibrated=model_info,
                      legacy_ev_total=engine_result["ev_total"], legacy_max_bid=engine_result["max_bid"])
        facts = result.get("facts") or {}
        if facts.get("all_cell_avg_locked"):
            result["calibrated"] = {**model_info, "uses_exact_clue":True}
            return result
        rule = get_rule("mid")
        raw_cap = val.reserve_cap(q["p25"],q["median"],rule.entry_fee,sample["spent"])
        cap = rule.snap_max_bid(raw_cap,detected_step=state.get("bid_step") or 0)
        revealed = min(q["median"],val.number(result.get("ev_revealed")))
        result.update(ev_total=q["median"], ev_revealed=revealed, ev_unknown=q["median"]-revealed,
                      p15=q["p15"], raw_cap=round(raw_cap), max_bid=cap,
                      box_std=round((q["p90"]-q["p15"])/2.3))
        return result


def attach(advisor, data_folder=None, show_toolbar=True, seed_records=()):
    data = data_folder or (Path(advisor.RUNTIME_DIR) / "valuation_data")
    collection = Collection(data,seed_records)
    engine_type = advisor.strategy.ValuationEngine
    logger_type = advisor.MatchLogger
    original_eval = engine_type.evaluate_board
    original_score = engine_type.score_clue
    original_advice = engine_type.advise
    original_update = logger_type.update
    original_flush = logger_type._flush
    original_init = advisor.OverlayUI.__init__

    @wraps(original_eval)
    def evaluate(engine, state, *args, **kwargs):
        result = original_eval(engine,state,*args,**kwargs)
        if not isinstance(result,dict) or result.get("tier") != "mid":
            return result
        clues = kwargs.get("text_clues",args[0] if args else ()) or ()
        sample = val.snapshot(state,result,clues)
        if sample:
            profile = catalog.profile(sample)
            sample["features"]["catalog_vector"] = profile["vector"]
            result = dict(result,catalog=profile)
            collection.latest = (state,sample)
            return collection.calculate(result,state,sample,advisor.tier_rules.get_tier_rule)
        return result

    @wraps(original_score)
    def score_clue(text,agent_mode="miyabi",ctx=None):
        score,reason = original_score(text,agent_mode,ctx)
        if agent_mode=="miyabi" and isinstance(ctx,dict):
            return catalog.adjust(text,ctx,score,reason)
        return score,reason

    @wraps(original_advice)
    def advice(engine,*args,**kwargs):
        result = original_advice(engine,*args,**kwargs)
        ev = result.get("ev") or {}
        info = ev.get("calibrated")
        if info and not info.get("uses_exact_clue"):
            detail = result.get("detail") or ""
            lo,hi = info["p25"]/10000,info["p75"]/10000
            line = f"样本估值：中间区间 {lo:.0f}–{hi:.0f} 万｜500 万以上约 {info['p_ge_5m']:.0%}｜{info['samples']} 局"
            if info["method"] in ("catalog","catalog_blend"):
                line = line.replace("样本估值","图鉴估值")
            result = dict(result,detail=f"{line}\n{detail}")
        return result

    @wraps(original_update)
    def update(logger,img,state,adv):
        result = original_update(logger,img,state,adv)
        if not logger.match_id or logger.tier != "mid" or logger.vip_latched or logger.non_miyabi_latched:
            return result
        if getattr(logger,"calibration_id",None) != logger.match_id:
            logger.calibration_id = logger.match_id
            logger.calibration_frames = {}
        captured = collection.latest
        if captured and captured[0] is state and state.get("stage") != "settle":
            frame = captured[1]
            logger.calibration_frames[frame["phase"]] = frame
        return result

    @wraps(original_flush)
    def flush(logger,img,settle):
        result = original_flush(logger,img,settle)
        if (getattr(logger,"calibration_id",None) == logger.match_id
                and logger.tier == "mid" and not logger.vip_latched and not logger.non_miyabi_latched):
            try:
                collection.write_result(logger.match_id,logger.calibration_frames,settle)
                collection.error = ""
            except (OSError, ValueError) as error:
                collection.error = type(error).__name__
        return result

    @wraps(original_init)
    def init(ui,*args,**kwargs):
        original_init(ui,*args,**kwargs)
        root = ui.root
        def open_data():
            os.startfile(str(collection.root))
        control = getattr(ui, "data_button", None)
        compact = control is not None
        if compact:
            control.configure(command=open_data)
        else:
            toolbar = next(child for child in root.winfo_children() if isinstance(child,advisor.tk.Frame))
            control = advisor.tk.Button(toolbar, command=open_data, relief="flat", borderwidth=0, padx=5,
                                        bg="#242830", activebackground="#242830", fg="#93d8b7")
            control.pack(side="right")
        def show_count():
            count = collection.counts["final"]
            text = f"[数据 {count}局 · 样本估值]" if "final" in collection.models else f"[数据 {count}/{val.MIN_SAMPLES} · 原估值]"
            if compact:
                text = f"数据 {count} 局"
            if collection.error:
                text = "采集失败" if compact else f"[采集写入失败 · {collection.error}]"
            control.configure(text=text)
            root.after(1000,show_count)
        show_count()

    engine_type.evaluate_board = evaluate
    engine_type.score_clue = staticmethod(score_clue)
    engine_type.advise = advice
    logger_type.update = update
    logger_type._flush = flush
    if show_toolbar:
        advisor.OverlayUI.__init__ = init
    return collection
