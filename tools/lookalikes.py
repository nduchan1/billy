"""Makes FROM_UNICODE in billy/lookalikes.py from Unicode's list of confusable characters (UTS #39):

  python3 tools/lookalikes.py confusables.txt            (rewrites the block, says what changed)
  python3 tools/lookalikes.py --check confusables.txt    (only says whether the block is up to date: exit 1 if not)

Get the list from https://www.unicode.org/Public/security/latest/confusables.txt. Every character it says looks like
letters of "billy" or "this bot" is kept: its prototype reads as those letters only ("l", "bl", "ll", ...), after
Billy's own picks (billy/lookalikes.py OWN: run this again after changing them). Left out: ASCII (plain letters are
what they are), Billy's own picks, characters NFKD already folds to the same, and characters Billy already reads as
such letters some other way, or as nothing or a space (Unicode's reading could lose a match there: beta reads as
"ss" in it, but as "b" in "\u03b2illy"). So a newer list can only add names that are marked, never take one away:
one that drops or re-maps a lookalike (any character Billy reads, small forms included, read otherwise or not at all),
or maps a character to something else that Billy reads, through its decomposition or its case fold, as letters that
could be part of "billy" or "this bot" in a name (U+04F8 reads as "bl" through U+042B), or as nothing or a space, is
refused (exit 1, each one named: add them to OWN to keep them, or pass --allow-removals). One he reads as letters that
can't be ("lo", say) is written.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from billy import lookalikes as la  # noqa: E402

MODULE = ROOT / "billy" / "lookalikes.py"
START = "# --- FROM_UNICODE:"
END = "# --- end of FROM_UNICODE"
WIDTH = 120
# what history.looks_like_billy looks for in a skeleton (its _LIKE_BILLY_RE, "bllly|thls\s*bot"), without the blanks
NAMES = ("bllly", "thlsbot")
_LINE_RE = re.compile(r"^([0-9A-Fa-f]{4,6})\s*;\s*([0-9A-Fa-f]{4,6}(?:\s+[0-9A-Fa-f]{4,6})*)\s*;\s*MA\b")
_VERSION_RE = re.compile(r"^#\s*Version:\s*(\S+)")


def could_be_in_a_name(reading: str) -> bool:
    """Could a character Billy reads like this be part of "billy" or "this bot" in a name (history.looks_like_billy)?
    Only if the reading lines up with one of them somewhere: inside it, around it, or across either of its ends. Read
    as nothing or a blank, it could be anywhere. Blanks inside a reading are left out (one could stand between "thls"
    and "bot"), so this may say yes where no name can be made of it, never no where one can."""
    r = "".join(reading.split())
    if not r:
        return True
    return any(name[max(0, k):k + len(r)] == r[max(0, -k):len(name) - k]
               for name in NAMES for k in range(1 - len(r), len(name)))


def read(path: Path) -> tuple[str, dict[str, str]]:
    """The list's version and its mappings: character -> prototype."""
    version, pairs = "?", {}
    with path.open(encoding="utf-8-sig") as f:
        for line in f:
            if m := _VERSION_RE.match(line):
                version = m[1]
            elif m := _LINE_RE.match(line):
                pairs[chr(int(m[1], 16))] = "".join(chr(int(h, 16)) for h in m[2].split())
    if not pairs:
        raise SystemExit(f"{path}: no confusables in it (is it Unicode's confusables.txt?)")
    return version, pairs


