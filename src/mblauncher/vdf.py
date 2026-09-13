"""Minimal reader for Valve's text KeyValues format (libraryfolders.vdf, appmanifest_*.acf,
config.vdf) — nested {key: str | dict}. Conditionals like [$WIN32] are skipped."""

_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


def _tokens(text):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif c in "{}":
            yield c
            i += 1
        elif c == '"':
            i += 1
            buf = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    buf.append(_ESCAPES.get(text[i + 1], "\\" + text[i + 1]))
                    i += 2
                else:
                    buf.append(text[i])
                    i += 1
            i += 1
            yield ("s", "".join(buf))
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in '{}"':
                j += 1
            word = text[i:j]
            i = j
            if not (word.startswith("[") and word.endswith("]")):
                yield ("s", word)


def loads(text):
    root = {}
    stack = [root]
    key = None
    for tok in _tokens(text):
        if tok == "{":
            if key is None:
                raise ValueError("'{' without a key")
            child = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif tok == "}":
            if len(stack) == 1:
                raise ValueError("unbalanced '}'")
            stack.pop()
            key = None
        elif key is None:
            key = tok[1]
        else:
            stack[-1][key] = tok[1]
            key = None
    return root


def load(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return loads(fh.read())


def get(d, *keys, default=None):
    """Case-insensitive nested lookup: get(data, "AppState", "installdir")."""
    cur = d
    for key in keys:
        if not isinstance(cur, dict):
            return default
        low = key.lower()
        cur = next((v for k, v in cur.items() if k.lower() == low), None)
        if cur is None:
            return default
    return cur
