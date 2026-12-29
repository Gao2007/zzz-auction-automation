import json
from pathlib import Path
import sys
from types import ModuleType

ORIGINAL = "ATTACH_ADVISOR_CODE"
ACTIONS = "ATTACH_ACTIONS_CODE"
RUNTIME = "ATTACH_RUNTIME_CODE"
CATALOG = "ATTACH_CATALOG_CODE"
MODEL = "ATTACH_MODEL_CODE"
COLLECTOR = "ATTACH_COLLECTOR_CODE"
SEED = "ATTACH_CURRENT_SEED"
OVERLAY = "ATTACH_OVERLAY_CODE"
CLOUD = "ATTACH_CLOUD_CODE"
WAREHOUSE = "ATTACH_WAREHOUSE_CODE"
INFERENCE = "ATTACH_INFERENCE_CODE"


def load_module(name, code, filename):
    module = ModuleType(name)
    module.__file__ = filename
    sys.modules[name] = module
    exec(code, module.__dict__)
    return module


try:
    inference_module = load_module("auction_inference", INFERENCE, "auction_inference.py")
    probe_key = sys.argv[sys.argv.index("--inference-key")+1] if "--inference-key" in sys.argv else None
    inference = inference_module.Inference(key=probe_key)
    inference.activate()
    inference.install_ocr()
except Exception:
    from traceback import format_exc
    if "--inference-probe" in sys.argv:
        report = Path(sys.argv[sys.argv.index("--inference-probe")+1])
        report.write_text(json.dumps({"startup_error":format_exc()},ensure_ascii=False,indent=2),encoding="utf8")
        raise SystemExit(1)
    raise

if "--self-test" in sys.argv:
    exec(ORIGINAL, globals())
