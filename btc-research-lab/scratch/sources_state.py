"""Two silences and a leak in the source state.

Found on 2026-12-09 by reading the live state rather than the log:

1. `papers_seen` had NO dedupe and NO cap. The same three papers
   ("A New Strategy for the Exploration of Venus", "Ensemble properties of high frequency
   data and intraday trading rules", "Dynamic Grid Trading Strategy") appeared roughly
   twenty-seven times each, because every sweep appends the fetch result and the fetch
   returns the same three papers. `pine_seen` beside it is deduped and capped at 400 - the
   paper list was simply never given the same treatment, so the state file grows every
   sweep with strings nobody reads.

2. A SWEEP THAT RAN AND FOUND NOTHING WAS SILENT. The tick printed nothing when
   `queued` was empty and the pass was not throttled, so the log could not distinguish:
       * the sweep ran and every candidate was already known
       * the sweep never ran
   That is the third silence in this file - throttled was silent (fixed), discovery was
   ordered last (fixed), and "ran but nothing new" was still silent.

Neither changes what gets measured. Both change whether the owner can tell what happened.
"""
from pathlib import Path

S = Path("vision_lab/sources.py")
s = S.read_text(encoding="utf-8")

# --- count what the walk actually examined, so "nothing new" is a number, not a silence
OLD_WALK = """    new_pine: list[str] = []"""
NEW_WALK = """    new_pine: list[str] = []
    # How many candidates this pass looked at, whatever the outcome. Written to state so a
    # sweep that ran and queued nothing can say so instead of printing nothing.
    out["considered"] = 0"""
assert OLD_WALK in s
s = s.replace(OLD_WALK, NEW_WALK, 1)

OLD_GH = """            for cand in entry or []:
                if len(out["queued"]) >= max_new:
                    break
                _queue(out, cand)"""
NEW_GH = """            for cand in entry or []:
                if len(out["queued"]) >= max_new:
                    break
                out["considered"] += 1
                _queue(out, cand)"""
assert OLD_GH in s
s = s.replace(OLD_GH, NEW_GH, 1)

OLD_TV = """            for item in fresh[:2]:
                if len(out["queued"]) >= max_new:
                    break"""
NEW_TV = """            out["considered"] += len(fresh)
            for item in fresh[:2]:
                if len(out["queued"]) >= max_new:
                    break"""
assert OLD_TV in s
s = s.replace(OLD_TV, NEW_TV, 1)

# --- 1. dedupe and cap papers_seen exactly as pine_seen is treated
OLD = '''                st["papers_seen"] = (st.get("papers_seen") or []) + res["items"]'''
NEW = '''                # Dedupe and cap, the same treatment `pine_seen` already got. Without
                # it every sweep appended the same fetch result again: the live state held
                # the same three paper titles about twenty-seven times each.
                st["papers_seen"] = list(dict.fromkeys(
                    (st.get("papers_seen") or []) + list(res["items"])))[-400:]'''
assert OLD in s, "papers_seen append not found"
s = s.replace(OLD, NEW, 1)

OLD2 = '''    fresh["papers_seen"] = st.get("papers_seen") or fresh.get("papers_seen") or []'''
NEW2 = '''    fresh["papers_seen"] = list(dict.fromkeys(
        st.get("papers_seen") or fresh.get("papers_seen") or []))[-400:]'''
assert OLD2 in s, "papers_seen write not found"
s = s.replace(OLD2, NEW2, 1)

# --- 2. report a sweep that ran and found nothing NEW
OLD3 = '''    fresh["unavailable"] = out["unavailable"]'''
NEW3 = '''    fresh["unavailable"] = out["unavailable"]
    # What the pass actually looked at, so the tick can say "ran, nothing new" rather than
    # printing nothing. `_digest_walk` fills `considered`; it is absent on the early
    # returns, which is why this is a get().
    fresh["last_counts"] = {"considered": int(out.get("considered") or 0),
                            "queued": len(out.get("queued") or []),
                            "skipped": len(out.get("skipped") or []),
                            "when": _now()}'''
assert OLD3 in s, "state write anchor not found"
s = s.replace(OLD3, NEW3, 1)

S.write_text(s, encoding="utf-8", newline="")
print("sources: papers_seen deduped/capped, digest records what it looked at")
