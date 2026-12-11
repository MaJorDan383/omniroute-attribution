"""The two discovery steps cannot both fit; let the higher-yield one have the budget.

Observed 2026-12-09, on a tick after the reserve fix:

    stopped measuring early after 78s: 100s left is reserved for discovery
    skipped source sweep: 83s left

132s were available and only 83s remained by the time the sweep was asked, because the
subtitle pass ran first and spent 49s. The arithmetic is the real finding:

    after measurement there are ~132s
    the sweep needs 90s, the subtitle pass needs 60s, together 150s

They can never both run in one tick. Ordering alone decides which one loses, and the old
order had the subtitles winning every time they were due.

The source sweep is the higher-yield step by measurement, not by preference: every `src_*`
lead in the backlog came from it and those built most of the rule families, while the
`yt_*` leads contributed the minority. So the sweep gets the budget whenever it is due, and
the subtitle pass runs on the ticks where the sweep is throttled - which is most of them,
since the sweep is due every 2h and subtitles every 6h against a 2-minute cadence.

Nothing is starved by this: a sweep that is not due returns in milliseconds without
spending anything, so the subtitle pass then has the whole reserve.
"""
from pathlib import Path

P = Path("vision_lab/tick.py")
s = P.read_text(encoding="utf-8")

YT_START = "    # Subtitle mining: network. Only with enough budget left to finish it."
SRC_START = "    # Source sweep: network, and the slowest thing here. Last, and only if affordable."
SRC_END = "            except Exception as exc:\n                lines.append(\"source sweep failed: %s\" % exc)\n"

i_yt = s.index(YT_START)
i_src = s.index(SRC_START)
j_src = s.index(SRC_END, i_src) + len(SRC_END)
assert i_yt < i_src, "expected the subtitle block before the sweep block"

yt_block = s[i_yt:i_src]
src_block = s[i_src:j_src]

# --- the sweep runs first, and reports whether it actually ran a pass
src_block = src_block.replace(
    "    # Source sweep: network, and the slowest thing here. Last, and only if affordable.",
    "    # SOURCE SWEEP FIRST. It is the higher-yield step: every `src_*` lead in the backlog\n"
    "    # came from here, and those built most of the rule families. It runs before the\n"
    "    # subtitle pass because the two cannot both fit in one tick (90s + 60s > the ~132s\n"
    "    # left after measurement), so the order is what decides who gets the budget.", 1)

src_block = src_block.replace(
    '''        if _remaining(started, budget) < 90:
            lines.append("skipped source sweep: %.0fs left" % _remaining(started, budget))
        else:''',
    '''        if _remaining(started, budget) < 90:
            lines.append("skipped source sweep: %.0fs left" % _remaining(started, budget))
        else:
            sweep_ran = True''', 1)

# declare the flag before the block so the subtitle pass can read it
src_block = "    sweep_ran = False\n" + src_block

# --- the subtitle pass yields to a sweep that actually ran
yt_block = yt_block.replace(
    "    # Subtitle mining: network. Only with enough budget left to finish it.",
    "    # Subtitle mining: network. Yields to a sweep that actually ran this tick - the two\n"
    "    # need 150s together and only ~132s exist, so whichever runs first wins. A throttled\n"
    "    # sweep returns immediately, which is why most ticks reach this line with budget.", 1)
yt_block = yt_block.replace(
    '''        if _remaining(started, budget) < 60:
            lines.append("skipped subtitle mining: %.0fs left" % _remaining(started, budget))
        else:''',
    '''        if sweep_ran:
            lines.append("skipped subtitle mining: the source sweep used this tick's "
                         "discovery budget")
        elif _remaining(started, budget) < 60:
            lines.append("skipped subtitle mining: %.0fs left" % _remaining(started, budget))
        else:''', 1)

s = s[:i_yt] + src_block + "\n" + yt_block + s[j_src:]

# the old heading above the blocks described the order; keep it accurate
s = s.replace(
    "    # Subtitle mining: network. Only with enough budget left to finish it.\n"
    "    # DISCOVERY SECOND, before the bookkeeping.",
    "    # DISCOVERY SECOND, before the bookkeeping.", 1)

P.write_text(s, encoding="utf-8", newline="")
print("tick: sweep runs first, subtitles yield to a sweep that ran")
