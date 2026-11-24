"""Helpers shared by the PCB and schematic exporters."""

import math
import re

EDITOR_VERSION = '6.5.34'

# EasyEDA Standard reserves these sequences as field / item separators.
_FORBIDDEN = (('#@$', '#'), ('^^', '^'), ('~', '-'), ('`', "'"))


class Warnings:
    """Collects conversion notes, de-duplicated with an occurrence count."""

    def __init__(self):
        self._items = {}

    def add(self, msg):
        self._items[msg] = self._items.get(msg, 0) + 1

    def lines(self):
        return ['%s%s' % (msg, ' (x%d)' % n if n > 1 else '') for msg, n in self._items.items()]


class IdGen:
    def __init__(self, start=1):
        self.n = start

    def __call__(self):
        self.n += 1
        return 'gge%d' % self.n


def clean_field(text):
    """Make text safe to place inside a '~'-separated EasyEDA field."""
    text = str(text).replace('\r', '').replace('\n', '\\n')
    for bad, good in _FORBIDDEN:
        text = text.replace(bad, good)
    return text


_MARKUP = re.compile(r'([~_^])\{([^{}]*)\}')


def plain_text(text):
    """Strip KiCad text markup: ~{X} -> X#, _{X} -> _X / X, ^{X} -> X."""

    def repl(m):
        kind, body = m.groups()
        if kind == '~':
            return body + '#'
        if kind == '_':
            return '_' + body
        return body

    prev = None
    while prev != text:
        prev, text = text, _MARKUP.sub(repl, text)
    return text


class NetNames:
    """Maps KiCad net names to unique EasyEDA-safe names (shared by PCB and SCH)."""

    def __init__(self):
        self._map = {}
        self._used = set()

    def __call__(self, name):
        if not name:
            return ''
        if name in self._map:
            return self._map[name]
        base = clean_field(plain_text(name))
        out, n = base, 1
        while out in self._used:
            n += 1
            out = '%s_%d' % (base, n)
        self._map[name] = out
        self._used.add(out)
        return out

    def renamed(self):
        return {k: v for k, v in self._map.items() if k != v}


def num(v, nd=4):
    """Compact number formatting used in EasyEDA source."""
    if abs(v) < 0.5 * 10 ** -nd:
        return '0'
    s = ('%.*f' % (nd, v)).rstrip('0').rstrip('.')
    return '0' if s in ('-0', '') else s


def rotate(x, y, deg):
    """Rotate (x, y) by deg using KiCad's convention (CCW on screen, Y down)."""
    if not deg:
        return x, y
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return x * c + y * s, -x * s + y * c


def arc_center(p1, p2, p3):
    """Circle through three points; returns (cx, cy) or None if collinear."""
    (x1, y1), (x2, y2), (x3, y3) = p1, p2, p3
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return None
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1)
          + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3)
          + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    return ux, uy


def arc_sweep(start, mid, end, center):
    """Signed sweep (degrees, positive = increasing screen angle = clockwise)."""
    cx, cy = center
    a0 = math.atan2(start[1] - cy, start[0] - cx)
    am = math.atan2(mid[1] - cy, mid[0] - cx)
    a1 = math.atan2(end[1] - cy, end[0] - cx)

    def norm(a):
        return a % (2 * math.pi)

    ccw = norm(am - a0) <= norm(a1 - a0)  # going "increasing angle" passes mid
    sweep = norm(a1 - a0)
    if not ccw:
        sweep = sweep - 2 * math.pi
    return math.degrees(sweep)


def arc_points(center, radius, a_start_deg, sweep_deg, max_err):
    """Approximate an arc by points (screen angles, Y down)."""
    if radius <= 0:
        return []
    max_err = min(max_err, radius)
    step = 2 * math.degrees(math.acos(max(-1.0, 1 - max_err / radius))) or 10
    n = max(1, int(math.ceil(abs(sweep_deg) / step)))
    cx, cy = center
    out = []
    for i in range(n + 1):
        a = math.radians(a_start_deg + sweep_deg * i / n)
        out.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    return out


