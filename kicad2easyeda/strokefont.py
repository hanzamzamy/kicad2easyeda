"""KiCad "newstroke" stroke font renderer.

Port of KiCad's STROKE_FONT / FONT::getLinePositions logic so that exported
text strokes land exactly where KiCad draws them. All values are in the
caller's length unit (millimetres for the PCB exporter).
"""

import json
import math
import os
import re

STROKE_FONT_SCALE = 1.0 / 21.0
FONT_OFFSET = -8
ITALIC_TILT = 1.0 / 8
INTERLINE_PITCH = 1.68 * 0.9583  # METRICS::m_InterlinePitch * STROKE_FONT LEGACY_FACTOR
SUPER_SUB_SIZE = 0.8
SUBSCRIPT_OFFSET = 0.15
SUPERSCRIPT_OFFSET = -0.35

_glyphs = None


def _load():
    global _glyphs
    if _glyphs is None:
        path = os.path.join(os.path.dirname(__file__), 'newstroke.json')
        with open(path) as f:
            raw = json.load(f)
        _glyphs = [_decode(g) for g in raw]
    return _glyphs


def _decode(data):
    start_x = (ord(data[0]) - ord('R')) * STROKE_FONT_SCALE
    end_x = (ord(data[1]) - ord('R')) * STROKE_FONT_SCALE
    strokes, current = [], []
    for i in range(2, len(data) - 1, 2):
        c0, c1 = data[i], data[i + 1]
        if c0 == ' ' and c1 == 'R':
            if current:
                strokes.append(current)
            current = []
            continue
        x = (ord(c0) - ord('R')) * STROKE_FONT_SCALE - start_x
        y = (ord(c1) - ord('R') + FONT_OFFSET) * STROKE_FONT_SCALE
        current.append((x, y))
    if current:
        strokes.append(current)
    return end_x - start_x, strokes


def _glyph(ch):
    glyphs = _load()
    idx = ord(ch) - 32
    if idx < 0 or idx >= len(glyphs):
        idx = ord('?') - 32
    return glyphs[idx]


_MARKUP = re.compile(r'([~_^])\{((?:[^{}]|\{[^{}]*\})*)\}')


def _runs(text):
    """Split KiCad markup into (text, style) runs; style in '', '_', '^', '~'."""
    runs, pos = [], 0
    for m in _MARKUP.finditer(text):
        if m.start() > pos:
            runs.append((text[pos:m.start()], ''))
        runs.append((m.group(2), m.group(1)))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], ''))
    return runs


def _layout_line(text, size_x, size_y, italic):
    """Return (strokes, overbars, advance) for one line with cursor at (0,0)."""
    strokes, overbars = [], []
    cursor = 0.0
    tilt = ITALIC_TILT if italic else 0.0
    space_w = _glyph(' ')[0]
    for run, style in _runs(text):
        gx, gy, base = size_x, size_y, 0.0
        if style == '_':
            gx, gy = size_x * SUPER_SUB_SIZE, size_y * SUPER_SUB_SIZE
            base = gy * SUBSCRIPT_OFFSET
        elif style == '^':
            gx, gy = size_x * SUPER_SUB_SIZE, size_y * SUPER_SUB_SIZE
            base = gy * SUPERSCRIPT_OFFSET
        run_start = cursor
        for ch in run:
            if ch == ' ':
                cursor += round(gx * space_w, 6)
                continue
            width, glyph_strokes = _glyph(ch)
            for stroke in glyph_strokes:
                pts = []
                for x, y in stroke:
                    px, py = x * gx, y * gy
                    px -= py * tilt
                    pts.append((px + cursor, py + base))
                strokes.append(pts)
            cursor += round(gx * width, 6)
        if style == '~' and cursor > run_start:
            bar_y = -size_y * 1.15
            overbars.append([(run_start, bar_y), (cursor - size_x * 0.2, bar_y)])
    return strokes, overbars, cursor


def render(text, pos, size, thickness, angle=0.0, mirror=False, halign='center',
           valign='center', italic=False, line_spacing=1.0):
    """Render text the way KiCad does.

    pos: anchor (x, y); size: (width, height); angle in degrees (CCW on screen).
    Returns (strokes, anchor) where strokes is a list of point lists and anchor
    is the left-baseline point of the first line (EasyEDA's text origin).
    """
    sx, sy = size
    lines = text.split('\n')
    interline = sy * INTERLINE_PITCH * line_spacing
    laid = [_layout_line(line, sx, sy, italic) for line in lines]

    height = sy * 1.17 + interline * (len(lines) - 1)
    off_x = thickness / 1.52
    off_y = sy - thickness * 0.052
    if valign == 'center':
        off_y -= height / 2
    elif valign == 'bottom':
        off_y -= height

    ox, oy = pos
    rad = math.radians(angle)
    cos_a, sin_a = math.cos(rad), math.sin(rad)

    def xform(x, y):
        # x, y are relative to the text anchor
        if mirror:
            x = -x
        return (ox + x * cos_a + y * sin_a, oy - x * sin_a + y * cos_a)

    out, anchor = [], None
    for i, (strokes, overbars, advance) in enumerate(laid):
        lx = off_x
        if halign == 'center':
            lx = -advance / 2
        elif halign == 'right':
            lx = -(advance + off_x)
        ly = off_y + i * interline
        if anchor is None:
            anchor = xform(lx, ly)
        for stroke in strokes + overbars:
            out.append([xform(x + lx, y + ly) for x, y in stroke])
    return out, anchor
