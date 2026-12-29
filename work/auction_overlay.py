"""Compact Tk overlay for the current auction build."""
import re
import os
from pathlib import Path
import webbrowser
from math import isfinite
from threading import Event, Thread

BG = "#101720"
PANEL = "#17222d"
CARD = "#1c2a38"
EDGE = "#314658"
TEXT = "#edf4f9"
MUTED = "#a7b8c8"
ACCENT = "#82dfc2"
TRIM = "#253747"
ACTION = "#91e4c8"
ACTION_TEXT = "#10291f"
TYPE = "Microsoft YaHei UI"
OPACITY_PATH = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ZZZAuctionAdvisor" / "opacity.txt"


def read_opacity(path):
    try:
        value = int(path.read_text(encoding="ascii"))
        return value if 30 <= value <= 100 else 100
    except (ValueError, OSError):
        return 100


APP_NAME = "ATTACH_APP_NAME"
WATERMARK = "本项目为开源项目不得售卖"
# 主页署名使用 Bilibili UID 1564743195。
BILIBILI_UID = "1564743195"

STAGES = {"lobby":"大厅", "matching":"匹配中", "match_found":"准备", "buy":"购买线索",
          "clue_bid":"线索拍卖", "public":"公共线索", "clue_log":"线索记录",
          "rush":"抢拍阶段", "final_bid":"最终拍卖", "settle":"结算", "warehouse_pick":"获拍入库",
          "reward_claim":"奖励确认", "bid_rejected":"竞拍提示"}


def clean_head(head, has_metrics):
    text = re.sub(r"^[\W_]+", "", str(head or ""))
    if has_metrics:
        text = re.sub(r"\s*[（(]上限[^)）]*[）)]", "", text)
        text = re.split(r"\s*[|｜]\s*(?:估|上限)", text, maxsplit=1)[0]
    return text.strip() or "等待识别拍卖界面"


def clean_detail(detail):
    useful = []
    for raw in str(detail or "").splitlines():
        text = raw.strip()
        if not text or text.startswith(("样本估值：", "Z:", "估值:", "估值：")):
            continue
        if "暗格:" in text and "Z:" in text:
            continue
        if len(text) > 76:
            text = text[:75].rstrip()+"…"
        if text not in useful:
            useful.append(text)
    return "\n".join(useful[:3])


def money(value):
    if not isinstance(value, (int, float)):
        return "—"
    return f"{value/10_000:,.0f} 万"


def latency_text(foot):
    found = re.search(r"(?<![0-9])(\d+)\s*ms\b",str(foot),flags=re.IGNORECASE)
    return f"延迟 {int(found[1]):,} ms" if found else "延迟 —"


def net_total(records):
    total = 0
    for row in records:
        value = row.get("my_pnl")
        if type(value) in (int,float) and isfinite(value):
            total += value
    return total


