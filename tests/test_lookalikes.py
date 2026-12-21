"""What people read in a name (billy/lookalikes.py) and the tool that makes its table from Unicode's list of
confusable characters (tools/lookalikes.py). history.looks_like_billy is tested in test_history.py."""

import importlib.util
import unicodedata
from pathlib import Path

from billy import lookalikes as la

ROOT = Path(__file__).resolve().parent.parent


def load_tool():
    spec = importlib.util.spec_from_file_location("lookalikes_tool", ROOT / "tools" / "lookalikes.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def test_the_skeleton_is_what_people_read():
    """Invisible characters out, compatibility forms folded, one case, lookalikes as the letters they look like
    (also the fancy alphabets NFKD would put brackets around), one space between words."""
    assert la.skeleton("  Bi​l­ly   the bot ") == "bllly thebot"
    assert la.skeleton("ＴＨＩＳ  bоt") == "thls bot"
    assert la.skeleton("⒝⒤⒧⒧⒴") == "bllly"  # NFKD: "(b)(i)(l)(l)(y)"
    assert la.skeleton("Bil ly") == "bllly"  # a hair space hardly shows inside a word
    assert la.skeleton("") == "" and la.skeleton(None) == ""


def test_unicodes_lookalikes_only_add_to_what_billy_reads():
    """FROM_UNICODE never has ASCII or one of Billy's own picks, every character in it reads as its group (letters of
    "billy" and "this bot" only), and without it Billy would read the character as other letters: so it can only
    add names that are marked, never lose one (a character Billy reads as these letters, or as nothing, stays so)."""
    own = la.own_table()
    shapes = set(la.SHAPE_LETTERS)
    seen = set()
    for reads, chars in la.FROM_UNICODE.items():
        assert reads and set(reads) <= shapes, reads
        for ch in chars:
            assert not ch.isascii() and ord(ch) not in own and ch not in seen, f"U+{ord(ch):04X}"
            seen.add(ch)
            assert la.skeleton(ch) == reads, f"U+{ord(ch):04X} {unicodedata.name(ch, '?')}"
            mine = la.skeleton(ch, own)
            assert mine and not set(mine) & shapes, f"U+{ord(ch):04X} {unicodedata.name(ch, '?')}: {mine!r}"
    assert len(seen) > 200  # the whole list went in (Unicode 13: 265)


def test_billys_own_picks_read_as_their_group_whatever_unicode_says():
    """OWN wins over Unicode's list: beta is "b" (Unicode: the sharp s), "i" is "l" ("BiIIy"), and the fancy
    alphabets' letters are their letters."""
    for shape, chars in la.OWN.items():
        for ch in chars:
            assert la.SHAPES[ord(ch)] == shape and la.skeleton(ch) == shape, f"U+{ord(ch):04X}"
    assert la.skeleton("β") == "b" and la.skeleton("\U0001f1e7\U0001f1ee") == "bl"


CONFUSABLES = """﻿# confusables.txt
# Version: 99.0.0
ABAE ;\t029F ;\tMA\t# ( ꮮ → ʟ ) CHEROKEE SMALL LETTER TLE → LATIN LETTER SMALL CAPITAL L\t#
042B ;\t0062 006C ;\tMA\t# ( Ы → bl ) CYRILLIC CAPITAL LETTER YERU → b, l\t#
0413 ;\t0393 ;\tMA\t# ( Г → Γ ) CYRILLIC CAPITAL LETTER GHE → GREEK CAPITAL LETTER GAMMA\t#
00F6 ;\t0629 ;\tMA\t# ( ö → ة ) LATIN SMALL LETTER O WITH DIAERESIS → ARABIC LETTER TEH MARBUTA\t#
02DB ;\t0069 ;\tMA\t#* ( ˛ → i ) OGONEK → LATIN SMALL LETTER I\t#
03D0 ;\t00DF ;\tMA\t# ( ϐ → ß ) GREEK BETA SYMBOL → LATIN SMALL LETTER SHARP S\t#
0031 ;\t006C ;\tMA\t#* ( 1 → l ) DIGIT ONE → LATIN SMALL LETTER L\t#
0456 ;\t0069 ;\tMA\t# ( і → i ) CYRILLIC SMALL LETTER BYELORUSSIAN-UKRAINIAN I → LATIN SMALL LETTER I\t#
1D401 ;\t0042 ;\tMA\t# ( \U0001d401 → B ) MATHEMATICAL BOLD CAPITAL B → LATIN CAPITAL LETTER B\t#
0181 ;\t0027 0042 ;\tMA\t# ( Ɓ → 'B ) LATIN CAPITAL LETTER B WITH HOOK → APOSTROPHE, B\t#
"""


def test_the_tool_keeps_the_lookalikes_that_add_and_leaves_the_rest_out(tmp_path):
    """Kept: a prototype that reads as the letters (through Billy's own picks: the small capital l, the gamma's
    lower case). Left out: other prototypes, ASCII, Billy's own picks, what NFKD folds anyway, a prototype with other
    characters in it, and a character Billy reads otherwise (beta as "b", not "ss"; the ogonek as nothing or a
    space): the latter are named."""
    tool = load_tool()
    path = tmp_path / "confusables.txt"
    path.write_text(CONFUSABLES, encoding="utf-8")
    version, pairs = tool.read(path)
    assert version == "99.0.0" and len(pairs) == 10 and pairs["Ы"] == "bl"
    found, kept = tool.groups(pairs)
    assert found == {"bl": "Ы", "l": "ꮮ", "y": "Г"}
    assert kept == ["U+02DB OGONEK: Billy reads as nothing (or a space), Unicode 'l'"]


def test_the_tool_rewrites_only_its_block_and_says_when_it_is_up_to_date(tmp_path, capsys):
    tool = load_tool()
    path = tmp_path / "confusables.txt"
    path.write_text(CONFUSABLES, encoding="utf-8")
    module = tmp_path / "lookalikes.py"
    original = (ROOT / "billy" / "lookalikes.py").read_text(encoding="utf-8")
    module.write_text(original, encoding="utf-8")
    assert tool.main([str(path), "--module", str(module), "--check"]) == 1  # not what the fake list gives
    assert module.read_text(encoding="utf-8") == original and "NOT up to date" in capsys.readouterr().out
    assert tool.main([str(path), "--module", str(module)]) == 1  # the fake list drops nearly all: refused
    assert module.read_text(encoding="utf-8") == original and "NOT written" in capsys.readouterr().out
    assert tool.main([str(path), "--module", str(module), "--allow-removals"]) == 0
    new = module.read_text(encoding="utf-8")
    block = new[new.index(tool.START):new.index(tool.END)]
    assert "confusables.txt 99.0.0" in block and '"bl": "\\u042b",' in block and '"l": "\\uabae",' in block
    assert new.replace(block, "") == original.replace(original[original.index(tool.START):original.index(tool.END)], "")
    assert all(len(line) <= tool.WIDTH and line.isascii() for line in block.splitlines())
    namespace = {}
    exec(compile(block.split("\n", 1)[1], "block", "exec"), namespace)  # it is Python, and it says what it found
    assert namespace["FROM_UNICODE"] == {"bl": "Ы", "l": "ꮮ", "y": "Г"}
    assert tool.main([str(path), "--module", str(module), "--check"]) == 0
    assert "up to date" in capsys.readouterr().out.splitlines()[-1]


def test_a_newer_list_never_takes_a_lookalike_away(tmp_path):
    """The tool's docstring: "a newer list can only add names that are marked, never take one away". A newer list that
    no longer maps the double vertical line (U+2016, "ll") and is the same otherwise makes the tool rewrite FROM_UNICODE
    without it (exit 0, only "-1" printed), and "Bi" + U+2016 + "y", marked before the update, isn't after it. Refusing
    that list or keeping the character are both fine: what the module holds afterwards must still mark the name."""
    tool = load_tool()
    lines = [f"{ord(ch):04X} ;\t{' '.join(f'{ord(c):04X}' for c in reads)} ;\tMA\t#"
             for reads, chars in la.FROM_UNICODE.items() for ch in chars if ch != "\u2016"]
    path = tmp_path / "confusables.txt"
    path.write_text("# Version: 99.0.0\n" + "\n".join(lines) + "\n", encoding="utf-8")
    module = tmp_path / "lookalikes.py"
    module.write_text((ROOT / "billy" / "lookalikes.py").read_text(encoding="utf-8"), encoding="utf-8")
    assert la.skeleton("Bi\u2016y") == "bllly"  # marked before the update
    tool.main([str(path), "--module", str(module)])
    spec = importlib.util.spec_from_file_location("regenerated_lookalikes", module)
    regenerated = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(regenerated)
    assert regenerated.skeleton("Bi\u2016y") == "bllly"  # ... and after it


def _regenerate(tool, tmp_path, lines):
    """Runs the tool on a list made of these lines, on a copy of the module: its exit code, what it printed, the copy
    as it is afterwards (imported) and whether it was rewritten."""
    path = tmp_path / "confusables.txt"
    path.write_text("# Version: 99.0.0\n" + "".join(line + "\n" for line in lines), encoding="utf-8")
    module = tmp_path / "lookalikes.py"
    original = (ROOT / "billy" / "lookalikes.py").read_text(encoding="utf-8")
    module.write_text(original, encoding="utf-8")
    code = tool.main([str(path), "--module", str(module)])
    spec = importlib.util.spec_from_file_location("regenerated_lookalikes", module)
    regenerated = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(regenerated)
    return code, regenerated, module.read_text(encoding="utf-8") != original


def _today(remap=None):
    """Today's list (FROM_UNICODE as confusables.txt lines), with some characters read otherwise."""
    remap = remap or {}
    return [f"{ord(ch):04X} ; {remap.get(ch, ' '.join(f'{ord(c):04X}' for c in reads))} ; MA #"
            for reads, chars in la.FROM_UNICODE.items() for ch in chars]


def test_a_newer_list_that_re_maps_a_lookalike_never_takes_a_name_away(tmp_path, capsys):
    """The tool's docstring: a newer list "that drops or re-maps a lookalike is refused (exit 1, each one named ...)".
    A list that is today's except that the double vertical line U+2016 (today "ll") maps to "|" was written without a
    word (exit 0, "+0 -0"), and "Bi" + U+2016 + "y", marked before, wasn't after it. Now it is refused and the
    character is named; --allow-removals still writes it."""
    tool = load_tool()
    name = "Bi" + chr(0x2016) + "y"
    assert la.skeleton(name) == "bllly"  # marked before the update
    code, regenerated, written = _regenerate(tool, tmp_path, _today({chr(0x2016): "007C"}))
    out = capsys.readouterr().out
    assert (code, written) == (1, False) and regenerated.skeleton(name) == "bllly", out  # ... and after it
    assert "(+0 -0, 1 read otherwise)" in out.splitlines()[0]
    assert "U+2016 DOUBLE VERTICAL LINE: read as 'll' now, as 'l' with this list" in out and "NOT written" in out
    path = tmp_path / "confusables.txt"
    assert tool.main([str(path), "--module", str(tmp_path / "lookalikes.py"), "--allow-removals"]) == 0


def test_a_newer_list_never_changes_how_a_small_form_reads(tmp_path, capsys):
    """Billy reads the small form of a lookalike capital as the capital's shape: the small Coptic IAUDA U+2C93 as l,
    like its capital U+2C92 in Unicode's list. A newer list that maps the small letter itself to "o" would put it in
    FROM_UNICODE, where it wins over the small form: "B" + U+2C93 + "lly" would no longer read "billy". Refused."""
    tool = load_tool()
    name = "B" + chr(0x2C93) + "lly"
    assert la.skeleton(name) == "bllly"
    code, regenerated, written = _regenerate(tool, tmp_path, _today() + ["2C93 ; 006F ; MA #"])
    out = capsys.readouterr().out
    assert (code, written) == (1, False) and regenerated.skeleton(name) == "bllly", out
    assert "U+2C93 COPTIC SMALL LETTER IAUDA: read as 'l' now, as 'o' with this list" in out


def test_a_newer_list_never_changes_how_a_letter_read_through_its_decomposition_reads(tmp_path, capsys):
    """Copilot's case: Billy reads U+04F8 (Cyrillic YERU with diaeresis, not in the table itself) as "bl" through its
    decomposition (U+042B and the mark). A newer list that maps it to "o" would put it in FROM_UNICODE, where it wins
    over the decomposition: "\u04f8lly" would read "olly", no longer Billy (before, nothing in the table changed, so
    it was written). Refused, with its small form, which shapes_table maps with it. A list that maps a character
    Billy reads as no letters of the names to "l" only adds a lookalike: written."""
    tool = load_tool()
    name = chr(0x04F8) + "lly"
    assert 0x04F8 not in la.SHAPES and 0x04F9 not in la.SHAPES and la.skeleton(name) == "bllly"
    code, regenerated, written = _regenerate(tool, tmp_path, _today() + ["04F8 ; 006F ; MA #"])
    out = capsys.readouterr().out
    assert (code, written) == (1, False) and regenerated.skeleton(name) == "bllly", out
    assert "U+04F8 CYRILLIC CAPITAL LETTER YERU WITH DIAERESIS: read as 'bl' now, as 'o' with this list" in out
    assert "U+04F9 CYRILLIC SMALL LETTER YERU WITH DIAERESIS: read as 'bl' now, as 'o' with this list" in out
    code, regenerated, written = _regenerate(tool, tmp_path, _today() + ["1F600 ; 006C ; MA #"])
    out = capsys.readouterr().out
    assert (code, written) == (0, True) and regenerated.skeleton("B\U0001f600lly") == "bllly", out
    assert "(+1 -0, 0 read otherwise)" in out.splitlines()[0]


def test_a_newer_list_may_re_map_a_letter_whose_reading_can_be_no_part_of_the_names(tmp_path, capsys):
    """The guard above refused more than it had to: any character read through its decomposition as some letter of
    the names (l, b, y, t, h, s, o). U+1E049 (a modifier Cyrillic small yu) reads "lo" through U+044E, and U+FCA0 (an
    Arabic ligature) reads as an Arabic letter and "o": no "billy" or "this bot" can run through either, so a list that
    maps them to "o" and "l" takes no name away, and is written. Anything that does line up with the names is still
    refused (and read as nothing or a blank, it could be anywhere)."""
    tool = load_tool()
    assert la.skeleton(chr(0x1E049)) == "lo" and la.skeleton(chr(0xFCA0)) == "\u0628o"
    code, regenerated, written = _regenerate(tool, tmp_path, _today() + ["1E049 ; 006F ; MA #", "FCA0 ; 006C ; MA #"])
    out = capsys.readouterr().out
    assert (code, written) == (0, True) and "NOT written" not in out, out
    assert regenerated.skeleton(chr(0x1E049)) == "o" and regenerated.skeleton("bi" + chr(0xFCA0) + "ly") == "bllly"
    # inside a name, around one, or across either end ("ob" can start one at its b, "bot!" end one at its t)
    yes = ("bl", "o", "y", "t", "lly", "sbo", "bllly", "abllly", "thls bot", "bllly thls", "x bl", "ob", "bot!", "yb",
           "", " ")
    no = ("lo", "\u0628o", "ss", "k", "oo", "ol", "sl")
    assert all(tool.could_be_in_a_name(r) for r in yes) and not any(tool.could_be_in_a_name(r) for r in no)
    pattern = __import__("billy.history", fromlist=["_LIKE_BILLY_RE"])._LIKE_BILLY_RE
    assert pattern.pattern == r"bllly|thls\s*bot" and all(pattern.fullmatch(n) for n in tool.NAMES)  # in step


def test_a_vertical_line_mark_on_a_blank_is_read_both_ways():
    """lookalikes.readings: the plain skeleton first, then with each vertical line mark on a blank (the start, a
    space, a filler, a format character) read as the line it shows; marks on a letter are its accents."""
    line, double, nbsp = chr(0x20D2), chr(0x20E6), chr(0xA0)
    assert la.readings("") == [""] and la.readings(None) == [""] and la.readings("Erik") == ["erlk"]
    assert la.readings("Bi" + nbsp + line + "y") == ["bl y", "blly"]
    assert la.readings("Bi" + nbsp + double + "y") == ["bl y", "bllly"]
    assert la.readings(line + "Erik") == ["erlk", "lerlk"]  # no base at all
    assert la.readings(chr(0x3164) + line + "x") == ["x", "lx"]  # a filler
    assert la.readings("Bi" + line + "y") == ["bly"]  # on a letter
    assert la.readings("a " + line + chr(0x301) + "b " + line + "c") == ["a b c", "a blc", "alb c", "alblc"]
    assert la.readings("x" + (" " + line) * la.MAX_LINE_MARKS) is not None
    assert la.readings("x" + (" " + line) * (la.MAX_LINE_MARKS + 1)) is None  # too many ways to read it
