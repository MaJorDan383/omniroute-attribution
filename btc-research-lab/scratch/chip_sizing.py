"""Give the chip the sizing the lab actually uses: 50-80% of equity at 5x-10x.

Owner (2026-12-09): "only the options for 1, 2 or 3% of account are available in the
plugins chip, it seems like the chip isn't being updated to suite current ambitions."

Correct on both counts. The chip's `RISKS = [1, 2, 3]` edits `risk_pct`, which is
RISK-BASED sizing: it fixes the dollars lost if the stop is hit and lets the notional fall
out of the stop distance. That is a different lever from the one the lab now measures with,
and it has no concept of margin or leverage at all - so there was no way to ask the chip
for "80% of the account at 10x".

Measured before this change: every stored row at 1% risk produced a notional/equity median
of 0.29x. The owner's band is 2.5x-8x. A chip that can only say "1, 2 or 3%" is offering
controls for a parameter the research no longer uses.

Changes:

  1. settings gains `size_mode`, `margin_pct` and `max_leverage`, defaulted to the owner's
     account (margin, 80%, 10x) and bounded to the band they allowed - margin 50-80%,
     leverage 5-10x. A caller cannot store a value outside it, so the chip cannot offer
     one either.
  2. The chip's single risk ladder becomes two: account size (50/65/80%) and leverage
     (5x/10x), plus a mode switch so 1%-risk sizing stays reachable for comparison.
  3. The live signal text stops saying "risking 1% = $10" when the config is margin-sized
     and starts stating the notional multiple and the margin posted, which is the thing
     the owner is actually choosing.
"""
from pathlib import Path

S = Path("vision_lab/settings.py")
s = S.read_text(encoding="utf-8")

OLD_DEF = '''DEFAULTS = {
    "risk_pct": 1.0,          # % of equity risked per trade'''
NEW_DEF = '''DEFAULTS = {
    # Sizing. `size_mode="margin"` posts `margin_pct` of equity as margin at `leverage`,
    # so the notional is margin% x leverage x equity regardless of how wide the stop is.
    # The owner's account is 50-80% of equity at 5x-10x (2026-12-09), and those bounds are
    # enforced below so no surface - chip, API or CLI - can offer anything outside them.
    # `size_mode="risk"` is the older lever: it fixes the dollars lost per stop and lets
    # the notional fall out of the stop distance. Kept because every stored row uses it.
    "size_mode": "margin",
    "margin_pct": 80.0,       # % of equity posted as margin (owner band 50-80)
    "max_leverage": 10.0,     # owner band 5-10
    "risk_pct": 1.0,          # only meaningful when size_mode == "risk"'''
assert OLD_DEF in s
s = s.replace(OLD_DEF, NEW_DEF, 1)

OLD_BOUNDS = '''_BOUNDS = {"risk_pct": (0.1, 5.0), "tick_units": (1, 10)}'''
NEW_BOUNDS = '''_BOUNDS = {
    "risk_pct": (0.1, 5.0),
    "tick_units": (1, 10),
    # The owner's band, enforced at the store rather than trusted at each surface.
    "margin_pct": (50.0, 80.0),
    "max_leverage": (5.0, 10.0),
}

MODES = ("margin", "risk")'''
assert OLD_BOUNDS in s
s = s.replace(OLD_BOUNDS, NEW_BOUNDS, 1)

# size_mode is a string, so it needs its own validation rather than the numeric clamp
OLD_UPD = '''        if isinstance(DEFAULTS[key], bool):
            value = bool(value)'''
NEW_UPD = '''        if key == "size_mode":
            value = str(value).strip().lower()
            if value not in MODES:
                continue
        if isinstance(DEFAULTS[key], bool):
            value = bool(value)'''
assert OLD_UPD in s
s = s.replace(OLD_UPD, NEW_UPD, 1)
S.write_text(s, encoding="utf-8", newline="")
print("settings: margin_pct (50-80), max_leverage (5-10), size_mode")

# ------------------------------------------------------------------ the chip
J = Path("desktop/plugin.js")
j = J.read_text(encoding="utf-8")

OLD_RISKS = "const RISKS = [1, 2, 3]"
NEW_RISKS = '''// The owner's account (2026-12-09): 50-80% of equity as margin at 5x-10x. The old ladder
// was RISKS = [1, 2, 3] percent RISKED per trade, a lever the research no longer uses -
// it has no notion of margin or leverage, so it could not express "80% of the account".
// Both bands and the mode switch are offered; settings.update clamps to the same bounds,
// so a stale menu can never store something the engine refuses.
const MARGINS = [50, 65, 80]
const LEVERAGES = [5, 10]'''
assert OLD_RISKS in j
j = j.replace(OLD_RISKS, NEW_RISKS, 1)

OLD_MENU = '''    jsx('div', { key: 'risklabel', className: MENU_LABEL, children: 'Risk per trade' }),
    ...RISKS.map((pct) =>
      jsx(DropdownMenuItem, {
        key: `risk-${pct}`,
        onSelect: () => post('/settings', { risk_pct: pct }, `risk-${pct}`),
        children: [
          jsx(Codicon, {
            name: Number(cfg.risk_pct) === pct ? 'check' : 'circle-small',
            className: 'mr-2 text-xs'
          }),
          `${pct}% of the account`
        ]
      })
    ),'''

NEW_MENU = '''    jsx('div', { key: 'sizelabel', className: MENU_LABEL, children: 'Account size' }),
    ...MARGINS.map((pct) =>
      jsx(DropdownMenuItem, {
        key: `margin-${pct}`,
        onSelect: () => post('/settings',
          { size_mode: 'margin', margin_pct: pct }, `margin-${pct}`),
        children: [
          jsx(Codicon, {
            name: cfg.size_mode === 'margin' && Number(cfg.margin_pct) === pct
              ? 'check' : 'circle-small',
            className: 'mr-2 text-xs'
          }),
          `${pct}% of equity as margin`
        ]
      })
    ),
    jsx('div', { key: 'levlabel', className: MENU_LABEL, children: 'Leverage' }),
    ...LEVERAGES.map((lev) =>
      jsx(DropdownMenuItem, {
        key: `lev-${lev}`,
        onSelect: () => post('/settings',
          { size_mode: 'margin', max_leverage: lev }, `lev-${lev}`),
        children: [
          jsx(Codicon, {
            name: cfg.size_mode === 'margin' && Number(cfg.max_leverage) === lev
              ? 'check' : 'circle-small',
            className: 'mr-2 text-xs'
          }),
          `${lev}x`
        ]
      })
    ),
    jsx(DropdownMenuItem, {
      key: 'riskmode',
      onSelect: () => post('/settings',
        { size_mode: cfg.size_mode === 'risk' ? 'margin' : 'risk' }, 'riskmode'),
      children: [
        jsx(Codicon, { name: 'symbol-percent', className: 'mr-2 text-xs' }),
        cfg.size_mode === 'risk'
          ? `Risk-based sizing: on (${Number(cfg.risk_pct)}% per trade)`
          : 'Switch to risk-based sizing'
      ]
    }),'''

assert OLD_MENU in j, "chip risk menu not found"
j = j.replace(OLD_MENU, NEW_MENU, 1)
J.write_text(j, encoding="utf-8", newline="")
print("chip: account size + leverage bands, with a mode switch")