def install(advisor, preview=False, inference=None, memory_usage=None):
    tk = advisor.tk
    cls = advisor.OverlayUI
    engine = advisor.strategy.ValuationEngine
    original_advice = engine.advise
    readout = {}

    def advise(self, state, *args, **kwargs):
        result = original_advice(self, state, *args, **kwargs)
        readout["frame"] = (result.get("headline"), (state.get("stage"),state.get("source_window")),
                            result.get("ev") or {})
        return result

    engine.advise = advise

    def init(self):
        root = self.root = tk.Tk()
        root.withdraw()
        root.title(APP_NAME)
        root.attributes("-topmost", True)
        root.overrideredirect(True)
        root.configure(bg=EDGE, padx=1, pady=1)
        root.geometry("+20+20")
        self.paused = False
        self.tier = "mid"
        self.agent_mode = "miyabi"
        self.stop_evt = Event()
        self.drag_xy = (0, 0)
        self.stats = advisor.StatsTracker(advisor.LOG_ROOT)
        root.protocol("WM_DELETE_WINDOW", self.close)

        factor = float(root.tk.call("tk", "scaling")) / (4/3)
        unit = lambda n: max(1, round(n * factor))
        self.content_width = unit(446)

        def text(parent, value="", *, bg=PANEL, fg=TEXT, size=10, weight="normal", **kwargs):
            return tk.Label(parent, text=value, bg=bg, fg=fg, font=(TYPE, size, weight),
                            bd=0, highlightthickness=0, **kwargs)

        def button(parent, value, command=None, emphasis=False):
            return tk.Button(
                parent, text=value, command=command, font=(TYPE, 9, "bold"),
                bg=ACTION if emphasis else TRIM,
                fg=ACTION_TEXT if emphasis else TEXT,
                activebackground="#b5f2dd" if emphasis else EDGE,
                activeforeground=ACTION_TEXT if emphasis else TEXT,
                bd=0, relief="flat", padx=unit(11), pady=unit(5), cursor="hand2",
                highlightthickness=0,
            )

        top = tk.Frame(root, bg=BG, padx=unit(14), pady=unit(10))
        top.pack(fill="x")
        title = self.title_label = text(top, APP_NAME, bg=BG, size=13, weight="bold")
        title.pack(side="left")
        mode = text(top, "新贵场 · 星见雅", bg=BG, fg=MUTED, size=8)
        mode.pack(side="left", padx=(unit(8), 0))
        button(top, "关闭", self.close).pack(side="right")
        self.btn_pause = button(top, "暂停", self.toggle_pause)
        self.btn_pause.pack(side="right", padx=(0, unit(5)))

        def device_dialog():
            popup = tk.Toplevel(root)
            popup.title("推理设备")
            popup.transient(root)
            popup.configure(bg=PANEL,padx=unit(14),pady=unit(10))
            popup.resizable(False,False)
            popup.attributes("-topmost",True)
            keys = {"auto",*(device.key for device in inference.devices)}
            selected = tk.StringVar(popup,value=inference.requested if inference.requested in keys else "cpu")
            text(popup,"选择 OCR 推理设备",size=12,weight="bold").pack(anchor="w",pady=(0,unit(6)))
            options = [("auto","自动选择"),*((device.key,device.label) for device in inference.devices)]
            for key,name in options:
                tk.Radiobutton(popup,text=name,variable=selected,value=key,
                               font=(TYPE,9),bg=PANEL,fg=TEXT,activebackground=TRIM,
                               activeforeground=TEXT,selectcolor=BG,anchor="w",bd=0).pack(fill="x")
            notice = text(popup,"切换后重启助手，本次运行收益重新计数。",fg=MUTED,size=8)
            notice.pack(anchor="w",pady=unit(6))
            bar = tk.Frame(popup,bg=PANEL)
            bar.pack(fill="x")

            def apply():
                if selected.get()==inference.requested:
                    popup.destroy()
                    return
                try:
                    inference.save(selected.get())
                    inference.restart()
                except OSError:
                    notice.configure(text="设备设置未能保存或重启",fg="#f0a4a6")
                    return
                popup.destroy()
                self.close()

            button(bar,"应用并重启",apply,emphasis=True).pack(side="right")
            button(bar,"取消",popup.destroy).pack(side="right",padx=(0,unit(5)))
            popup.grab_set()

        if inference is not None:
            self.device_button = button(top,"设备",device_dialog)
            self.device_button.pack(side="right",padx=(0,unit(5)))
        for widget in (top, title, mode):
            widget.bind("<ButtonPress-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)

        body = tk.Frame(root, bg=PANEL, padx=unit(15), pady=unit(13))
        body.pack(fill="x")
        self.stage_label = text(body, "读屏状态", fg=ACCENT, size=9, weight="bold")
        self.stage_label.pack(anchor="w")
        self.head_label = text(body, "等待识别拍卖界面", size=15, weight="bold",
                               anchor="w", justify="left", wraplength=self.content_width)
        self.head_label.pack(fill="x", pady=(unit(4), unit(9)))

        metrics = tk.Frame(body, bg=PANEL, width=self.content_width)
        metrics.pack(fill="x")
        self.metric_titles = []
        self.metric_values = []
        for i, name in enumerate(("盲盒估值", "出价上限", "≥500 万概率")):
            metrics.columnconfigure(i, weight=1, minsize=unit(136), uniform="metrics")
            panel = tk.Frame(metrics, bg=CARD, padx=unit(10), pady=unit(8))
            panel.grid(row=0, column=i, sticky="nsew", padx=(0, unit(5) if i<2 else 0))
            k = text(panel, name, bg=CARD, fg=MUTED, size=9)
            k.pack(anchor="w")
            v = text(panel, "—", bg=CARD, fg=ACCENT if i==1 else TEXT, size=15, weight="bold")
            v.pack(anchor="w", pady=(unit(2), 0))
            self.metric_titles.append(k)
            self.metric_values.append(v)
        self.range_label = text(body, fg=MUTED, size=9, anchor="w")
        self.detail_label = text(body, fg=MUTED, size=9, anchor="w", justify="left",
                                 wraplength=self.content_width)
        self.detail_label.pack(fill="x", pady=(unit(8), 0))
        self.detail_label.configure(text="请保持游戏窗口可见")

        telemetry = tk.Frame(root,bg=PANEL,padx=unit(15),pady=unit(5))
        telemetry.pack(fill="x")
        self.latency_label = text(telemetry,"延迟 —",fg=MUTED,size=9)
        self.latency_label.pack(side="left")
        self.profit_label = text(telemetry,"累计净收益 +0.0 万",fg=ACCENT,size=9,weight="bold")
        self.profit_label.pack(side="right")
        self.session_profit = text(telemetry,"本次运行 +0.0 万",fg=ACCENT,size=9,weight="bold")
        self.session_profit.pack(side="right",padx=(unit(5),unit(12)))
        self.device_status = text(root,fg=MUTED,bg=PANEL,size=8,anchor="w",padx=unit(15),
                                  justify="left",wraplength=self.content_width)
        if inference is not None:
            self.device_status.pack(fill="x",ipady=unit(3))
        if memory_usage is not None:
            self.memory_status = text(root, "内存 —   ·   显存 —", fg=MUTED, bg=PANEL,
                                      size=8, anchor="w", padx=unit(15))
            self.memory_status.pack(fill="x", pady=(0, unit(5)))
            latest_memory = None

            def sample_memory():
                nonlocal latest_memory
                while not self.stop_evt.is_set():
                    latest_memory = memory_usage()
                    self.stop_evt.wait(2)

            def render_memory():
                if latest_memory is None:
                    root.after(200, render_memory)
                    return
                ram, vram = (f"{value / 2**20:,.0f} MiB" if value is not None else "不可用"
                             for value in latest_memory)
                self.memory_status.configure(text=f"内存 {ram}   ·   显存 {vram}")
                root.after(2000, render_memory)

            Thread(target=sample_memory, daemon=True).start()
            root.after(200, render_memory)
        update_telemetry(self,"")

        bottom = tk.Frame(root, bg=BG, padx=unit(14), pady=unit(9))
        bottom.pack(fill="x")
        command = tk.Frame(bottom, bg=BG)
        command.pack(fill="x")
        toggle = button(command, "开启自动", emphasis=True)
        toggle.pack(side="left")
        limit_text = tk.StringVar()
        label = text(command, "场数", bg=BG, fg=MUTED, size=9)
        label.pack(side="left", padx=(unit(9), unit(3)))
        limit = tk.Spinbox(command, from_=1, to=999, width=4, textvariable=limit_text,
                           font=(TYPE, 9), bg=TRIM, fg=TEXT, relief="flat", bd=0,
                           insertbackground=TEXT, buttonbackground=TRIM,
                           disabledbackground=BG, disabledforeground=MUTED, highlightthickness=0)
        limit.pack(side="left", ipady=unit(3))
        progress = text(command, "", bg=BG, fg=ACCENT, size=9)
        progress.pack(side="left", padx=(unit(7), 0))
        self.data_button = button(command, "数据")
        self.data_button.pack(side="right")
        settings = tk.Frame(bottom,bg=BG)
        settings.pack(fill="x",pady=(unit(5),0))
        status = text(settings, "F7 开始 · F8 停止", bg=BG, fg=MUTED, size=8, anchor="w",
                      justify="left", wraplength=unit(215))
        status.pack(side="left",fill="x",expand=True)
        red_choice = tk.BooleanVar(value=True)
        red_button = tk.Checkbutton(settings,text="保留红色藏品",variable=red_choice,
                                    bg=BG,fg=TEXT,activebackground=BG,activeforeground=TEXT,
                                    selectcolor=TRIM,bd=0,highlightthickness=0,font=(TYPE,8))
        red_button.pack(side="right")
        opacity_row = tk.Frame(bottom, bg=BG)
        opacity_row.pack(fill="x", pady=(unit(6), 0))
        text(opacity_row, "不透明度", bg=BG, fg=MUTED, size=9).pack(side="left")
        opacity = tk.IntVar(root, value=100 if preview else read_opacity(OPACITY_PATH))
        percent = text(opacity_row, bg=BG, fg=ACCENT, size=9, width=5, anchor="e")

        def apply_opacity(*_):
            value = opacity.get()
            root.attributes("-alpha", value / 100)
            percent.configure(text=f"{value}%")

        def save_opacity(event=None):
            if preview:
                return
            try:
                OPACITY_PATH.parent.mkdir(parents=True, exist_ok=True)
                OPACITY_PATH.write_text(str(opacity.get()), encoding="ascii")
            except OSError:
                percent.configure(text="未保存")

        def reset_opacity():
            opacity.set(100)
            save_opacity()

        reset = button(opacity_row, "重置", reset_opacity)
        reset.configure(pady=unit(2), padx=unit(8))
        reset.pack(side="right", padx=(unit(8), 0))
        percent.pack(side="right")
        slider = tk.Scale(opacity_row, from_=30, to=100, orient="horizontal",
                          variable=opacity, showvalue=False, resolution=1, takefocus=True,
                          bg=ACCENT, activebackground=ACTION, troughcolor=TRIM,
                          bd=0, highlightthickness=0, sliderrelief="flat",
                          sliderlength=unit(15), width=unit(10), cursor="hand2")
        slider.pack(side="left", fill="x", expand=True, padx=unit(10))
        opacity.trace_add("write", apply_opacity)
        slider.bind("<ButtonRelease-1>", save_opacity)
        slider.bind("<KeyRelease>", save_opacity)
        self.opacity_control = slider, percent, reset
        apply_opacity()
        credits = tk.Frame(bottom, bg=BG)
        credits.pack(fill="x", pady=(unit(7), 0))
        self.watermark_label = text(credits, WATERMARK, bg=BG, fg=MUTED, size=8)
        self.watermark_label.pack(side="left")
        url = f"https://space.bilibili.com/{BILIBILI_UID}"
        self.bilibili_link = tk.Button(
            credits, text="制作者", command=lambda: webbrowser.open_new_tab(url),
            font=(TYPE, 8, "underline"), cursor="hand2", takefocus=True,
            bg=BG, fg=ACCENT, activebackground=BG, activeforeground=TEXT,
            bd=0, padx=0, pady=0, highlightbackground=BG, highlightcolor=ACCENT,
        )
        self.bilibili_link.pack(side="right")
        self.keep_red_control = (red_choice,red_button)
        self.automation_controls = (toggle, limit_text, limit, progress, status)
        if not preview:
            root.deiconify()
            root.after(0, Thread(target=self.worker, daemon=True).start)

    def display(self, head, detail, color, frame):
        stage, ev = frame
        if isinstance(stage,tuple):
            stage, source = stage
        else:
            source = None
        model = ev.get("calibrated") or {}
        using_model = bool(model and not model.get("uses_exact_clue"))
        has_metrics = "ev_total" in ev
        stage_text = STAGES.get(stage, "读屏状态")
        self.stage_label.configure(text=stage_text+" · 云端" if source == "cloud" else stage_text)
        self.head_label.configure(text=clean_head(head, has_metrics), fg=TEXT)
        self.metric_titles[0].configure(text="中位估值" if using_model else "盲盒估值")
        self.metric_values[0].configure(text=money(ev.get("ev_total")))
        self.metric_values[1].configure(text=money(ev.get("max_bid")))
        probability = model.get("p_ge_5m") if using_model else None
        self.metric_values[2].configure(text=f"{probability:.0%}" if probability is not None else "—")
        if using_model:
            self.range_label.configure(text=f"估值区间  {money(model.get('p25'))} – {money(model.get('p75'))}")
            if not self.range_label.winfo_manager():
                before = {"before": self.detail_label} if self.detail_label.winfo_manager() else {}
                self.range_label.pack(fill="x", pady=(8,0), **before)
        else:
            self.range_label.pack_forget()
        tip = clean_detail(detail)
        self.detail_label.configure(text=tip)
        if tip:
            if not self.detail_label.winfo_manager():
                self.detail_label.pack(fill="x", pady=(8,0))
        else:
            self.detail_label.pack_forget()

    def update_telemetry(self,foot):
        total = net_total(self.stats.all_records)
        session = net_total(self.stats.session_records)
        self.session_profit.configure(text=f"本次运行 {session/10000:+,.1f} 万",
                                       fg=ACCENT if session>=0 else "#f0a4a6")
        if inference is not None:
            self.device_status.configure(text=inference.visible_status())
        self.latency_label.configure(text=latency_text(foot))
        self.profit_label.configure(text=f"累计净收益 {total/10000:+,.1f} 万",
                                    fg=ACCENT if total>=0 else "#f0a4a6")

    def set_view(self, head, detail="", color=TEXT, foot="", clues_text="", sync_tier=None, sync_agent=None):
        if head=="未找到游戏窗口" and getattr(self,"game_minimized",False):
            head = "游戏窗口已最小化"
            detail = "请还原游戏窗口并保持在前台，避免遮挡游戏画面。" 
        latest = readout.get("frame")
        fallback = {"藏品入库":"warehouse_pick","竞拍硬币到账":"reward_claim","出价过低":"bid_rejected",
                    "竞拍条目已结束":"bid_rejected"}
        frame = latest[1:] if latest and latest[0] == head else (fallback.get(head),{})
        def paint():
            display(self,head,detail,color,frame)
            update_telemetry(self,foot)
        self.root.after(0,paint)

    def pause(self):
        self.paused = not self.paused
        self.btn_pause.configure(text="恢复" if self.paused else "暂停")
        if self.paused:
            display(self, "读屏已暂停", "点击「恢复」后继续读取游戏界面", TEXT, (None, {}))
            update_telemetry(self,"")

    cls.__init__ = init
    cls.toggle_pause = pause
    cls.set_view = set_view
    cls.render_telemetry = update_telemetry
    cls.render_preview = lambda self, head, detail, stage, ev: display(self, head, detail, TEXT, (stage,ev))
