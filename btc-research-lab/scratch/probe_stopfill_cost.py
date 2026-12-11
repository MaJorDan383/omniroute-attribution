import time
from vision_lab import data as dm, families, sim_stops

idx = sim_stops.index_for("BTCUSDT")
rows=[]
for fam, tf, days, params, stop in [
    ("ha_trend","60",300,{"n":3},2.0),
    ("ha_trend","30",300,{"n":3},2.0),
    ("ha_trend","15",300,{"n":1},2.0),
    ("bb_walk","15",300,{"k":2.0},2.0),
    ("vwap_reclaim","15",300,{},2.0),
    ("rsi_reversion","15",300,{},2.0),
]:
    try:
        bars = dm.load_csv(dm.fetch("PIONEX:BTCUSDT.P", tf, days))
    except Exception as e:
        print(fam,tf,"fetch fail",e); continue
    t0=time.time()
    a = families.run(bars, fam, params=params, stop_atr=stop, stop_fill="stop")
    t1=time.time()
    b = families.run(bars, fam, params=params, stop_atr=stop, stop_fill="subbar", stop_index=idx)
    t2=time.time()
    ma=(a.get("scalp") or {}).get("metrics") or {}
    mb=(b.get("scalp") or {}).get("metrics") or {}
    va=a.get("venue") or {}; vb=b.get("venue") or {}
    stops=vb.get("stops_exited") or 0
    print(f"{fam:14s} {tf:3s} trades {a['trades']:5d}/{b['trades']:5d} "
          f"net/trade {ma.get('net_per_trade_usd'):8.4f} -> {mb.get('net_per_trade_usd'):8.4f} "
          f"(delta {mb.get('net_per_trade_usd',0)-ma.get('net_per_trade_usd',0):+.4f}) "
          f"stops {stops} sampled {vb.get('stops_sampled')} slip_r {vb.get('stop_slip_r')} "
          f"fee/trade {ma.get('fees_usd',0)/max(1,a['trades']):.4f} "
          f"t {t1-t0:.1f}s/{t2-t1:.1f}s")
