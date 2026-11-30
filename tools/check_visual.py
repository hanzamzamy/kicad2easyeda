"""Visual parity: plot every layer of the original board and of our EasyEDA export
(re-imported by KiCad's EasyEDA importer) and compare the pixels.

    /usr/bin/python3 tools/check_visual.py board.kicad_pcb [workdir] [--tol MM]

Needs kicad-cli, the pcbnew Python module, rsvg-convert and ImageMagick (magick).
Per layer it prints the ink area only in KiCad / only in the export (mm^2, beyond
--tol, default 0.1 mm) and writes diff_<layer>.png: black = both, red = only KiCad,
blue = only the export.

Text hidden in the export (display "none") is removed before the re-import, because
KiCad's importer shows it while EasyEDA does not. TrueType text whose font is not
installed is drawn by kicad-cli in a substitute font (or not at all); the export uses
KiCad's cached outlines, so such text shows up as a difference that is not real.
"""

import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from kicad2easyeda import export_project  # noqa: E402

PX_PER_MM = 20
# copper, mask and paste: compared through KiCad's importer (pads, zones, vias)
IMPORTED = ['F.Cu', 'In1.Cu', 'In2.Cu', 'In3.Cu', 'In4.Cu', 'In5.Cu', 'In6.Cu', 'B.Cu',
            ]
# graphics layers: the importer drops footprint regions there, so the EasyEDA JSON is
# drawn directly. KiCad layers -> EasyEDA layer id
DRAWN = [('Edge.Cuts', '10'), ('F.Paste', '5'), ('B.Paste', '6'), ('F.Mask', '7'),
         ('B.Mask', '8'), ('F.Silkscreen', '3'), ('B.Silkscreen', '4'),
         ('F.Fab', '13'), ('B.Fab', '14'), ('User.Drawings,User.Comments,Margin,' + ','.join('User.%d' % i for i in range(1, 10)), '12'),
         ('User.Eco1,User.Eco2', '15')]
UNIT_MM = 0.254


def strip_hidden(path, out):
    doc = json.load(open(path))

    def visible(part):
        f = part.split('~')
        return not (f[0] == 'TEXT' and len(f) > 12 and f[12] == 'none')

    doc['shape'] = ['#@$'.join(p for p in s.split('#@$') if visible(p))
                    for s in doc['shape'] if visible(s.split('#@$')[0])]
    json.dump(doc, open(out, 'w'))


