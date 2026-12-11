"""Old Pine collections ship as .txt, so accept .txt - but only when the content is Pine.

Owner's question (2026-12-09): "has the agent tested https://github.com/aceri/tradingview_pinescript ?"

It had not, and the reason is a blind spot rather than an oversight: that repository holds 74
`.txt` files, none with a `.pine` extension. They are real Pine - `EMA & MA crossover.txt`
opens with "Copyright by HPotter v1.0" and the moving-average-crossover strategy - but
`CODE_EXT` accepted only `.pine, .py, .js, .ts`, so `repo_tree` filtered every one of them
out before a single file was read. The whole sweep has only ever seen 9 repositories, so a
54-star collection of Pine strategies was invisible.

Widening `CODE_EXT` to include `.txt` on its own would be worse: most `.txt` in a repo is a
README, a licence, or release notes, and each accepted file costs a read and a queue slot.
So the extension opens the door and the CONTENT has to prove it belongs:

  * `looks_like_pine()` requires an actual Pine construct - a strategy/study/indicator
    declaration or a Pine version header. Prose that merely mentions "strategy" does not
    pass, which is the same unanchored-match mistake that once queued two database
    migrations as rule families.
  * only `.txt` pays that check. A `.pine` file is Pine by definition and is not re-read to
    prove it, so nothing about the existing path gets slower.
  * a `.txt` that fails the sniff is not queued and not counted as a read attempt, so it can
    still be picked up later if the sniff is ever widened.

Nothing here changes what a queued lead becomes: it still has to compile before it can be
measured.
"""
from pathlib import Path

P = Path("vision_lab/sources.py")
s = P.read_text(encoding="utf-8")

# ---------------------------------------------------------------- 1. the extension
OLD_EXT = '''CODE_EXT = (".pine", ".py", ".js", ".ts")'''
NEW_EXT = '''# Code files a repository tree may offer. `.txt` is here because old Pine collections
# predate the `.pine` extension and ship their scripts as plain text - aceri/
# tradingview_pinescript holds 74 of them and none ends in `.pine`, so the whole repository
# was invisible to the sweep. `.txt` is admitted conditionally: `looks_like_pine()` must
# find a real Pine construct before the file is kept (see `raw_file` callers).
CODE_EXT = (".pine", ".py", ".js", ".ts", ".txt")

# The extensions that need their content checked before being trusted. Everything else in
# CODE_EXT is code by definition; `.txt` is not.
SNIFF_EXT = (".txt",)


def looks_like_pine(text: str) -> bool:
    """True when the text contains an actual Pine construct, not prose about trading.

    Anchored on purpose. A bare search for "strategy" matches a README that explains one,
    and the lab has already paid for that mistake once: an unanchored filename match queued
    a database migration and an engine unit test as rule families on 2026-12-02.
    """
    if not text:
        return False
    head = text[:4000]
    if "//@version" in head:
        return True
    for kw in ("strategy(", "study(", "indicator("):
        i = head.find(kw)
        if i == -1:
            continue
        # must look like a declaration: `strategy(` at a word boundary, not "strategy(s)"
        before = head[i - 1] if i else " "
        if before in " \\t\\n(,=":  # noqa: W605 - explicit characters, not a regex
            return True
    return False'''

assert OLD_EXT in s, "CODE_EXT not found"
s = s.replace(OLD_EXT, NEW_EXT, 1)

# ------------------------------------------------- 2. sniff .txt before queueing
OLD_FETCH = '''                source = raw_file(full, repo["branch"], path)
                if not source:
                    continue
                found.append({"repo": full, "stars": repo["stars"],'''
NEW_FETCH = '''                source = raw_file(full, repo["branch"], path)
                if not source:
                    continue
                # A .txt has to prove it is Pine before it is worth a read attempt or a
                # queue slot. A .pine is Pine by definition and is not re-read to prove it.
                if path.lower().endswith(SNIFF_EXT) and not looks_like_pine(source):
                    continue
                found.append({"repo": full, "stars": repo["stars"],'''
assert OLD_FETCH in s, "fetch site not found"
s = s.replace(OLD_FETCH, NEW_FETCH, 1)

# --------------------------------------- 3. a .txt Pine is a pine lead, not "code"
OLD_KIND = '''                              "kind": "pine" if path.endswith(".pine") else "code"})'''
NEW_KIND = '''                              # a Pine .txt is Pine: it goes down the same
                              # compile-before-queue path as a .pine file
                              "kind": ("pine" if path.endswith(".pine")
                                       or (path.lower().endswith(SNIFF_EXT)
                                           and looks_like_pine(source))
                                       else "code")})'''
assert OLD_KIND in s, "kind stamp not found"
s = s.replace(OLD_KIND, NEW_KIND, 1)

P.write_text(s, encoding="utf-8", newline="")
print("sources: .txt admitted, Pine content required, Pine .txt routes as pine")
