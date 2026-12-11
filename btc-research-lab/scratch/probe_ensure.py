import json
from vision_lab import venue
for iv in ("1m","1h","2h"):
    p = venue.ensure("BTCUSDT", iv, days=300, max_age_h=0)
    m = venue.read_meta(p)
    print(iv, m.get("rows"), m.get("last"), json.dumps(m.get("pionex")))