def draw_json(doc, lid, png):
    """Plot one EasyEDA layer of the JSON like kicad-cli does: page = board-edge bbox."""
    items, edge = [], []
    for shape in doc['shape']:
        for part in shape.split('#@$'):
            f = part.split('~')
            kind = f[0]
            if kind == 'TRACK':
                layer, el = f[2], ('line', float(f[1]), f[4])
            elif kind == 'ARC':
                layer, el = f[2], ('path', float(f[1]), f[4])
            elif kind == 'CIRCLE':
                layer, el = f[5], ('circle', float(f[4]), f[1:4])
            elif kind == 'SOLIDREGION' and f[4] == 'solid':
                layer, el = f[1], ('fill', 0, f[3])
            elif kind == 'PAD' and lid in ('5', '6', '7', '8'):
                # paste / mask opening of a pad: pad shape grown by its expansion
                side = {'1': '1', '2': '2', '11': '12'}.get(f[6], '')
                want = {'5': '1', '6': '2', '7': '1', '8': '2'}[lid]
                if want not in side or (lid in ('5', '6') and f[6] == '11'):
                    continue
                layer = lid
                w, h = float(f[4]), float(f[5])
                exp = float((f[17] if lid in ('5', '6') else f[18]) or 0)
                if exp <= -min(w, h) / 2 + 0.01:
                    continue
                if f[1] in ('RECT', 'POLYGON'):
                    el = ('pad', 2 * exp, 'M %s Z' % f[10])
                elif f[1] == 'ELLIPSE':
                    el = ('pad', 2 * exp, 'M %s %s m %f 0 a %f %f 0 1 0 %f 0 a %f %f 0 1 0 %f 0'
                          % (f[2], f[3], -w / 2, w / 2, w / 2, w, w / 2, w / 2, -w))
                else:   # OVAL: stroke between its two end points
                    el = ('line', min(w, h) + 2 * exp, f[10])
            elif kind == 'HOLE' and lid in ('7', '8'):
                # a drilled NPTH goes through the mask anyway, as with KiCad's opening
                layer, el = lid, ('fill', 0, 'M %s %s m -%s 0 a %s %s 0 1 0 %f 0 a %s %s 0 1 0 '
                                  '-%f 0' % (f[1], f[2], f[3], f[3], f[3], 2 * float(f[3]),
                                             f[3], f[3], 2 * float(f[3])))
            elif kind == 'TEXT' and f[12] != 'none':
                layer, el = f[7], ('path', float(f[4]), f[11])
            else:
                continue
            if layer == '10':
                edge.append(el)
            if layer == lid:
                items.append(el)
    xs, ys = [], []
    for kind, w, d in edge:
        if kind == 'circle':
            cx, cy, r = map(float, d)
            xs += [cx - r, cx + r]
            ys += [cy - r, cy + r]
            continue
        nums = [float(v) for v in re.findall(r'-?\d+(?:\.\d+)?', re.sub(r'A[^A-Z]*', '', d))]
        if kind == 'path':     # arcs: end points only; good enough for the bbox
            nums = [float(v) for v in re.findall(r'-?\d+(?:\.\d+)?',
                                                 re.sub(r'A( [^ ]+){5}', '', d))]
        xs += nums[0::2]     # kicad-cli crops to the outline itself, not its stroke
        ys += nums[1::2]
    if not xs:
        return False
    x0, y0 = min(xs), min(ys)
    wu, hu = max(xs) - x0, max(ys) - y0
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%fmm" height="%fmm" '
           'viewBox="%f %f %f %f">' % (wu * UNIT_MM, hu * UNIT_MM, x0, y0, wu, hu)]
    for kind, w, d in items:
        stroke = 'stroke="black" stroke-width="%f" stroke-linecap="round" ' \
                 'stroke-linejoin="round" fill="none"' % w
        if kind == 'line':
            out.append('<polyline points="%s" %s/>' % (d, stroke))
        elif kind == 'path':
            out.append('<path d="%s" %s/>' % (d, stroke))
        elif kind == 'circle':
            out.append('<circle cx="%s" cy="%s" r="%s" %s/>' % (d[0], d[1], d[2], stroke))
        elif kind == 'pad' and w >= 0:
            out.append('<path d="%s" fill="black" stroke="black" stroke-width="%f" '
                       'stroke-linejoin="miter"/>' % (d, w))
        elif kind == 'pad':     # negative expansion: shrink this pad only, via a mask
            n = len(out)
            out.append('<mask id="m%d" maskUnits="userSpaceOnUse" x="%f" y="%f" width="%f" '
                       'height="%f"><path d="%s" fill="white" stroke="black" '
                       'stroke-width="%f"/></mask><path d="%s" fill="black" mask="url(#m%d)"/>'
                       % (n, x0, y0, wu, hu, d, -w, d, n))
        else:
            out.append('<path d="%s" fill="black"/>' % d)
    out.append('</svg>')
    svg = png[:-4] + '.svg'
    open(svg, 'w').write('\n'.join(out))
    dpi = str(PX_PER_MM * 25.4)
    subprocess.run(['rsvg-convert', '-d', dpi, '-p', dpi, '-b', 'white', svg, '-o', png],
                   check=True)
    magick(png, '-colorspace', 'gray', '-threshold', '50%', '-negate', png)
    return True


def magick(*args):
    return subprocess.run(['magick'] + list(args), check=True, capture_output=True,
                          text=True).stdout.strip()


def render(board, layer, png):
    svg = png[:-4] + '.svg'
    r = subprocess.run(['kicad-cli', 'pcb', 'export', 'svg', '--mode-single',
                        '--page-size-mode', '2', '--exclude-drawing-sheet', '--black-and-white',
                        '--drill-shape-opt', '0', '-l', layer, '-o', svg, board],
                       capture_output=True)
    if r.returncode or not os.path.exists(svg):
        return False
    dpi = str(PX_PER_MM * 25.4)
    subprocess.run(['rsvg-convert', '-d', dpi, '-p', dpi, '-b', 'white', svg, '-o', png],
                   check=True)
    # ink = white on black
    magick(png, '-colorspace', 'gray', '-threshold', '50%', '-negate', png)
    return True


