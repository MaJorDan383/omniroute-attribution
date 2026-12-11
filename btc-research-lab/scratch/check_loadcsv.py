import sys, tempfile
from pathlib import Path

sys.path.insert(0, ".")
from vision_lab import data

d = Path(tempfile.mkdtemp())

p = d / "ok.csv"
p.write_text("timestamp,open,high,low,close,volume\n"
             "1000,1,2,0,1.5,10\n2000,1,2,0,1.5,\n3000,1,2,0,1.5,10\n", encoding="utf-8")
print("torn file ->", len(data.load_csv(p)), "of 3 bars kept")

q = d / "bad.csv"
q.write_text("timestamp,open,high,low,close,volume\n"
             + "\n".join("1,1,1,1,,1" for _ in range(40)), encoding="utf-8")
try:
    data.load_csv(q)
    print("BROKEN ACCEPTED")
except ValueError as exc:
    print("broken refused:", str(exc)[:70])

real = Path("data/BINANCE_USDM_BTCUSDT_15m.csv")
print("real 15m file ->", len(data.load_csv(real)), "bars")
