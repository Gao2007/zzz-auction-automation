import tkinter as tk
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
from pathlib import Path
import auction_overlay as ui

class Window:
    def close(self): self.root.destroy()
    def worker(self): pass
    def _drag_start(self,event): pass
    def _drag_move(self,event): pass

ui.install(NS(tk=tk, OverlayUI=Window, strategy=NS(ValuationEngine=NS(advise=None)),
              LOG_ROOT=None, StatsTracker=lambda _: NS(all_records=[],session_records=[])))
with TemporaryDirectory() as tmp:
    ui.OPACITY_PATH=Path(tmp)/"settings"/"opacity.txt"
    for expected in (100,62,100):
        w=Window()
        w.root.geometry("+20000+20000")
        w.root.update()
        slider, percent, reset=w.opacity_control
        assert slider.get()==expected and abs(w.root.attributes("-alpha")-expected/100)<0.005
        if expected==100:
            slider.set(62)
            slider.event_generate("<ButtonRelease-1>",x=10,y=5)
            assert ui.read_opacity(ui.OPACITY_PATH)==62
        else:
            reset.invoke()
            assert ui.read_opacity(ui.OPACITY_PATH)==100
        w.close()
    for value in ("0","29","101","bad"):
        ui.OPACITY_PATH.write_text(value)
        assert ui.read_opacity(ui.OPACITY_PATH)==100
print("Opacity persisted across window restarts, reset and invalid settings passed.")