def compare(a, b, work, layer, tol_px):
    a_dil, b_dil = os.path.join(work, 'a_dil.png'), os.path.join(work, 'b_dil.png')
    disk = 'Disk:%g' % tol_px
    magick(a, '-morphology', 'Dilate', disk, a_dil)
    magick(b, '-morphology', 'Dilate', disk, b_dil)
    w, h = magick(a, '-format', '%w %h', 'info:').split()
    if magick(b, '-format', '%w %h', 'info:').split() != [w, h]:
        magick(b, '-extent', '%sx%s' % (w, h), '-background', 'black', b)
        magick(b_dil, '-extent', '%sx%s' % (w, h), b_dil)
    only = []
    safe = layer.replace('.', '_')
    for x, y_dil, tag in ((a, b_dil, 'kicad'), (b, a_dil, 'export')):
        # pixels beyond the tolerance, kept as an image for inspection
        beyond = os.path.join(work, 'only_%s_%s.png' % (tag, safe))
        magick(x, '(', y_dil, '-negate', ')', '-compose', 'Multiply', '-composite', beyond)
        out = magick(beyond, '-format', '%[fx:mean*w*h]', 'info:')
        only.append(float(out) / PX_PER_MM ** 2)
    ink = float(magick(a, '-format', '%[fx:mean*w*h]', 'info:')) / PX_PER_MM ** 2
    # diff image: red = only KiCad, blue = only export, black = both
    magick('(', b, '-negate', ')', '(', a, b, '-compose', 'Lighten', '-composite', '-negate', ')',
           '(', a, '-negate', ')', '-combine', os.path.join(work, 'diff_%s.png' % safe))
    return ink, only[0], only[1]


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    tol = float(sys.argv[sys.argv.index('--tol') + 1]) if '--tol' in sys.argv else 0.1
    if '--tol' in sys.argv:
        args.remove(sys.argv[sys.argv.index('--tol') + 1])
    src = os.path.abspath(args[0])
    work = args[1] if len(args) > 1 else tempfile.mkdtemp(prefix='vis_')
    os.makedirs(work, exist_ok=True)
    res = export_project(src, os.path.join(work, 'out'), schematic=False)
    js = os.path.join(work, 'visible.json')
    strip_hidden(res.files['pcb'], js)
    rt = os.path.join(work, 'rt.kicad_pcb')
    subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), 'check_drc.py'),
                    '--import', js, rt], capture_output=True)
    if not os.path.exists(rt):
        sys.exit('KiCad could not import ' + js)
    print('%s  (diff images in %s)' % (os.path.basename(src), work))
    print('  %-14s %10s %12s %12s' % ('layer', 'ink mm2', 'only KiCad', 'only export'))
    a, b = os.path.join(work, 'a.png'), os.path.join(work, 'b.png')
    doc = json.load(open(js))
    head = open(src).read().split('(setup')[0]
    enabled = set(re.findall(r'"([A-Za-z0-9.]+)"', head.split('(layers', 1)[1])) \
        if '(layers' in head else set()
    rows = [(layer, 'imported') for layer in IMPORTED if layer in enabled] + DRAWN
    for layer, how in rows:
        if not render(src, layer, a):
            continue
        if how == 'imported':
            if not render(rt, layer, b):
                continue
        elif not draw_json(doc, how, b):
            print('  %-14s no board outline: graphics layers not compared' % layer)
            break
        ink, oa, ob = compare(a, b, work, layer.split(',')[0], tol * PX_PER_MM)
        if ink == 0 and ob == 0:
            continue
        mark = '   <--' if max(oa, ob) > 0.01 * max(ink, 1) else ''
        print('  %-14s %10.2f %12.3f %12.3f%s' % (layer.split(',')[0], ink, oa, ob, mark))

if __name__ == '__main__':
    main()
