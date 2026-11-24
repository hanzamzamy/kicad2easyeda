"""Minimal, version-agnostic reader for KiCad S-expression files.

The reader keeps every token and never validates against a schema, so files
written by newer KiCad versions still load; unknown nodes are simply ignored
by the exporters.
"""

import re

_TOKEN = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))', re.S)
_ESCAPES = {'n': '\n', 't': '\t', 'r': '\r', '\\': '\\', '"': '"'}


class Node(list):
    """An S-expression list. ``node.tag`` is the leading symbol."""

    __slots__ = ()

    @property
    def tag(self):
        return self[0] if self and isinstance(self[0], str) else None

    @property
    def args(self):
        return self[1:]

    def find(self, tag):
        for item in self:
            if isinstance(item, Node) and item.tag == tag:
                return item
        return None

    def findall(self, tag):
        return [item for item in self if isinstance(item, Node) and item.tag == tag]

    def children(self):
        return [item for item in self if isinstance(item, Node)]

    def value(self, tag, default=None, index=1):
        node = self.find(tag)
        if node is None or len(node) <= index:
            return default
        return node[index]

    def num(self, tag, default=0.0, index=1):
        v = self.value(tag, None, index)
        return float(v) if v is not None else default

    def flag(self, tag, default=False):
        """Boolean flag, either ``(tag yes|no)`` or a bare ``(tag)`` / ``tag``."""
        node = self.find(tag)
        if node is None:
            return tag in self[1:] or default
        if len(node) == 1:
            return True
        return node[1] in ('yes', 'true')

    def atoms(self):
        return [item for item in self[1:] if not isinstance(item, Node)]


class Str(str):
    """A quoted string atom (distinguishes ``"yes"`` from the symbol ``yes``)."""

    __slots__ = ()


def _unescape(s):
    if '\\' not in s:
        return s
    return re.sub(r'\\(.)', lambda m: _ESCAPES.get(m.group(1), m.group(1)), s)


def parse(text):
    stack = [Node()]
    pos = 0
    end = len(text)
    match = _TOKEN.match
    while pos < end:
        m = match(text, pos)
        if not m:
            if text[pos:].strip():
                raise ValueError('Unexpected data at offset %d' % pos)
            break
        pos = m.end()
        lp, rp, quoted, atom = m.groups()
        if lp:
            node = Node()
            stack[-1].append(node)
            stack.append(node)
        elif rp:
            stack.pop()
            if not stack:
                raise ValueError('Unbalanced parenthesis at offset %d' % pos)
        elif quoted is not None:
            stack[-1].append(Str(_unescape(quoted)))
        else:
            stack[-1].append(atom)
    root = stack[0]
    if len(stack) != 1 or not root:
        raise ValueError('Unbalanced S-expression')
    return root[0]


def load(path):
    with open(path, encoding='utf-8') as f:
        return parse(f.read())