def groups(pairs: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """The lookalikes for FROM_UNICODE, by what they read as, and a note for each one left out because Billy reads
    it otherwise (as letters of "billy" or "this bot", or as nothing or a space)."""
    own = la.own_table()
    shapes = set(la.SHAPE_LETTERS)
    table = dict(own)  # how prototypes are read: Billy's own picks, then also the lookalikes found so far
    for _ in range(10):
        found: dict[str, str] = {}
        kept: list[str] = []
        for src, proto in sorted(pairs.items(), key=lambda kv: ord(kv[0])):
            if src.isascii() or ord(src) in own:
                continue
            reads = la.skeleton(proto, table)
            mine = la.skeleton(src, own)
            if not reads or not set(reads) <= shapes or reads == mine:
                continue
            if not mine or shapes & set(mine):
                how = repr(mine) if mine else "as nothing (or a space)"
                kept.append(f"U+{ord(src):04X} {unicodedata.name(src, '?')}: Billy reads {how}, Unicode {reads!r}")
                continue
            found[src] = reads
        # a prototype whose folded form (NFKD, one case) Unicode maps too: read the list again through those
        wider = own | {ord(src): reads for src, reads in found.items()}
        if wider == table:
            break
        table = wider
    else:
        raise SystemExit("the readings don't settle (a loop in the list?)")
    by_reading: dict[str, list[str]] = {}
    for src, reads in found.items():
        by_reading.setdefault(reads, []).append(src)
    return {reads: "".join(sorted(chars)) for reads, chars in sorted(by_reading.items())}, kept


def _escaped(text: str) -> str:
    return "".join(ch if " " <= ch <= "~" and ch not in '"\\' else
                   f"\\u{ord(ch):04x}" if ord(ch) <= 0xFFFF else f"\\U{ord(ch):08x}" for ch in text)


def block(version: str, found: dict[str, str]) -> str:
    """The FROM_UNICODE block, as it goes in billy/lookalikes.py (escapes only: the letters look like Latin ones)."""
    lines = [f"{START} generated by tools/lookalikes.py from Unicode's confusables.txt {version}, don't edit by hand",
             "FROM_UNICODE = {"]
    for reads, chars in found.items():
        head = f'    "{_escaped(reads)}": '
        pad = " " * len(head)
        parts, line = [], ""
        for ch in chars:
            esc = _escaped(ch)
            if len(head) + len(line) + len(esc) + 3 > WIDTH:  # the quotes and the comma
                parts.append(line)
                line = ""
            line += esc
        parts.append(line)
        lines.append(head + f'"{parts[0]}"' + "".join(f'\n{pad}"{p}"' for p in parts[1:]) + ",")
    lines += ["}", END]
    return "\n".join(lines) + "\n"


def replace(source: str, new_block: str) -> str:
    """The module's text with its FROM_UNICODE block replaced."""
    start = source.find(START)
    end = source.find(END, start)
    if start < 0 or end < 0:
        raise SystemExit("the FROM_UNICODE markers are missing")
    after = source.find("\n", end)
    return source[:start] + new_block + (source[after + 1:] if after >= 0 else "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("confusables", type=Path, help="Unicode's confusables.txt")
    ap.add_argument("--check", action="store_true", help="only say whether FROM_UNICODE is up to date")
    ap.add_argument("--allow-removals", action="store_true",
                    help="write it even if a lookalike would be dropped or read otherwise")
    ap.add_argument("--module", type=Path, default=MODULE, help=argparse.SUPPRESS)  # the tests' copy
    args = ap.parse_args(argv)
    version, pairs = read(args.confusables)
    found, kept = groups(pairs)
    source = args.module.read_text(encoding="utf-8")
    new = replace(source, block(version, found))
    old_reads = {ch: reads for reads, chars in la.FROM_UNICODE.items() for ch in chars}
    new_reads = {ch: reads for reads, chars in found.items() for ch in chars}
    remapped = sum(old_reads[ch] != new_reads[ch] for ch in old_reads.keys() & new_reads.keys())
    print(f"confusables.txt {version}: {len(pairs)} mappings, {len(new_reads)} lookalikes kept "
          f"(+{len(new_reads.keys() - old_reads.keys())} -{len(old_reads.keys() - new_reads.keys())}, "
          f"{remapped} read otherwise), {len(kept)} read as Billy reads them:")
    for note in kept:
        print("  " + note)
    if new == source:
        print("FROM_UNICODE is up to date")
        return 0
    if args.check:
        print("FROM_UNICODE is NOT up to date: run tools/lookalikes.py without --check")
        return 1
    # a newer list must never take a lookalike away: every character Billy reads (the small forms too) reads the same,
    # and so does one that this list newly maps (or a case form of one) which he reads some other way (through its
    # decomposition or case fold: the table's entry would win over them) as letters that could be part of the names,
    # or as nothing or a space
    old, new_table = la.SHAPES, la.shapes_table(found)
    lost = {cp: (old[cp], new_table.get(cp)) for cp in old if new_table.get(cp) != old[cp]}
    for cp in new_table.keys() - old.keys():
        now, then = la.skeleton(chr(cp), old), la.skeleton(chr(cp), new_table)
        if now != then and could_be_in_a_name(now):
            lost[cp] = (now, then)
    if lost and not args.allow_removals:
        for cp, (now, then) in sorted(lost.items()):
            print(f"  U+{cp:04X} {unicodedata.name(chr(cp), '?')}: read as {now!r} now, "
                  + (f"as {then!r} with this list" if then else "not in this list"))
        print("NOT written: this list would take lookalikes away or read them otherwise (add them to OWN to keep them,"
              " or --allow-removals)")
        return 1
    args.module.write_text(new, encoding="utf-8")
    print(f"wrote {args.module}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