def _norm(key):
    return re.sub(r'[^a-z0-9]', '', key.lower())


_LCSC_RE = re.compile(r'^C\d{3,}$')


def bom_fields(props):
    """Find supplier/MPN/manufacturer in arbitrarily named KiCad fields.

    Returns a dict with any of 'Supplier Part' (LCSC "C" number), 'Manufacturer Part'
    and 'Manufacturer'. Field names are matched loosely ("LCSC ID", "LCSC Part #",
    "JLCPCB Part", "MPN", "Manufacturer_Part_Number", ...).
    """
    out = {}
    for key, value in props.items():
        value = str(value).strip()
        if not value or value == '~':
            continue
        k = _norm(key)
        if 'Supplier Part' not in out and ('lcsc' in k or 'jlc' in k) \
                and _LCSC_RE.match(value.upper()):
            out['Supplier Part'] = value.upper()
        elif 'Manufacturer Part' not in out and (
                k in ('mpn', 'pn', 'partnumber', 'mfrpn', 'mfrpartnumber')
                or ('manufacturer' in k and ('part' in k or 'pn' in k))):
            out['Manufacturer Part'] = value
        elif 'Manufacturer' not in out and k in ('manufacturer', 'mfr', 'manufacturername',
                                                  'mfg', 'vendor'):
            out['Manufacturer'] = value
    return out


def signed_area(pts):
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1])) / 2


def fracture(outer, holes=()):
    """Merge holes into the outline through zero-width bridges, giving one closed
    outline (EasyEDA regions cannot hold holes). Same idea as KiCad's Fracture()."""
    poly = list(outer)
    if signed_area(poly) < 0:
        poly.reverse()
    pending = []
    for h in holes:
        h = list(h)
        if len(h) < 3:
            continue
        if signed_area(h) > 0:
            h.reverse()
        pending.append(h)
    # bridge the right-most hole first so later rays never cross earlier bridges
    pending.sort(key=lambda h: -max(p[0] for p in h))
    for hole in pending:
        mi = max(range(len(hole)), key=lambda i: (hole[i][0], -hole[i][1]))
        mx, my = hole[mi]
        best, best_x = None, None
        n = len(poly)
        for i in range(n):
            (ax, ay), (bx, by) = poly[i], poly[(i + 1) % n]
            if (ay > my) == (by > my) or ay == by:
                continue
            x = ax + (my - ay) * (bx - ax) / (by - ay)
            if x >= mx and (best_x is None or x < best_x):
                best_x = x
                best = i if ax > bx else (i + 1) % n   # edge end point with larger x
        if best is None:
            best = min(range(n), key=lambda i: (poly[i][0] - mx) ** 2 + (poly[i][1] - my) ** 2)
        else:
            # a reflex vertex inside the ray triangle may block the view: take the one
            # closest in angle to the ray instead
            px, py = poly[best]
            tri = ((mx, my), (best_x, my), (px, py))
            cands = [i for i in range(n) if i != best and poly[i][0] >= mx
                     and _in_triangle(poly[i], tri)]
            if cands:
                best = min(cands, key=lambda i: (abs(math.atan2(poly[i][1] - my,
                                                                poly[i][0] - mx)),
                                                 (poly[i][0] - mx) ** 2))
        ring = hole[mi:] + hole[:mi] + [hole[mi]]
        poly = poly[:best + 1] + ring + poly[best:]
    return poly


def _in_triangle(p, tri):
    (x1, y1), (x2, y2), (x3, y3) = tri
    d1 = (p[0] - x2) * (y1 - y2) - (x1 - x2) * (p[1] - y2)
    d2 = (p[0] - x3) * (y2 - y3) - (x2 - x3) * (p[1] - y3)
    d3 = (p[0] - x1) * (y3 - y1) - (x3 - x1) * (p[1] - y1)
    neg = d1 < 0 or d2 < 0 or d3 < 0
    pos = d1 > 0 or d2 > 0 or d3 > 0
    return not (neg and pos)
