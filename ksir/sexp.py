"""sexp.py — minimal KiCad s-expression reader (parse only, never writes).

Parses a .kicad_sch into nested Python lists: atoms are str (quoted strings are
unquoted), numbers stay str (callers convert — KiCad mixes ints/floats/versions
and float() round-trips would lose the original text). Writing s-expressions is
deliberately NOT here: all writing goes through kicad-sch-api + the place.py
post-patches, so there is exactly one writer path.
"""
from __future__ import annotations


def parse(text: str) -> list:
    """Parse one top-level s-expression."""
    tokens = _tokenize(text)
    pos = 0
    if not tokens or tokens[0] != "(":
        raise ValueError("not an s-expression")
    node, pos = _read(tokens, 0)
    return node


def _tokenize(text: str):
    tokens: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "()":
            tokens.append(c)
            i += 1
        elif c == '"':
            j = i + 1
            buf = []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j:j + 2])
                    j += 2
                else:
                    buf.append(text[j])
                    j += 1
            s = "".join(buf).replace('\\"', '"').replace("\\\\", "\\")
            tokens.append(("STR", s))
            i = j + 1
        elif c.isspace():
            i += 1
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in '()"':
                j += 1
            tokens.append(text[i:j])
            i = j
    return tokens


def _read(tokens, pos):
    assert tokens[pos] == "("
    pos += 1
    out: list = []
    while pos < len(tokens):
        t = tokens[pos]
        if t == ")":
            return out, pos + 1
        if t == "(":
            node, pos = _read(tokens, pos)
            out.append(node)
        else:
            out.append(t[1] if isinstance(t, tuple) else t)
            pos += 1
    raise ValueError("unbalanced s-expression")


# --- convenience accessors ----------------------------------------------------

def children(node: list, tag: str):
    """All child lists whose head is `tag`."""
    return [c for c in node if isinstance(c, list) and c and c[0] == tag]


def child(node: list, tag: str):
    """First child list with head `tag`, or None."""
    for c in node:
        if isinstance(c, list) and c and c[0] == tag:
            return c
    return None


def atom(node: list, tag: str, idx: int = 1, default=None):
    """First atom argument of the first `tag` child: atom(sym, "at") -> x."""
    c = child(node, tag)
    if c is None or len(c) <= idx:
        return default
    return c[idx]


def atoms(node: list, tag: str):
    """All atom arguments of the first `tag` child."""
    c = child(node, tag)
    return [] if c is None else [a for a in c[1:] if not isinstance(a, list)]
