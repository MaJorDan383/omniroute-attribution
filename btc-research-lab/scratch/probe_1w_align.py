import statistics
from vision_lab import venue, data as dm
from datetime import datetime, timezone

cached = dm.load_csv(venue.cache_path("BTCUSDT","1w"))
print("cache 1w rows", len(cached), "first", datetime.fromtimestamp(cached[0]["t"]/1000,timezone.utc).strftime("%a %Y-%m-%d"),
      "last", datetime.fromtimestamp(cached[-1]["t"]/1000,timezone.utc).strftime("%a %Y-%m-%d"))
# Monday alignment: epoch 1970-01-01 was Thursday -> shift 4 days
off = 4*86_400_000
tail = venue.pionex_tail("BTCUSDT","1d")
slots={}
for r in tail:
    t=int(r[0]); slot = (t - off) - ((t - off) % (7*86_400_000)) + off
    s=slots.setdefault(slot,{"t":slot,"o":float(r[1]),"h":float(r[2]),"l":float(r[3]),"c":float(r[4]),"n":0})
    s["h"]=max(s["h"],float(r[2])); s["l"]=min(s["l"],float(r[3])); s["c"]=float(r[4]); s["n"]+=1
full=[s for s in sorted(slots.values(),key=lambda x:x["t"]) if s["n"]==7]
print("weekly slots", len(slots), "complete", len(full))
print("first complete", datetime.fromtimestamp(full[0]["t"]/1000,timezone.utc).strftime("%a %Y-%m-%d"), "last", datetime.fromtimestamp(full[-1]["t"]/1000,timezone.utc).strftime("%a %Y-%m-%d"))
by={b["t"]:b for b in cached}
pairs=[(r,by[r["t"]]) for r in full if r["t"] in by]
print("overlap with binance weekly cache:", len(pairs))
if pairs:
    for k in "ohlc":
        d=sorted(abs(r[k]-b[k])/b[k]*100 for r,b in pairs)
        print(" ",k,"median",round(statistics.median(d),5),"max",round(d[-1],5))
