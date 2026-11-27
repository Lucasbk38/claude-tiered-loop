"""Hidden checker. Usage: python3 hidden_check.py <dir>

Imports textstats from <dir> and prints one PASS/FAIL line per check.
Exits 1 if any check fails.
"""
import os
import string
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.abspath(sys.argv[1]))
import textstats  # noqa: E402


def run(label, fn):
    try:
        ok = bool(fn())
    except Exception:
        ok = False
    print(f"{label} {'PASS' if ok else 'FAIL'}")
    return ok


def d1():
    wc = textstats.word_count
    return (
        wc("") == 0
        and wc("   ") == 0
        and wc("a b") == 2
        and wc("a  b") == 2
        and wc("a\tb") == 2
        and wc("a\nb\nc") == 3
        and wc(" a \t b\n") == 2
        and wc("one\t\ttwo  three\n four") == 4
    )


def d2():
    f = textstats.avg_word_length
    return (
        f("") == 0.0
        and f("  \t\n ") == 0.0
        and f("ab cd") == 2.0
        and abs(f("a\tbbb\nccc") - 7 / 3) < 1e-9
    )


def d3():
    t = textstats.top_words
    return (
        t("b a b a c", 3) == [("a", 2), ("b", 2), ("c", 1)]
        and t("The the THE cat", 1) == [("the", 3)]
        and t("Zeta alpha beta", 2) == [("alpha", 1), ("beta", 1)]
        and t("x y z", 10) == [("x", 1), ("y", 1), ("z", 1)]
        and t("", 5) == []
    )


def d4():
    lf = textstats.letter_freq
    alpha = string.ascii_lowercase
    r = lf(alpha)
    full = (
        isinstance(r, dict)
        and list(r.keys()) == list(alpha)
        and all(v == 1 for v in r.values())
    )
    mixed = lf("ZZ z")
    text = lf("Hello, World! 123")
    return (
        full
        and mixed["z"] == 3
        and mixed["a"] == 0
        and text["l"] == 3
        and sum(text.values()) == 10
        and lf("") == {c: 0 for c in alpha}
    )


results = [
    run("D1", d1),
    run("D2", d2),
    run("D3", d3),
    run("D4", d4),
]
sys.exit(0 if all(results) else 1)
