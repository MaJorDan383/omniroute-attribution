"""Probe: what does the live card claim about funding, and what did the run pay?"""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vision_lab import card, families, data, config

live = json.loads((config.DATA / "live_config.json").read_text(encoding="utf-8"))
path = data.fetch(live.get("symbol") or "PIONEX:BTCUSDT.P",
                  str(live.get("interval") or "120"),
                  int(live.get("history_days") or 2000))
bars = data.load_csv(path)
print("bars", len(bars), "first", bars[0]["t"], "last", bars[-1]["t"])

stats = families.run(bars, live["family"], params=live.get("params"),
                     stop_atr=float(live.get("stop_atr") or 3.0))
fb = stats.get("funding") or {}
print("funding block keys:", sorted(fb))
print("basis:", fb.get("basis"))
print("source:", fb.get("source"))
print("settlements:", fb.get("settlements"),
      "venue:", fb.get("venue_settlements"),
      "proxy:", fb.get("proxy_settlements"))
print("charged_usd:", fb.get("charged_usd"))
n, v = fb.get("settlements") or 0, fb.get("venue_settlements") or 0
print("venue share: %.1f%%" % (100.0 * v / n if n else 0.0))

scalp = stats.get("scalp") or {}
print("scalp block keys:", sorted((scalp.get("metrics") or {})))
print("does scalp block carry funding?", "funding" in scalp, "in metrics?", "funding" in (scalp.get("metrics") or {}))

blk = card.measure_scalp(live, bars)
print("card.measure_scalp keys:", sorted(blk))
print("card carries funding block?", "funding" in blk)
page = card.render(live, None, scalp=blk)
import re
for m in re.findall(r"funding from[^<]*", page):
    print("RENDER CLAIM:", repr(m))
