"""Render an exported EasyEDA Std schematic JSON to one SVG per sheet (dev aid).

    python3 tools/preview_sch.py SCH_project.json OUTDIR
"""

import html
import json
import os
import sys


def text(x, y, s, rot, anchor, size='7pt', color='#000080', weight=''):
    try:
        pt = float(size.rstrip('pt') or 7)
    except ValueError:
        pt = 7
    fs = pt * 0.95  # EasyEDA unit is 10 mil; 1pt ~ 1 unit
    return ('<text x="{x}" y="{y}" font-size="{fs}" font-family="sans-serif" fill="{c}" '
            'text-anchor="{a}" font-weight="{w}" transform="rotate({r} {x} {y})">{t}</text>').format(w=weight or 'normal', 
        x=x, y=y, fs=fs, c=color, a=anchor or 'start', r=rot, t=html.escape(s))


def shape_svg(s):
    out = []
    f = s.split('~')
    t = f[0]
    if t == 'W':
        out.append('<polyline points="%s" stroke="#008800" fill="none" stroke-width="1"/>' % f[1])
    elif t == 'J':
        out.append('<circle cx="%s" cy="%s" r="1.5" fill="#CC0000"/>' % (f[1], f[2]))
    elif t == 'O':
        out.append('<path d="%s" stroke="red" fill="none"/>' % f[4])
    elif t == 'N':
        out.append(text(f[8], f[9], f[5], -float(f[3]), f[7], f[11], '#000080'))
        out.append('<circle cx="%s" cy="%s" r="0.8" fill="#000080"/>' % (f[1], f[2]))
    elif t == 'F':
        segs = s.split('^^')
        v = segs[2].split('~')
        out.append(text(v[2], v[3], v[0], v[4], v[5], v[8], '#000000'))
        for seg in segs[3:]:
            g = seg.split('~')
            if g[0] == 'PL':
                out.append('<polyline points="%s" stroke="black" fill="none"/>' % g[1])
    elif t in ('PL', 'PG'):
        tag = 'polygon' if t == 'PG' else 'polyline'
        out.append('<%s points="%s" stroke="%s" stroke-width="%s" fill="%s"/>'
                   % (tag, f[1], f[2], f[3], f[5] if f[5] not in ('', 'transparent') else 'none'))
    elif t == 'R':
        out.append('<rect x="%s" y="%s" width="%s" height="%s" stroke="%s" stroke-width="%s" '
                   'fill="%s"/>' % (f[1], f[2], f[5], f[6], f[7], f[8],
                                     f[10] if f[10] else 'none'))
    elif t == 'E':
        out.append('<ellipse cx="%s" cy="%s" rx="%s" ry="%s" stroke="%s" fill="%s"/>'
                   % (f[1], f[2], f[3], f[4], f[5], f[8] if f[8] else 'none'))
    elif t == 'A':
        out.append('<path d="%s" stroke="%s" fill="none"/>' % (f[1], f[3]))
    elif t == 'PT':
        out.append('<path d="%s" stroke="%s" fill="none"/>' % (f[1], f[2]))
    elif t == 'T':
        if f[13] != '0':
            out.append(text(f[2], f[3], f[12], f[4], f[14], f[7] or '7pt',
                            f[5], f[8]))
    elif t == 'P':
        segs = s.split('^^')
        out.append('<path d="%s" stroke="#880000" fill="none"/>' % segs[2].split('~')[0])
        for seg, color in ((segs[3], '#000000'), (segs[4], '#880000')):
            g = seg.split('~')
            if g[0] != '0':
                out.append(text(g[1], g[2], g[4], -float(g[3]), g[5], '5pt', color))
    elif t == 'LIB':
        for p in s.split('#@$')[1:]:
            out.extend(shape_svg(p))
    return out


def main():
    doc = json.load(open(sys.argv[1]))
    outdir = sys.argv[2]
    os.makedirs(outdir, exist_ok=True)
    for i, sheet in enumerate(doc['schematics']):
        body = []
        xs, ys = [], []
        for s in sheet['dataStr']['shape']:
            body.extend(shape_svg(s))
            f = s.split('~')
            try:
                xs.append(float(f[1]))
                ys.append(float(f[2]))
            except (ValueError, IndexError):
                pass
        x0, y0 = min(xs) - 20, min(ys) - 20
        w, h = max(xs) - x0 + 40, max(ys) - y0 + 40
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="%s %s %s %s" width="%d" '
               'height="%d"><rect x="%s" y="%s" width="%s" height="%s" fill="white"/>%s</svg>'
               % (x0, y0, w, h, w * 2, h * 2, x0, y0, w, h, ''.join(body)))
        name = '%d_%s.svg' % (i, sheet['title'])
        with open(os.path.join(outdir, name), 'w') as fh:
            fh.write(svg)
        print(name)


if __name__ == '__main__':
    main()