else:
    advisor = load_module("advisor", ORIGINAL, __file__)
    storage = load_module("auction_warehouse", WAREHOUSE, "auction_warehouse.py")
    actions = load_module("auction_auto_actions", ACTIONS, "auction_auto_actions.py")
    cloud = load_module("auction_cloud", CLOUD, "auction_cloud.py")
    runtime = load_module("auction_auto_runtime", RUNTIME, "auction_auto_runtime.py")
    catalog = load_module("auction_catalog", CATALOG, "auction_catalog.py")
    model = load_module("auction_valuation", MODEL, "auction_valuation.py")
    bridge = load_module("auction_collection", COLLECTOR, "auction_collection.py")
    if "--inference-probe" in sys.argv:
        from time import perf_counter
        import onnxruntime as ort
        argv = sys.argv[sys.argv.index("--inference-probe")+1:]
        output = Path(argv[0])
        result = {
            "available": ort.get_available_providers(), "runtime": ort.__version__,
            "runtime_path": ort.__file__, "requested": inference.requested,
            "target": inference.device.label, "index": inference.device.index,
            "detected": [{"key":d.key,"label":d.label,"vendor":d.vendor} for d in inference.devices],
            "memory_before_ocr": inference_module.process_memory_usage(),
        }
        model.write_json(output,result)
        try:
            t0 = perf_counter()
            ocr = advisor.RapidOCR()
            result.update(actual=inference.actual.label,providers=ocr.active_providers,
                          init_ms=round(1000*(perf_counter()-t0)))
            model.write_json(output,result)
            if len(argv)>1:
                from PIL import Image
                with Image.open(argv[1]) as opened:
                    img=opened.convert("RGB")
                t0 = perf_counter()
                parsed=advisor.vision.parse_screen(img,ocr)
                result.update(stage=parsed["stage"],inference_ms=round(1000*(perf_counter()-t0)))
            result["memory_after_ocr"] = inference_module.process_memory_usage()
            model.write_json(output,result)
        except Exception:
            from traceback import format_exc
            result["error"] = format_exc()
            model.write_json(output,result)
            raise SystemExit(1)
    elif "--catalog-test" in sys.argv:
        import traceback
        out = Path(sys.argv[sys.argv.index("--catalog-test")+1])
        try:
            collection = bridge.attach(advisor,out/"data",show_toolbar=False,seed_records=json.loads(SEED))
            engine = advisor.strategy.ValuationEngine()
            frame = {"features":{"unknown":0},"board_items":[
                {"w":2,"h":1,"rarity":"S","cells":2,"category":"收藏纪念"}]}
            ev = {"catalog":catalog.profile(frame),"unknown_cells":0,"facts":{"cat_total":{"收藏纪念":900000}}}
            scores = {t:engine.score_clue(t,"miyabi",ev) for t in (
                "收藏纪念类藏品的总价值为？","随机显示3件藏品的品类。","随机显示3件藏品的完整信息。","所有藏品的平均每格价值为？")}
            assert list(scores.values())[0][0]==0 and list(scores.values())[2][0]>list(scores.values())[1][0]
            model.write_json(out/"result.json",dict(scores=scores,summary=collection.summary()))
        except Exception:
            model.write_json(out/"result.json",dict(error=traceback.format_exc()))
            raise SystemExit(1)
    elif "--bid-rejected-replay" in sys.argv:
        from dataclasses import asdict
        from PIL import Image

        out, source, *others = sys.argv[sys.argv.index("--bid-rejected-replay")+1:]
        report = Path(out)
        try:
            controller = runtime.Controller(advisor)
            controller.attach(advisor)
            ocr = advisor.RapidOCR()
            with Image.open(source) as opened:
                img = opened.convert("RGB")
            state = advisor.vision.parse_screen(img,ocr)
            assert state["stage"] == "bid_rejected", [
                state["stage"], runtime.more_labels(img,ocr,"bid_rejected",region=(475,326,790,442))]
            planner = actions.Planner()
            planner.authorized = True
            planner.stage = "clue_bid"
            planner.pending_quote = 1_500_000
            planner.confirmed_count = 2
            planner.clue_bids_sent.add(("clue_bid",1,"竞拍线索 1",3600))
            confirm = planner.choose(state,{},{},[],None,now=1)
            assert confirm and confirm.label == "关闭出价过低提示" and confirm.amount == 0
            assert 615 <= confirm.x <= 685 and 400 <= confirm.y <= 435
            assert planner.pending_quote is None and planner.confirmed_count == 2
            assert planner.choose(state,{},{"vip_latched":True},[],None,now=1) is None
            planner.authorized = True
            planner.committed(confirm,now=1)
            assert planner.choose(state,{},{},[],None,now=2) is None
            for now in (2.5,4):
                retry = planner.choose(state,{},{},[],None,now=now)
                assert retry and retry.token != confirm.token
                planner.committed(retry,now=now)
            assert planner.choose(state,{},{},[],None,now=6) is None
            rank = lambda clue: (10,9000)
            clue = {"next_bid":5200,"cur_bid":3600,"btn_enabled":True,"text":"测试线索"}
            clue_state = {"stage":"clue_bid","round_num":1,"clue_bids":[clue]}
            labels = [actions.Label("竞价",1100,273,0.99)]
            stale = [*labels,actions.Label("3600",1000,273,0.99)]
            assert planner.choose(clue_state,{},{},stale,rank,now=7) is None
            latest = [*labels,actions.Label("5200",1000,273,0.99)]
            next_bid = planner.choose(clue_state,{},{},latest,rank,now=8)
            assert next_bid and next_bid.amount == 5200 and planner.confirmed_count == 2
            negatives = []
            for sample in others:
                with Image.open(sample) as opened:
                    parsed = advisor.vision.parse_screen(opened.convert("RGB"),ocr)
                assert parsed["stage"] != "bid_rejected"
                negatives.append(parsed["stage"])
            model.write_json(report,dict(stage=state["stage"],action=asdict(confirm),
                                         new_quote=next_bid.amount,negative_stages=negatives))
        except Exception:
            from traceback import format_exc
            model.write_json(report,{"error":format_exc()})
            raise SystemExit(1)
    elif "--reward-replay" in sys.argv:
        from PIL import Image
        from dataclasses import asdict
        out,source,*others = sys.argv[sys.argv.index("--reward-replay")+1:]
        report = Path(out)
        try:
            controller = runtime.Controller(advisor)
            controller.attach(advisor)
            ocr = advisor.RapidOCR()
            with Image.open(source) as opened:
                img = opened.convert("RGB")
            state = advisor.vision.parse_screen(img,ocr)
            assert state.get("stage") == "reward_claim", state.get("stage")
            planner = actions.Planner()
            action = planner.choose(state,{}, {},[],None,now=0)
            assert action is not None and action.label == "确认竞拍硬币"
            assert 625 <= action.x <= 685 and 475 <= action.y <= 501
            assert state["reward_amount"] == 1134550
            planner.committed(action,now=0)
            assert planner.choose(state,{}, {},[],None,now=1) is None
            retry = planner.choose(state,{}, {},[],None,now=1.5)
            assert retry is not None and retry.token != action.token
            planner.committed(retry,now=1.5)
            retry2 = planner.choose(state,{}, {},[],None,now=3)
            assert retry2 is not None
            planner.committed(retry2,now=3)
            assert planner.choose(state,{}, {},[],None,now=6) is None
            with controller.lock:
                controller.match_budget.start(1)
                controller.match_budget.complete("fixture")
                controller.enabled = True
                controller.finish_warehouse = True
            assert not controller.stop_at_batch_boundary(state["stage"])
            with controller.lock:
                controller.complete_action(planner,action)
            assert controller.enabled and controller.finish_warehouse
            assert controller.stop_at_batch_boundary("lobby") and not controller.enabled
            negative = []
            for sample in others:
                with Image.open(sample) as opened:
                    unrelated = advisor.vision.parse_screen(opened.convert("RGB"),ocr)
                assert unrelated["stage"] != "reward_claim"
                negative.append(unrelated["stage"])
            model.write_json(report,dict(stage=state["stage"],coin=state["reward_amount"],action=asdict(action),
                                         negative=negative,batch_status=controller.status))
        except Exception:
            from traceback import format_exc
            model.write_json(report,{"error":format_exc()})
            raise SystemExit(1)
    elif "--warehouse-replay" in sys.argv:
        from PIL import Image, ImageDraw, ImageFont
        from dataclasses import asdict
        out, source = sys.argv[sys.argv.index("--warehouse-replay")+1:]
        output = Path(out)
        try:
            ocr = advisor.RapidOCR()
            with Image.open(source) as opened:
                original = opened.convert("RGB")
            controller = runtime.Controller(advisor)
            controller.attach(advisor)
            state = advisor.vision.parse_screen(original,ocr)
            assert state.get("stage") == "warehouse_pick", "Warehouse dialog not found"
            planner = actions.Planner()
            advice = {"headline":"藏品入库"}
            take = planner.choose(state,advice,{},[],None)
            info = {
                "initial_red": state["warehouse_red"],"initial_uncertain":state["warehouse_uncertain"],
                "footer":[asdict(l) for l in state["warehouse_labels"]],
                "initial_action":asdict(take) if take else None,
            }
            if take:
                planner.committed(take)
                assert planner.choose(state,advice,{},[],None) is None
                selected = original.resize((1280,720))
                draw = ImageDraw.Draw(selected)
                draw.line([(take.x-6,take.y),(take.x-2,take.y+4),(take.x+7,take.y-5)], fill=(245,221,21),width=4)
                confirmed = advisor.vision.parse_screen(selected,ocr)
                assert confirmed.get("stage") == "warehouse_pick"
                assert planner.choose(confirmed,advice,{},[],None) is None
                font = ImageFont.truetype(str(Path("C:/Windows/Fonts/msyhbd.ttc")),19)
                draw.rectangle((706,538,802,569),fill=(16,15,16))
                draw.text((755,553),"放入仓库",font=font,fill="white",anchor="mm")
                confirmed = advisor.vision.parse_screen(selected,ocr)
                assert confirmed.get("stage") == "warehouse_pick"
                advance = planner.choose(confirmed,advice,{},[],None)
                info["updated_buttons"] = [l.text for l in confirmed["warehouse_labels"]]
                off = actions.Planner().choose(state,advice,{"keep_red":False},[],None)
                if advance:
                    controller.match_budget.start(1)
                    controller.match_budget.complete("test")
                    controller.enabled = True
                    controller.finish_warehouse = True
                    with controller.lock:
                        controller.complete_action(planner,advance)
                info.update(checked_red=confirmed["warehouse_red"], checked_uncertain=confirmed["warehouse_uncertain"],
                            confirmed_action=asdict(advance) if advance else None, disabled_action=asdict(off) if off else None,
                            awaiting_reward_after_storage=controller.enabled and controller.finish_warehouse)
            model.write_json(output,info)
        except Exception:
            from traceback import format_exc
            model.write_json(output,{"error":format_exc()})
            raise SystemExit(1)
    elif "--cloud-replay" in sys.argv:
        from PIL import Image
        out, before, after = sys.argv[sys.argv.index("--cloud-replay")+1:]
        ocr = advisor.RapidOCR()
        prepare = runtime.Controller(advisor)
        window = advisor.tk.Tk()
        window.title("云·绝区零")
        window.geometry("1280x800+20000+20000")
        window.update()
        wid = prepare.mouse.user32.GetAncestor(window.winfo_id(),2)
        hwnd, title, kind = prepare.windows.find(wid)
        window.destroy()
        assert hwnd == wid and kind == "cloud"
        cases = []
        assert cloud.game_viewport(Image.new("RGB",(1280,800))) is None
        sizes = [(1280,800,0,40), (1600,720,160,0), (1320,800,20,58), (1280,720,0,0)]
        for i, (width,height,x,y) in enumerate(sizes):
            with Image.open(before if i<3 else after) as opened:
                frame = opened.convert("RGB").resize((1280,720))
            canvas = Image.new("RGB",(width,height))
            canvas.paste(frame,(x,y))
            box = cloud.game_viewport(canvas)
            assert box is not None
            assert max(abs(actual-expected) for actual,expected in zip(box,(x,y,x+1280,y+720))) <= 10, (i,box)
            stream = canvas.crop(box)
            state, labels = runtime.capture_labels(advisor.vision.parse_screen,stream,ocr)
            stage = "final_bid" if i<3 else "settle"
            assert state["stage"] == stage, (i,box,state["stage"])
            screen = cloud.viewport_on_screen({"left":-222,"top":40},box)
            found = next((label for label in labels if label.text=="最低出价"),None)
            points = cloud.screen_point(screen,found.x,found.y) if found else None
            case = {"client":[width,height],"expected_stream":[x,y,x+1280,y+720],"detected_stream":box,
                    "stage":stage,"mapped_button":points,"button":found.text if found else None}
            if i<3:
                assert found and points and abs(points[2]-(x+880-222))<=16 and abs(points[3]-(y+665+40))<=16
            cases.append(case)
        model.write_json(Path(out),{"window":title,"kind":kind,"black_rejected":True,"cases":cases})
    elif "--valuation-replay" in sys.argv:
        from PIL import Image
        out, before, after = sys.argv[sys.argv.index("--valuation-replay")+1:]
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        try:
            advisor.LOG_ROOT = str(out/"app_logs")
            advisor.strategy.HISTORY_PATH = str(out/"app_logs"/"history.jsonl")
            seed_records = json.loads(SEED) if "--use-current-seed" in sys.argv else ()
            collection = bridge.attach(advisor, out/"capture", show_toolbar=False, seed_records=seed_records)
            controller = runtime.Controller(advisor)
            controller.match_budget.start(1)
            controller.enabled = True
            controller.watch_settlements(advisor.MatchLogger)
            ocr = advisor.RapidOCR()
            engine = advisor.strategy.ValuationEngine()
            logger = advisor.MatchLogger()
            with Image.open(before) as opened:
                img = opened.convert("RGB")
            state = advisor.vision.parse_screen(img,ocr)
            advice = engine.advise(state,[],agent_mode="miyabi",max_round=5,tier="mid",ui_ctx={})
            logger.update(img,state,advice)
            with Image.open(after) as opened:
                img = opened.convert("RGB")
            state = advisor.vision.parse_screen(img,ocr)
            logger.update(img,state,None)
            logger.update(img,state,None)
            summary = collection.summary()
            summary["current_match"] = logger.match_id
            summary["settlement"] = model.valid_truth(state.get("settle"))
            summary["saved"] = [p.name for p in collection.samples.glob("*.json")]
            summary["prediction"] = (advice.get("ev") or {}).get("calibrated")
            summary["cap"] = (advice.get("ev") or {}).get("max_bid")
            won = bool((state.get("settle") or {}).get("won"))
            summary["won"] = won
            summary["stop_after_matches"] = dict(
                completed=controller.match_budget.count, enabled=controller.enabled, status=controller.status,
                finish_warehouse=controller.finish_warehouse)
            model.write_json(out/"result.json",summary)
            if (f"{logger.match_id}.json" not in summary["saved"] or controller.match_budget.count != 1
                    or not controller.enabled or not controller.finish_warehouse):
                raise SystemExit(1)
        except Exception:
            import traceback
            model.write_json(out/"error.json",dict(error=traceback.format_exc()))
            raise SystemExit(1)
    elif "--auto-inspect" in sys.argv:
        from PIL import Image
        args = sys.argv[sys.argv.index("--auto-inspect")+1:]
        output = Path(args[0])
        try:
            mouse = runtime.WindowsClicks(advisor)
            hwnd, title = advisor.find_game_window()
            info = dict(hwnd=hwnd, title=title, foreground=mouse.foreground(hwnd))
            rect = advisor.client_rect(hwnd)
            if rect:
                with advisor.MSS() as capture:
                    raw = capture.grab(rect)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                ocr = advisor.RapidOCR()
                state, labels = runtime.capture_labels(advisor.vision.parse_screen, img, ocr)
                info.update(stage=state["stage"], tier=state.get("lobby_tier"), agent=state.get("lobby_agent"))
                if state["stage"] in runtime.REGIONS:
                    labels.extend(runtime.more_labels(img, ocr, state["stage"]))
                info["match_buttons"] = [(label.text, label.x, label.y) for label in labels if label.text == "匹配"]
                engine = advisor.strategy.ValuationEngine()
                advice = engine.advise(state, [], agent_mode="miyabi", max_round=5, tier="mid", ui_ctx={})
                from auction_auto_actions import Planner
                from dataclasses import asdict
                action = runtime.proposal(Planner(), img, ocr, state, advice, {}, labels, engine)
                info["planned"] = asdict(action) if action else None
                if action:
                    x, y = round(action.x*img.width/1280), round(action.y*img.height/720)
                    sx, sy = rect["left"]+x, rect["top"]+y
                    info["point_on_game"] = mouse.root_under(sx, sy) == mouse.user32.GetAncestor(hwnd, 2)
                    info["button_still_matches"] = mouse.frame_matches(img, sx, sy, x, y)
            output.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            from traceback import format_exc
            output.write_text(json.dumps({"error": format_exc()}, ensure_ascii=False), encoding="utf-8")
            raise SystemExit(1)
    elif "--auto-replay" in sys.argv:
        args = sys.argv[sys.argv.index("--auto-replay")+1:]
        output, *captures = args
        try:
            result = runtime.offline(advisor, captures)
        except Exception:
            from traceback import format_exc
            Path(output).write_text(json.dumps({"error": format_exc()}, ensure_ascii=False), encoding="utf-8")
            raise SystemExit(1)
        Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        data_root = None
        preview = "--ui-preview" in sys.argv
        ui_layout = load_module("auction_overlay", OVERLAY, "auction_overlay.py")
        ui_layout.install(advisor, preview=preview, inference=inference,
                          memory_usage=inference_module.process_memory_usage)
        if "--auto-smoke" in sys.argv:
            report = Path(sys.argv[sys.argv.index("--auto-smoke")+1])
            data_root = report.parent/"valuation_smoke_data"
        if preview:
            report = Path(sys.argv[sys.argv.index("--ui-preview")+1])
            data_root = report.parent/"valuation_preview_data"
        bridge.attach(advisor,data_root,seed_records=json.loads(SEED))
        controller = runtime.Controller(advisor)
        controller.attach(advisor)
        overlay = advisor.OverlayUI()
        if preview:
            overlay.root.geometry("+20000+20000")
            overlay.root.deiconify()
            def save_preview():
                overlay.btn_pause.invoke()
                assert overlay.paused and overlay.btn_pause.cget("text") == "恢复"
                overlay.btn_pause.invoke()
                assert not overlay.paused and overlay.btn_pause.cget("text") == "暂停"
                overlay.render_preview("可跟到 275 万（上限 300 万）", "已核对待确认金额，等待末段出价。", "final_bid",
                                       {"ev_total":3840000, "max_bid":3000000,
                                        "calibrated":{"p25":3350000,"p75":4920000,"p_ge_5m":0.27}})
                overlay.stats.all_records = [{"my_pnl":3125850},{"my_pnl":-150000}]
                overlay.stats.session_records = [{"my_pnl":-150000}]
                overlay.render_telemetry("1280x720  364ms | 已记录")
                assert overlay.latency_label.cget("text") == "延迟 364 ms"
                assert overlay.profit_label.cget("text") == "累计净收益 +297.6 万"
                assert overlay.session_profit.cget("text") == "本次运行 -15.0 万"
                assert overlay.device_button.cget("text") == "设备"
                overlay.root.update_idletasks()
                control, limit_text, limit_entry, progress, status = overlay.automation_controls
                assert limit_text.get() == "60" and not controller.enabled
                assert overlay.metric_values[0].cget("text") == "384 万"
                assert overlay.metric_values[1].cget("text") == "300 万"
                assert "上限" not in overlay.head_label.cget("text")
                assert overlay.stage_label.cget("text") == "最终拍卖"
                assert overlay.title_label.winfo_ismapped()
                assert overlay.title_label.cget("text") == overlay.root.title() == ui_layout.APP_NAME
                assert overlay.btn_pause.winfo_ismapped()
                slider, percent, reset = overlay.opacity_control
                assert slider.winfo_ismapped() and slider.winfo_width() > 80
                for value in (30, 68, 95):
                    slider.set(value)
                    overlay.root.update_idletasks()
                    assert abs(float(overlay.root.attributes("-alpha")) - value/100) < .005
                    assert percent.cget("text") == f"{value}%"
                reset.invoke()
                assert slider.get() == 100 and float(overlay.root.attributes("-alpha")) == 1
                assert overlay.watermark_label.winfo_ismapped()
                assert overlay.watermark_label.cget("text") == "本项目为开源项目不得售卖"
                assert overlay.watermark_label.pack_info()["side"] == "left"
                assert overlay.memory_status.winfo_ismapped()
                assert "MiB" in overlay.memory_status.cget("text")
                assert "显存" in overlay.memory_status.cget("text")
                # 预览校验「制作者」按钮指向 Bilibili UID 1564743195。
                opened_urls = []
                assert overlay.bilibili_link.winfo_ismapped()
                assert overlay.bilibili_link.cget("text") == "制作者"
                assert overlay.bilibili_link.pack_info()["side"] == "right"
                original_open = ui_layout.webbrowser.open_new_tab
                try:
                    ui_layout.webbrowser.open_new_tab = opened_urls.append
                    overlay.bilibili_link.invoke()
                finally:
                    ui_layout.webbrowser.open_new_tab = original_open
                assert opened_urls == [f"https://space.bilibili.com/{ui_layout.BILIBILI_UID}"]
                report.write_text(json.dumps({"hwnd":overlay.root.winfo_id(),
                                              "opacity_checked":[30,68,95,100],
                                              "size":[overlay.root.winfo_width(),overlay.root.winfo_height()],
                                              "buttons":[control.cget("text"),overlay.data_button.cget("text")],
                                              "title":overlay.title_label.cget("text"),
                                              "progress":progress.cget("text"),
                                              "latency":overlay.latency_label.cget("text"),
                                              "profit":overlay.profit_label.cget("text"),
                                              "session_profit":overlay.session_profit.cget("text"),
                                              "memory":overlay.memory_status.cget("text"),
                                              "watermark":overlay.watermark_label.cget("text"),
                                              "bilibili_label":overlay.bilibili_link.cget("text"),
                                              "bilibili_url":opened_urls[0],
                                              "device_options":[d.label for d in inference.devices]},ensure_ascii=False),encoding="utf-8")
            overlay.root.after(2400,save_preview)
            overlay.root.after(8000, overlay.close)
        if "--auto-smoke" in sys.argv:
            args = sys.argv[sys.argv.index("--auto-smoke")+1:]
            assert not controller.enabled and overlay.automation_controls[1].get() == "60"
            assert overlay.keep_red_control[0].get() and controller.keep_red
            overlay.keep_red_control[1].invoke()
            assert not overlay.keep_red_control[0].get() and not controller.keep_red
            assert all(not hasattr(overlay,name) for name in ("lbl_author","lbl_profit","lbl_stats_panel"))
            Path(args[0]).write_text("ready: automation disabled\n", encoding="utf-8")
            overlay.root.after(500, overlay.close)
        overlay.run()
