"""KiCad .kicad_pcb -> EasyEDA Standard PCB document (docType 3)."""

import math
import re

from . import qrcode, strokefont
from .common import (EDITOR_VERSION, bom_fields, fracture, IdGen, arc_center, arc_points, arc_sweep, clean_field,
                     num, rotate)
from .sexpr import Node, Str

MM = 1 / 0.254          # EasyEDA unit is 10 mil
ORIGIN = (4000.0, 3000.0)
MAX_ERR = 0.005         # mm, arc approximation error for polygons

SILK, PASTE, MASK, FAB, CRTYD = 'SilkS', 'Paste', 'Mask', 'Fab', 'CrtYd'

LAYER_MAP = {
    'F.Cu': 1, 'B.Cu': 2,
    'F.SilkS': 3, 'B.SilkS': 4,
    'F.Paste': 5, 'B.Paste': 6,
    'F.Mask': 7, 'B.Mask': 8,
    'Edge.Cuts': 10,
    'Dwgs.User': 12, 'Cmts.User': 12, 'Margin': 12,
    'F.Fab': 13, 'B.Fab': 14,
    'Eco1.User': 15, 'Eco2.User': 15,
    'F.CrtYd': 99, 'B.CrtYd': 99,
}

LAYER_DEFS = [
    (1, 'TopLayer', '#FF0000'), (2, 'BottomLayer', '#0000FF'),
    (3, 'TopSilkLayer', '#FFCC00'), (4, 'BottomSilkLayer', '#66CC33'),
    (5, 'TopPasteMaskLayer', '#808080'), (6, 'BottomPasteMaskLayer', '#800000'),
    (7, 'TopSolderMaskLayer', '#800080'), (8, 'BottomSolderMaskLayer', '#AA00FF'),
    (9, 'Ratlines', '#6464FF'), (10, 'BoardOutLine', '#FF00FF'),
    (11, 'Multi-Layer', '#C0C0C0'), (12, 'Document', '#FFFFFF'),
    (13, 'TopAssembly', '#33CC99'), (14, 'BottomAssembly', '#5555FF'),
    (15, 'Mechanical', '#F022F0'), (19, '3DModel', '#66CCFF'),
]
INNER_COLORS = ['#999966', '#008000', '#00FF00', '#BC8E00', '#70DBFA', '#00CC66', '#9966FF',
                '#800080', '#008080', '#15935F', '#000080', '#00B400', '#2E4756', '#99842F',
                '#FFFFAA', '#99842F', '#2E4756', '#3535FF', '#8000BC', '#43AE5F', '#C3ECCE',
                '#728978', '#39503F', '#0C715D', '#5A8A80', '#2B937E', '#23999D', '#45B4E3',
                '#215DA1', '#4564D7', '#6969E9', '#9069E9']

OBJECTS = ['All~true~false', 'Component~true~true', 'Prefix~true~true', 'Name~true~false',
           'Track~true~true', 'Pad~true~true', 'Via~true~true', 'Hole~true~true',
           'Copper_Area~true~true', 'Circle~true~true', 'Arc~true~true',
           'Solid_Region~true~true', 'Text~true~true', 'Image~true~true', 'Rect~true~true',
           'Dimension~true~true', 'Protractor~true~true']


def layer_id(name):
    if name in LAYER_MAP:
        return LAYER_MAP[name]
    m = re.match(r'In(\d+)\.Cu$', name)
    if m:
        return 20 + int(m.group(1))
    if name.startswith('User.'):
        return 12
    return None


def is_copper(lid):
    return lid in (1, 2) or 21 <= lid <= 52


class Xform:
    """Footprint-local -> board transform (millimetres)."""

    def __init__(self, x=0.0, y=0.0, angle=0.0):
        self.x, self.y, self.angle = x, y, angle

    def __call__(self, px, py):
        rx, ry = rotate(px, py, self.angle)
        return self.x + rx, self.y + ry


IDENTITY = Xform()


def pts_of(node):
    """Points of a (pts ...) node; arcs are expanded into polylines."""
    out = []
    for item in node.children():
        if item.tag == 'xy':
            out.append((float(item[1]), float(item[2])))
        elif item.tag == 'arc':
            s, m, e = (_xy(item.find(k)) for k in ('start', 'mid', 'end'))
            out.extend(_arc_poly(s, m, e)[0 if not out else 1:])
    return out


def _xy(node, i=1):
    return float(node[i]), float(node[i + 1])


def _arc_poly(s, m, e, max_err=MAX_ERR):
    c = arc_center(s, m, e)
    if c is None:
        return [s, e]
    r = math.hypot(s[0] - c[0], s[1] - c[1])
    a0 = math.degrees(math.atan2(s[1] - c[1], s[0] - c[0]))
    return arc_points(c, r, a0, arc_sweep(s, m, e, c), max_err)


class PcbExporter:
    def __init__(self, board, nets, warn, project=None, title='PCB'):
        self.b = board
        self.nets = nets
        self.warn = warn
        self.project = project or {}
        self.title = title
        self.gid = IdGen(1000)
        self.shapes = []
        self.text_vars = self._text_vars()
        self.copper_count = 2
        self.inner_layers = []
        for lyr in (board.find('layers') or Node(['layers'])).children():
            m = re.match(r'In(\d+)\.Cu$', lyr[1])
            if m:
                self.inner_layers.append(int(m.group(1)))
        self.copper_count = 2 + len(self.inner_layers)
        self.ox, self.oy = self._origin()
        setup = board.find('setup') or Node(['setup'])
        self.mask_margin = setup.num('pad_to_mask_clearance', 0.0)
        self.paste_margin = setup.num('pad_to_paste_clearance', 0.0)

    # ---------------------------------------------------------------- utils
    def _text_vars(self):
        tv = {}
        tb = self.b.find('title_block')
        if tb is not None:
            for key, tag in (('TITLE', 'title'), ('ISSUE_DATE', 'date'), ('REVISION', 'rev'),
                             ('COMPANY', 'company')):
                if tb.find(tag) is not None:
                    tv[key] = tb.value(tag)
            for c in tb.findall('comment'):
                tv['COMMENT%s' % c[1]] = c[2]
        tv.update(self.project.get('text_variables', {}) or {})
        return tv

    def _origin(self):
        xs, ys = [], []
        for item in self.b.children():
            if item.tag and item.tag.startswith('gr_') and item.value('layer') == 'Edge.Cuts':
                for tag in ('start', 'end', 'center', 'mid'):
                    n = item.find(tag)
                    if n is not None:
                        xs.append(float(n[1]))
                        ys.append(float(n[2]))
                p = item.find('pts')
                if p is not None:
                    for x, y in pts_of(p):
                        xs.append(x)
                        ys.append(y)
        if not xs:
            for fp in self.b.findall('footprint'):
                x, y = _xy(fp.find('at'))
                xs.append(x)
                ys.append(y)
        if not xs:
            return 0.0, 0.0
        return min(xs), min(ys)

    def E(self, x, y):
        return ORIGIN[0] + (x - self.ox) * MM, ORIGIN[1] + (y - self.oy) * MM

    def P(self, pts):
        """Board mm points -> 'x y x y ...' in EasyEDA units."""
        out = []
        for x, y in pts:
            ex, ey = self.E(x, y)
            out.append(num(ex))
            out.append(num(ey))
        return ' '.join(out)

    def path(self, contours):
        parts = []
        for c in contours:
            if len(c) < 2:
                continue
            ex, ey = self.E(*c[0])
            seg = ['M %s %s L' % (num(ex), num(ey))]
            for x, y in c[1:]:
                ex, ey = self.E(x, y)
                seg.append('%s %s' % (num(ex), num(ey)))
            parts.append(' '.join(seg) + ' Z')
        return ' '.join(parts)

    def net(self, node):
        # KiCad 10: (net "name"); older: (net 3) or (net 3 "name") with a top-level table
        n = node.find('net')
        if n is None or len(n) < 2:
            return ''
        if len(n) > 2:
            name = n[2]
        elif isinstance(n[1], Str):
            name = n[1]
        else:
            name = self._net_by_code(n[1])
        return self.nets(name)

    def _net_by_code(self, code):
        if not hasattr(self, '_netcodes'):
            self._netcodes = {n[1]: n[2] for n in self.b.findall('net') if len(n) > 2}
        return self._netcodes.get(code, '')

    @staticmethod
    def stroke_width(node):
        s = node.find('stroke')
        if s is not None:
            return s.num('width', 0.0)
        return node.num('width', 0.0)

    @staticmethod
    def filled(node):
        f = node.find('fill')
        if f is None:
            return False
        v = f[1] if len(f) > 1 else 'yes'
        if isinstance(v, Node):
            v = f.value('type', 'none')
        return v in ('yes', 'solid', 'hatch', 'reverse_hatch', 'cross_hatch')

    # ---------------------------------------------------------------- emitters
    def track(self, pts, width, lid, net=''):
        if len(pts) < 2:
            return
        if max(math.hypot(x - pts[0][0], y - pts[0][1]) for x, y in pts) < 0.001:
            return    # sub-micron stub: zero length once rounded, flagged as dangling
        p = self.P(pts)
        self.shapes.append('TRACK~%s~%d~%s~%s~%s~0' % (num(width * MM), lid, net, p,
                                                       self.gid()))

    def arc(self, s, m, e, width, lid, net=''):
        c = arc_center(s, m, e)
        if c is None:
            self.track([s, e], width, lid, net)
            return
        sweep = arc_sweep(s, m, e, c)
        if abs(sweep) >= 359.99:
            r = math.hypot(s[0] - c[0], s[1] - c[1])
            self.circle(c, r, width, lid, net)
            return
        r = math.hypot(s[0] - c[0], s[1] - c[1]) * MM
        sx, sy = self.E(*s)
        ex, ey = self.E(*e)
        d = 'M %s %s A %s %s 0 %d %d %s %s' % (num(sx), num(sy), num(r), num(r),
                                               1 if abs(sweep) > 180 else 0,
                                               1 if sweep > 0 else 0, num(ex), num(ey))
        self.shapes.append('ARC~%s~%d~%s~%s~~%s~0' % (num(width * MM), lid, net, d, self.gid()))

    def circle(self, c, r, width, lid, net=''):
        cx, cy = self.E(*c)
        self.shapes.append('CIRCLE~%s~%s~%s~%s~%d~%s~0~%s~' % (num(cx), num(cy), num(r * MM),
                                                               num(width * MM), lid, self.gid(),
                                                               net))

    def region(self, outer, lid, net='', kind='solid', holes=()):
        """One filled outline. EasyEDA regions hold a single contour, so holes are
        bridged into the outline."""
        if len(outer) < 3:
            return
        d = self.path([fracture(outer, holes) if holes else outer])
        if d:
            self.shapes.append('SOLIDREGION~%d~%s~%s~%s~%s~~~~0' % (lid, net, d, kind, self.gid()))

    # ---------------------------------------------------------------- graphics
    def graphic(self, node, xf=IDENTITY, net=''):
        tag = node.tag.split('_', 1)[1] if node.tag[:3] in ('gr_', 'fp_') else node.tag
        lname = node.value('layer')
        lid = layer_id(lname) if lname else None
        if tag in ('text', 'text_box', 'barcode', 'dimension', 'image', 'table', 'reference'):
            return self.text_like(node, xf, tag)
        if lid is None:
            if lname:
                self.warn.add('Layer %s has no EasyEDA equivalent; items skipped' % lname)
            return
        if lid == 10:
            net = ''
        elif not is_copper(lid):
            net = ''
        elif not net:
            net = self.net(node)
        w = self.stroke_width(node)
        filled = self.filled(node) and lid != 10
        if tag == 'line':
            self.track([xf(*_xy(node.find('start'))), xf(*_xy(node.find('end')))], w, lid, net)
        elif tag == 'arc':
            s, m, e = (xf(*_xy(node.find(k))) for k in ('start', 'mid', 'end'))
            self.arc(s, m, e, w, lid, net)
        elif tag == 'circle':
            c = xf(*_xy(node.find('center')))
            e = xf(*_xy(node.find('end')))
            r = math.hypot(e[0] - c[0], e[1] - c[1])
            if filled:
                self.region(arc_points(c, r + w / 2, 0, 360, MAX_ERR)[:-1], lid, net)
            else:
                self.circle(c, r, w, lid, net)
        elif tag == 'rect':
            (x1, y1), (x2, y2) = _xy(node.find('start')), _xy(node.find('end'))
            radius = node.num('radius', 0.0)
            corners = _rect_outline(x1, y1, x2, y2, radius)
            pts = [xf(x, y) for x, y in corners]
            if filled:
                self.region(pts, lid, net)
                if w > 0:
                    self.track(pts + pts[:1], w, lid, net)
            else:
                self.track(pts + pts[:1], w, lid, net)
        elif tag == 'poly':
            pts = [xf(x, y) for x, y in pts_of(node.find('pts'))]
            if filled:
                self.region(pts, lid, net)
                if w > 0:
                    self.track(pts + pts[:1], w, lid, net)
            else:
                self.track(pts + pts[:1], w, lid, net)
        elif tag in ('curve', 'bezier'):
            ctrl = [xf(x, y) for x, y in pts_of(node.find('pts'))]
            if len(ctrl) == 4:
                self.track(_bezier(ctrl), w, lid, net)
        else:
            self.warn.add('Unsupported graphic "%s" skipped' % node.tag)

    # ---------------------------------------------------------------- text
    def text_like(self, node, xf, tag):
        if tag == 'text':
            self.text(node, xf, 'L')
        elif tag == 'text_box':
            self.warn.add('Text boxes exported as plain text (border dropped)')
            self.text(node, xf, 'L', box=True)
        elif tag == 'dimension':
            self.dimension(node)
        elif tag == 'barcode':
            self.barcode(node, xf)
        else:
            self.warn.add('Unsupported item "%s" skipped' % node.tag)

    def expand(self, text, fields=None):
        fields = fields or {}

        def repl(m):
            key = m.group(1)
            if key in fields:
                return fields[key]
            if key.upper() in self.text_vars:
                return self.text_vars[key.upper()]
            if key in self.text_vars:
                return self.text_vars[key]
            return m.group(0)

        for _ in range(3):
            new = re.sub(r'\$\{([^}]+)\}', repl, text)
            if new == text:
                break
            text = new
        return text

    def text(self, node, xf, kind, fields=None, in_footprint=False, box=False):
        # (property "Name" "text" ...), (fp_text user "text" ...), (gr_text "text" ...)
        content = node[2] if node.tag in ('property', 'fp_text') else node[1]
        effects = node.find('effects') or Node(['effects'])
        hidden = node.flag('hide') or effects.flag('hide')
        lname = node.value('layer')
        lid = layer_id(lname) if lname else None
        if lid is None or lid == 10:
            return
        text = self.expand(str(content), fields)
        if not text.strip():
            return
        font = effects.find('font') or Node(['font'])
        size = font.find('size')
        h, wd = (float(size[1]), float(size[2])) if size is not None else (1.0, 1.0)
        thick = font.num('thickness', 0.0)
        bold = font.flag('bold')
        italic = font.flag('italic')
        if thick <= 0:
            thick = min(h, wd) / (5.0 if bold else 8.0)
        just = effects.find('justify')
        jflags = just.atoms() if just is not None else []
        halign = 'left' if 'left' in jflags else 'right' if 'right' in jflags else 'center'
        valign = 'top' if 'top' in jflags else 'bottom' if 'bottom' in jflags else 'center'
        mirror = 'mirror' in jflags
        if box:
            halign = halign if just is not None else 'left'
            valign = 'top'
        at = node.find('at')
        if at is None and box:
            s = node.find('start')
            at = Node(['at', s[1], s[2], node.value('angle', '0')])
        px, py = _xy(at)
        angle = float(at[3]) if len(at) > 3 and not isinstance(at[3], Node) and \
            re.fullmatch(r'-?[\d.]+', str(at[3])) else 0.0
        bx, by = xf(px, py)
        keep_upright = in_footprint and not node.flag('unlocked') and \
            not (len(at) > 3 and 'unlocked' in at.atoms())
        draw_angle = angle % 360.0
        if keep_upright:
            while draw_angle > 90:
                draw_angle -= 180
            while draw_angle <= -90:
                draw_angle += 180
        layer_node = node.find('layer')
        knockout = effects.flag('knockout') or node.flag('knockout') or \
            (layer_node is not None and 'knockout' in layer_node.atoms())

        cache = node.find('render_cache')
        font_face = font.value('face', '') or ''
        if cache is not None and font_face:
            # EasyEDA does not have the font and would re-render the text with a
            # substitute (different size and position), so export KiCad's cached glyph
            # outlines as filled regions; holes are wound opposite to their outline so
            # they stay open under any fill rule.
            if hidden:
                return
            glyphs = []
            for poly in cache.findall('polygon'):
                rings = [r for r in (pts_of(p) for p in poly.findall('pts')) if len(r) >= 3]
                if rings:
                    glyphs.append(rings)
            if knockout:
                self.knockout_regions(glyphs, (bx, by), draw_angle,
                                      max(thick / 2, h / 9.0), lid)
            else:
                for rings in glyphs:
                    self.region(rings[0], lid, holes=rings[1:])
            self.warn.add('TrueType text "%s" (font "%s") exported as filled outlines, '
                          'not editable text' % (clean_field(text), font_face))
            return
        else:
            strokes, anchor = strokefont.render(text, (bx, by), (wd, h), thick, draw_angle,
                                                mirror, halign, valign, italic)
            if knockout:
                if not hidden:
                    self.knockout_strokes(strokes, (bx, by), draw_angle, thick,
                                          max(thick / 2, h / 9.0), lid)
                return
            segs = []
            for s in strokes:
                if len(s) < 2:
                    continue
                ex, ey = self.E(*s[0])
                segs.append('M %s %s L %s' % (num(ex), num(ey), self.P(s[1:])))
            d = ' '.join(segs)
            font_face = ''
        ax, ay = self.E(*anchor)
        mirror_flag = 1 if mirror or lid in (2, 4, 6, 8, 14) else 0
        self.shapes.append('TEXT~%s~%s~%s~%s~%s~%d~%d~~%s~%s~%s~%s~%s~%s~0~%s' % (
            kind, num(ax), num(ay), num(thick * MM), num(draw_angle % 360), mirror_flag, lid,
            num(h / 0.8 * MM), clean_field(text), d, 'none' if hidden else '', self.gid(),
            clean_field(font_face), 'pinpart' if kind == 'L' else ''))

    def knockout_regions(self, glyphs, pos, angle, margin, lid):
        """KiCad knockout text: the text's bounding box (in the text frame, grown by
        margin) with the glyphs cut out (port of PCB_TEXT::buildBoundingHull)."""
        frame = [rotate(x - pos[0], y - pos[1], -angle) for g in glyphs for r in g for x, y in r]
        if not frame:
            return
        x1, x2 = min(p[0] for p in frame) - margin, max(p[0] for p in frame) + margin
        y1, y2 = min(p[1] for p in frame) - margin, max(p[1] for p in frame) + margin
        box = []
        for cx, cy in ((x1, y1), (x2, y1), (x2, y2), (x1, y2)):
            rx, ry = rotate(cx, cy, angle)
            box.append((pos[0] + rx, pos[1] + ry))
        self.region(box, lid, holes=[g[0] for g in glyphs])
        for g in glyphs:              # counters (inside of "o", "a", ...) are filled again
            for hole in g[1:]:
                self.region(hole, lid)

    def knockout_strokes(self, strokes, pos, angle, thick, margin, lid):
        """Knockout stroke-font text: the bounding box with the pen strokes cut out.
        EasyEDA regions cannot hold overlapping holes, so the box is cut into rows; on
        each row the strokes (capsules) cover exact x intervals, and the gaps between
        them are chained from row to row into polygons."""
        r = thick / 2
        segs = []
        for st in strokes:
            pts = [rotate(x - pos[0], y - pos[1], -angle) for x, y in st]
            segs += list(zip(pts, pts[1:])) if len(pts) > 1 else [(pts[0], pts[0])]
        if not segs:
            return
        xs = [c for a, b in segs for c in (a[0], b[0])]
        ys = [c for a, b in segs for c in (a[1], b[1])]
        x1, x2 = min(xs) - r - margin, max(xs) + r + margin
        y1, y2 = min(ys) - r - margin, max(ys) + r + margin
        step = 0.02
        rows = max(1, int(math.ceil((y2 - y1) / step)))
        step = (y2 - y1) / rows
        polys, active = [], []      # active: [left points, right points, (gl, gr)]

        def close(a, y):
            left, right, (gl, gr) = a
            left.append((gl, y))
            right.append((gr, y))
            polys.append(left + right[::-1])

        for i in range(rows):
            y = y1 + (i + 0.5) * step
            cover = sorted(iv for a, b in segs for iv in [_capsule_span(a, b, r, y)] if iv)
            gaps, x = [], x1
            for lo, hi in cover:
                if lo > x + 1e-9:
                    gaps.append((x, min(lo, x2)))
                x = max(x, hi)
            if x < x2 - 1e-9:
                gaps.append((x, x2))
            nxt = []
            used = set()
            for g in gaps:
                hits = [k for k, a in enumerate(active) if a[2][0] < g[1] and g[0] < a[2][1]]
                back = [h for h in hits if sum(1 for q in gaps
                                               if active[h][2][0] < q[1] and q[0] < active[h][2][1]) == 1]
                if len(hits) == 1 and back and hits[0] not in used:
                    a = active[hits[0]]
                    used.add(hits[0])
                    a[0].append((g[0], y))
                    a[1].append((g[1], y))
                    a[2] = g
                    nxt.append(a)
                else:
                    nxt.append([[(g[0], y - step / 2), (g[0], y)],
                                [(g[1], y - step / 2), (g[1], y)], g])
            for k, a in enumerate(active):
                if k not in used:
                    close(a, y - step / 2)
            active = nxt
        for a in active:
            close(a, y2)
        for poly in polys:
            out = []
            for px, py in poly:
                rx, ry = rotate(px, py, angle)
                out.append((pos[0] + rx, pos[1] + ry))
            self.region(out, lid)

    def barcode(self, node, xf):
        """QR codes are generated and exported as filled regions (port of
        PCB_BARCODE::AssembleBarcode); other symbologies are skipped."""
        lid = layer_id(node.value('layer'))
        kind = node.value('type', 'qr')
        if lid is None:
            return
        if kind != 'qr':
            self.warn.add('Barcode type "%s" is not supported and was skipped' % kind)
            return
        text = self.expand(str(node.value('text', '')))
        if not text:
            return
        try:
            modules = qrcode.encode(text, node.value('ecc_level', 'L'))
        except ValueError:
            self.warn.add('Barcode "%s" too long to encode; skipped' % text)
            return
        at = node.find('at')
        px, py = _xy(at)
        angle = float(at[3]) if len(at) > 3 else 0.0
        w, h = _xy(node.find('size'))
        n = len(modules)
        mw, mh = w / n, h / n
        dark = lambda x, y: modules[y][x]  # noqa: E731
        rects = []
        if node.flag('knockout'):
            margin = max(math.ceil(min(w, h) * 0.1 / 0.1 - 1e-9) * 0.1,
                         *(_xy(node.find('margins')) if node.find('margins') is not None else (0,)))
            dark = lambda x, y: not modules[y][x]  # noqa: E731
            rects += [(-w / 2 - margin, -h / 2 - margin, w / 2 + margin, -h / 2),
                      (-w / 2 - margin, h / 2, w / 2 + margin, h / 2 + margin),
                      (-w / 2 - margin, -h / 2, -w / 2, h / 2),
                      (w / 2, -h / 2, w / 2 + margin, h / 2)]
        for y in range(n):
            x = 0
            while x < n:
                if dark(x, y):
                    x0 = x
                    while x < n and dark(x, y):
                        x += 1
                    rects.append((-w / 2 + x0 * mw, -h / 2 + y * mh, -w / 2 + x * mw,
                                  -h / 2 + (y + 1) * mh))
                else:
                    x += 1
        back = lid in (2, 4, 6, 8, 14)
        contours = []
        for x1, y1, x2, y2 in rects:
            pts = []
            for cx, cy in ((x1, y1), (x2, y1), (x2, y2), (x1, y2)):
                if back:
                    cx = -cx
                rx, ry = rotate(cx, cy, angle)
                pts.append(xf(px + rx, py + ry))
            contours.append(pts)
        for c in contours:
            self.region(c, lid)
        if not node.flag('hide'):
            th = node.num('text_height', 1.0)
            txt = Node(['gr_text', text, Node(['at', str(px), str(py + h / 2 + 1 + th / 2)]),
                        Node(['layer', node.value('layer')]),
                        Node(['effects', Node(['font', Node(['size', str(th), str(th)])])])])
            self.text(txt, xf, 'L')
            if angle:
                self.warn.add('Rotated barcode captions are placed unrotated')

    def dimension(self, node):
        lid = layer_id(node.value('layer'))
        if lid is None:
            return
        style = node.find('style') or Node(['style'])
        w = style.num('thickness', 0.1)
        for seg in _dimension_segments(node, style):
            self.track(seg, w, lid)
        txt = node.find('gr_text')
        if txt is not None:
            self.text(txt, IDENTITY, 'L')

    # ---------------------------------------------------------------- copper
    def tracks(self):
        for seg in self.b.findall('segment'):
            lid = layer_id(seg.value('layer'))
            if lid is None:
                continue
            self.track([_xy(seg.find('start')), _xy(seg.find('end'))], seg.num('width'), lid,
                       self.net(seg))
        for a in self.b.findall('arc'):
            lid = layer_id(a.value('layer'))
            if lid is None:
                continue
            self.arc(_xy(a.find('start')), _xy(a.find('mid')), _xy(a.find('end')),
                     a.num('width'), lid, self.net(a))
        for v in self.b.findall('via'):
            layers = v.find('layers').atoms() if v.find('layers') is not None else []
            if set(layers) != {'F.Cu', 'B.Cu'} or (len(v) > 1 and v[1] in ('blind', 'micro',
                                                                          'buried')):
                self.warn.add('Blind/buried/micro vias exported as through vias')
            x, y = self.E(*_xy(v.find('at')))
            self.shapes.append('VIA~%s~%s~%s~%s~%s~%s~0' % (
                num(x), num(y), num(v.num('size') * MM), self.net(v),
                num(v.num('drill') * MM / 2), self.gid()))

    def zones(self):
        zones = self.b.findall('zone')
        prios = sorted({int(z.num('priority', 0)) for z in zones})
        order = {p: len(prios) - i for i, p in enumerate(prios)}
        for z in zones:
            if z.find('layers') is not None:
                layers = z.find('layers').atoms()
            else:
                layers = [z.value('layer')]
            layers = [ly for name in layers
                      for ly in (self._expand_layers(name))]
            # KiCad: the first (polygon) is the outline, any further ones are its holes.
            # EasyEDA areas hold a single contour, so the holes are bridged in.
            polys = [pts_of(p.find('pts')) for p in z.findall('polygon')]
            outlines = [fracture(polys[0], polys[1:]) if len(polys) > 1 else polys[0]] \
                if polys else []
            if z.find('keepout') is not None:
                ko = z.find('keepout')
                if ko.value('copperpour') == 'not_allowed':
                    for lname in layers:
                        lid = layer_id(lname)
                        if lid is not None and is_copper(lid):
                            for outline in outlines:
                                self.region(outline, lid, '', 'cutout')
                if any(ko.value(k) == 'not_allowed' for k in ('tracks', 'vias', 'pads',
                                                               'footprints')):
                    self.warn.add('Rule-area track/via/pad restrictions are not supported '
                                  '(only no-copper-pour is kept)')
                continue
            net = self.net(z)
            cp = z.find('connect_pads') or Node(['connect_pads'])
            clearance = cp.num('clearance', 0.2)
            thermal = 'direct' if 'yes' in cp.atoms() else 'spoke'
            if 'thru_hole_only' in cp.atoms():
                self.warn.add('Zone "thermal reliefs for PTH only" mapped to spoke')
            if 'no' in cp.atoms():
                self.warn.add('Zone "no pad connection" mapped to spoke')
            fill = z.find('fill') or Node(['fill'])
            if fill.value('mode') == 'hatch':
                self.warn.add('Hatched zones exported as solid')
            island = fill.num('island_removal_mode', 0)
            keep_island = 'yes' if island == 1 else 'none'
            spoke = fill.num('thermal_bridge_width', 0.5)
            min_th = z.num('min_thickness', 0.25)
            fill_order = order.get(int(z.num('priority', 0)), 1)
            filled = {}
            for fp in z.findall('filled_polygon'):
                filled.setdefault(fp.value('layer'), []).append(pts_of(fp.find('pts')))
            for lname in layers:
                lid = layer_id(lname)
                if lid is None or not is_copper(lid):
                    continue
                fill_json = '[%s]' % ','.join('["%s"]' % self.path([c])
                                              for c in filled.get(lname, []))
                for outline in outlines:
                    gid = self.gid()
                    self.shapes.append(
                        'COPPERAREA~%s~%d~%s~%s~%s~solid~%s~%s~%s~%s~0~%s~%d~1~2~1~yes~%s' % (
                            num(min_th * MM), lid, net, self.path([outline]),
                            num(clearance * MM), gid, thermal, keep_island,
                            fill_json if fill_json != '[]' else '[[]]', gid, fill_order,
                            num(spoke * MM)))
                    fill_json = '[[]]'   # attach fill data to the first outline only

    def _expand_layers(self, name):
        if name in ('*.Cu', 'F&B.Cu'):
            return ['F.Cu', 'B.Cu'] + ['In%d.Cu' % i for i in self.inner_layers] \
                if name == '*.Cu' else ['F.Cu', 'B.Cu']
        return [name]

    # ---------------------------------------------------------------- footprints
    def footprints(self):
        for fp in self.b.findall('footprint'):
            self.footprint(fp)

    def footprint(self, fp):
        x, y = _xy(fp.find('at'))
        at = fp.find('at')
        angle = float(at[3]) if len(at) > 3 else 0.0
        xf = Xform(x, y, angle)
        bottom = fp.value('layer') == 'B.Cu'
        fields = {}
        for prop in fp.findall('property'):
            fields[str(prop[1]).upper() if prop[1] in ('Reference', 'Value') else prop[1]] = \
                str(prop[2])
        fpname = str(fp[1]) if len(fp) > 1 and not isinstance(fp[1], Node) else 'Unknown'
        ref = fields.get('REFERENCE', '')
        value = fields.get('VALUE', '')
        fields.setdefault('FOOTPRINT_NAME', fpname.split(':')[-1])
        fields.setdefault('FOOTPRINT_LIBRARY', fpname.split(':')[0] if ':' in fpname else '')

        saved = self.shapes
        self.shapes = []
        for item in fp.children():
            tag = item.tag
            if tag == 'property':
                name = item[1]
                kind = 'P' if name == 'Reference' else 'N' if name == 'Value' else None
                if kind is None:
                    if item.flag('hide') or (item.find('effects') is not None
                                             and item.find('effects').flag('hide')):
                        continue
                    kind = 'L'
                self.text(item, xf, kind, fields, in_footprint=True)
            elif tag == 'fp_text':
                self.text(item, xf, 'L', fields, in_footprint=True)
            elif tag == 'fp_text_box':
                self.text(item, xf, 'L', fields, in_footprint=True, box=True)
            elif tag in ('fp_line', 'fp_arc', 'fp_circle', 'fp_rect', 'fp_poly', 'fp_curve'):
                self.graphic(item, xf)
            elif tag == 'pad':
                self.pad(item, xf, fp)
            elif tag == 'zone':
                self.warn.add('Footprint zones are not exported')
        body = self.shapes
        self.shapes = saved

        attrs = [('package', fields['FOOTPRINT_NAME']), ('Contributor', 'kicad2easyeda')]
        bom = bom_fields(fields)
        for key in ('Supplier Part', 'Manufacturer Part', 'Manufacturer'):
            if key in bom:
                attrs.append(('BOM_' + key, bom[key]))
        if 'Supplier Part' in bom:
            attrs.append(('BOM_Supplier', 'LCSC'))
        attrs_str = ''.join('%s`%s`' % (clean_field(k), clean_field(v)) for k, v in attrs)
        rot = (angle + 180) % 360 if bottom else angle % 360
        ex, ey = self.E(x, y)
        head = 'LIB~%s~%s~%s~%s~~%s~%d~~~0~~yes~~' % (num(ex), num(ey), attrs_str, num(rot),
                                                       self.gid(), 2 if bottom else 1)
        self.shapes.append('#@$'.join([head] + body))
        self.placed.append((ref, value, fields['FOOTPRINT_NAME']))

    # ---------------------------------------------------------------- pads
    def pad(self, pad, xf, fp):
        number = str(pad[1])
        ptype = pad[2]
        shape = pad[3]
        at = pad.find('at')
        lx, ly = _xy(at)
        pangle = float(at[3]) if len(at) > 3 and re.fullmatch(r'-?[\d.]+', str(at[3])) else 0.0
        cx, cy = xf(lx, ly)
        size = pad.find('size')
        w, h = float(size[1]), float(size[2])
        layers = pad.find('layers').atoms() if pad.find('layers') is not None else []
        net = self.net(pad)

        drill = pad.find('drill')
        hole_d = hole_l = 0.0
        hole_off = (0.0, 0.0)
        if drill is not None:
            vals = [v for v in drill.atoms() if v != 'oval']
            if vals:
                hole_d = float(vals[0])
                hole_l = float(vals[1]) if len(vals) > 1 else 0.0
            off = drill.find('offset')
            if off is not None:
                hole_off = _xy(off)
        hcx, hcy = rotate(hole_off[0], hole_off[1], pangle)
        hcx, hcy = cx + hcx, cy + hcy

        copper = [ly for ly in layers if ly.endswith('.Cu')]
        if ptype in ('thru_hole', 'np_thru_hole'):
            elayer = 11
        elif 'F.Cu' in copper or '*.Cu' in copper:
            elayer = 1
        elif 'B.Cu' in copper:
            elayer = 2
        elif copper:
            elayer = layer_id(copper[0])
            self.warn.add('Inner-layer SMD pads exported on their inner layer')
        else:
            elayer = None

        outline = self.pad_outline(pad, w, h, shape)
        pts_abs = [(cx + rx, cy + ry) for rx, ry in
                   (rotate(px, py, pangle) for px, py in outline)]

        if elayer is None:
            # Paste / mask only aperture: emit as regions on those layers
            for ly in layers:
                lid = layer_id(ly)
                if lid in (5, 6, 7, 8):
                    self.region(pts_abs, lid)
            return

        if ptype == 'np_thru_hole' and (shape == 'circle' and w <= hole_d + 1e-6
                                        or not copper) and hole_l <= hole_d:
            hx, hy = self.E(hcx, hcy)
            self.shapes.append('HOLE~%s~%s~%s~%s~0' % (num(hx), num(hy), num(hole_d * MM / 2),
                                                       self.gid()))
            return

        no_paste = no_mask = False
        if elayer in (1, 2):
            # EasyEDA gives every outer pad paste and mask openings; a pad without them
            # in KiCad gets a negative expansion that shrinks the opening to nothing
            side = 'F' if elayer == 1 else 'B'
            no_paste = side + '.Paste' not in layers and not ptype.endswith('thru_hole')
            no_mask = side + '.Mask' not in layers

        epoints = ''
        if shape == 'circle' or (shape == 'oval' and abs(w - h) < 1e-6):
            etype, ew, eh = 'ELLIPSE', w, w
        elif shape == 'oval':
            etype, ew, eh = 'OVAL', w, h
            half = (max(w, h) - min(w, h)) / 2
            ends = [(-half, 0), (half, 0)] if w > h else [(0, -half), (0, half)]
            epoints = self.P([(cx + rx, cy + ry) for rx, ry in
                              (rotate(px, py, pangle) for px, py in ends)])
        elif shape == 'rect':
            etype, ew, eh = 'RECT', w, h
            epoints = self.P(pts_abs)
        else:
            etype = 'POLYGON'
            xs = [p[0] for p in outline]
            ys = [p[1] for p in outline]
            ew, eh = max(xs) - min(xs), max(ys) - min(ys)
            epoints = self.P(pts_abs)

        mask = pad.num('solder_mask_margin', fp.num('solder_mask_margin', self.mask_margin))
        paste = pad.num('solder_paste_margin', fp.num('solder_paste_margin', self.paste_margin))
        if pad.find('solder_paste_margin_ratio') is not None or \
                fp.find('solder_paste_margin_ratio') is not None:
            self.warn.add('Relative paste margins (ratio) are not exported')
        if no_paste:
            paste = -min(ew, eh) / 2
        if no_mask:
            mask = -min(ew, eh) / 2

        hole_r = hole_d / 2 * MM if hole_d else 0
        slot_len = slot_pts = ''
        if hole_l and abs(hole_l - hole_d) > 1e-6:
            dmin, dmax = min(hole_d, hole_l), max(hole_d, hole_l)
            hole_r = dmin / 2 * MM
            half = (dmax - dmin) / 2
            ends = [(-half, 0), (half, 0)] if hole_d > hole_l else [(0, -half), (0, half)]
            slot_len = num(dmax * MM)
            slot_pts = self.P([(hcx + rx, hcy + ry) for rx, ry in
                               (rotate(px, py, pangle) for px, py in ends)])
        hx, hy = self.E(hcx, hcy)
        ex, ey = self.E(cx, cy)
        self.shapes.append('PAD~%s~%s~%s~%s~%s~%d~%s~%s~%s~%s~%s~%s~%s~%s~%s~0~%s~%s~%s,%s' % (
            etype, num(ex), num(ey), num(ew * MM), num(eh * MM), elayer, net,
            clean_field(number), num(hole_r), epoints, num(pangle % 360), self.gid(),
            slot_len or '0', slot_pts, 'N' if ptype == 'np_thru_hole' else 'Y',
            num(paste * MM), num(mask * MM), num(hx), num(hy)))

        if shape == 'custom':
            self.custom_pad_primitives(pad, cx, cy, pangle, elayer, net)

    def pad_outline(self, pad, w, h, shape):
        """Pad outline in pad-local, unrotated coordinates."""
        if shape in ('circle',):
            return arc_points((0, 0), w / 2, 0, 360, MAX_ERR)[:-1]
        if shape == 'oval':
            r = min(w, h) / 2
            if w >= h:
                d = (w - h) / 2
                return (arc_points((d, 0), r, -90, 180, MAX_ERR)
                        + arc_points((-d, 0), r, 90, 180, MAX_ERR))
            d = (h - w) / 2
            return (arc_points((0, d), r, 0, 180, MAX_ERR)
                    + arc_points((0, -d), r, 180, 180, MAX_ERR))
        if shape == 'trapezoid':
            dx, dy = _xy(pad.find('rect_delta')) if pad.find('rect_delta') is not None else (0, 0)
            return [(-w / 2 - dy / 2, -h / 2 + dx / 2), (w / 2 + dy / 2, -h / 2 - dx / 2),
                    (w / 2 - dy / 2, h / 2 + dx / 2), (-w / 2 + dy / 2, h / 2 - dx / 2)]
        if shape in ('roundrect', 'chamfered_rect'):
            r = pad.num('roundrect_rratio', 0.0) * min(w, h) if shape == 'roundrect' or \
                pad.find('roundrect_rratio') is not None else 0.0
            chamfer = 0.0
            corners = set()
            if pad.find('chamfer') is not None:
                chamfer = pad.num('chamfer_ratio', 0.0) * min(w, h)
                corners = set(pad.find('chamfer').atoms())
            return _rect_outline(-w / 2, -h / 2, w / 2, h / 2, r, chamfer, corners)
        if shape == 'custom':
            anchor = pad.find('options').value('anchor', 'circle') \
                if pad.find('options') is not None else 'circle'
            if anchor == 'rect':
                return [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
            return arc_points((0, 0), w / 2, 0, 360, MAX_ERR)[:-1]
        return [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]

    def custom_pad_primitives(self, pad, cx, cy, angle, elayer, net):
        prims = pad.find('primitives')
        if prims is None:
            return
        lid = elayer if elayer in (1, 2) else 1
        if elayer == 11:
            self.warn.add('Custom THT pad primitives exported on top copper only')
        pxf = Xform(cx, cy, angle)
        side = 'F' if lid == 1 else 'B'
        pad_layers = pad.find('layers').atoms() if pad.find('layers') is not None else []
        # the primitives also need their paste / mask openings: EasyEDA only opens the
        # anchor pad. (Expansions are not applied to the primitives.)
        targets = [(side + '.Cu', net)] + [(side + x, '') for x in ('.Paste', '.Mask')
                                           if side + x in pad_layers or '*' + x in pad_layers]
        for p in prims.children():
            for lname, lnet in targets:
                q = Node(list(p))
                q.append(Node(['layer', lname]))
                if q.tag == 'gr_poly' and q.find('fill') is None:
                    q.append(Node(['fill', 'yes']))
                self.graphic(q, pxf, lnet)
        self.warn.add('Custom pad shapes exported as anchor pad + copper primitives')

    # ---------------------------------------------------------------- document
    def board_graphics(self):
        for item in self.b.children():
            if item.tag and item.tag.startswith('gr_') or item.tag in ('dimension', 'barcode'):
                self.graphic(item)

    def export(self):
        self.placed = []
        self.board_graphics()
        self.footprints()
        self.tracks()
        self.zones()
        layers = []
        for lid, name, color in LAYER_DEFS:
            active = 'true' if lid == 1 else 'false'
            vis = 'false' if lid in (9, 13, 14, 15, 19) else 'true'
            extra = '0.3' if lid in (7, 8) else ''
            layers.append('%d~%s~%s~%s~%s~true~%s' % (lid, name, color, vis, active, extra))
        for i in range(1, 33):
            on = i in self.inner_layers
            layers.append('%d~Inner%d~%s~%s~false~%s~~' % (20 + i, i, INNER_COLORS[i - 1],
                                                            'true' if on else 'false',
                                                            'true' if on else 'false'))
        layers += ['99~ComponentShapeLayer~#00CCCC~false~false~false~0.4',
                   '100~LeadShapeLayer~#CC9999~false~false~false~',
                   '101~ComponentMarkingLayer~#66FFCC~false~false~false~',
                   'Hole~Hole~#222222~~false~true~',
                   'DRCError~DRCError~#FAD609~~false~true~']
        rules = self.project.get('rules', {})
        bbox = self._bbox()
        canvas = 'CA~1000~1000~#000000~yes~#FFFFFF~10~1000~1000~line~0.5~mm~1~45~visible~0.5~%s~%s~0~yes' % (
            num(ORIGIN[0]), num(ORIGIN[1]))
        return {
            'head': {'docType': '3', 'editorVersion': EDITOR_VERSION, 'newgId': True,
                     'c_para': {}, 'x': num(ORIGIN[0]), 'y': num(ORIGIN[1]), 'hasIdFlag': True,
                     'importFlag': 0, 'transformList': ''},
            'canvas': canvas,
            'shape': self.shapes,
            'layers': layers,
            'objects': OBJECTS,
            'BBox': bbox,
            'preference': {'hideFootprints': '', 'hideNets': ''},
            'DRCRULE': {
                'Default': {
                    'trackWidth': round(rules.get('track_width', 0.25) * MM, 4),
                    'clearance': round(rules.get('clearance', 0.2) * MM, 4),
                    'viaHoleDiameter': round(rules.get('via_diameter', 0.6) * MM, 4),
                    'viaHoleD': round(rules.get('via_drill', 0.3) * MM, 4),
                },
                'isRealtime': False, 'isDrcOnRoutingOrPlaceVia': False,
                'checkObjectToCopperarea': True, 'showDRCRangeLine': True,
            },
            'netColors': [],
        }

    def _bbox(self):
        xs, ys = [], []
        for s in self.shapes:
            for m in re.finditer(r'(?<![\w.])(\d{3,5}(?:\.\d+)?) (\d{3,5}(?:\.\d+)?)', s[:4000]):
                xs.append(float(m.group(1)))
                ys.append(float(m.group(2)))
        if not xs:
            return {'x': ORIGIN[0], 'y': ORIGIN[1], 'width': 0, 'height': 0}
        return {'x': round(min(xs), 4), 'y': round(min(ys), 4),
                'width': round(max(xs) - min(xs), 4), 'height': round(max(ys) - min(ys), 4)}


def _rect_outline(x1, y1, x2, y2, radius=0.0, chamfer=0.0, chamfer_corners=()):
    x1, x2 = min(x1, x2), max(x1, x2)
    y1, y2 = min(y1, y2), max(y1, y2)
    w, h = x2 - x1, y2 - y1
    radius = max(0.0, min(radius, w / 2, h / 2))
    chamfer = max(0.0, min(chamfer, w / 2, h / 2))
    # Walk the corners clockwise on screen: (corner, name, rounding arc start angle,
    # whether the incoming edge is vertical)
    corners = [
        ((x1, y1), 'top_left', 180, True),
        ((x2, y1), 'top_right', 270, False),
        ((x2, y2), 'bottom_right', 0, True),
        ((x1, y2), 'bottom_left', 90, False),
    ]
    out = []
    for (cx, cy), name, a0, incoming_vertical in corners:
        sx = 1 if cx == x1 else -1
        sy = 1 if cy == y1 else -1
        if chamfer and name in chamfer_corners:
            on_vertical = (cx, cy + sy * chamfer)
            on_horizontal = (cx + sx * chamfer, cy)
            out.extend([on_vertical, on_horizontal] if incoming_vertical
                       else [on_horizontal, on_vertical])
        elif radius > 0:
            out.extend(arc_points((cx + sx * radius, cy + sy * radius), radius, a0, 90, MAX_ERR))
        else:
            out.append((cx, cy))
    return out


ARROW_ANGLE = 27.5


def _capsule_span(a, b, r, y):
    """x interval where the horizontal line at y crosses the capsule a-b of radius r."""
    lo, hi = None, None

    def take(u, v):
        nonlocal lo, hi
        lo = u if lo is None else min(lo, u)
        hi = v if hi is None else max(hi, v)

    for cx, cy in (a, b):
        dy = y - cy
        if abs(dy) < r:
            dx = math.sqrt(r * r - dy * dy)
            take(cx - dx, cx + dx)
    ux, uy = b[0] - a[0], b[1] - a[1]
    ln = math.hypot(ux, uy)
    if ln > 1e-12:
        nx, ny = -uy / ln * r, ux / ln * r
        quad = [(a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny),
                (b[0] - nx, b[1] - ny), (a[0] - nx, a[1] - ny)]
        xs = []
        for (px, py), (qx, qy) in zip(quad, quad[1:] + quad[:1]):
            if (py - y) * (qy - y) <= 0 and py != qy:
                xs.append(px + (y - py) * (qx - px) / (qy - py))
        if xs:
            take(min(xs), max(xs))
    return (lo, hi) if lo is not None else None


def _unit(dx, dy):
    ln = math.hypot(dx, dy)
    return (dx / ln, dy / ln) if ln else (0.0, 0.0)


def _dimension_segments(node, style):
    """Line segments of an aligned/orthogonal/leader/center dimension (port of
    PCB_DIM_*::updateGeometry, without text knock-out of the crossbar)."""
    dtype = node.value('type')
    pts = [_xy(p) for p in node.find('pts').findall('xy')]
    off = style.num('extension_offset', 0.5)
    ext_h = style.num('extension_height', 0.58642)
    arrow = style.num('arrow_length', 1.27)
    segs = []
    if dtype in ('aligned', 'orthogonal') and len(pts) == 2:
        (sx, sy), (ex, ey) = pts
        h = node.num('height', 0.0)
        horizontal = node.num('orientation', 0) == 0
        if dtype == 'aligned':
            dx, dy = ex - sx, ey - sy
            ux, uy = _unit(-dy, dx) if h > 0 else _unit(dy, -dx)
        else:
            ux, uy = (0.0, math.copysign(1, h)) if horizontal else (math.copysign(1, h), 0.0)
        length = abs(h) - off + ext_h
        p = (sx + ux * off, sy + uy * off)
        segs.append([p, (p[0] + ux * length, p[1] + uy * length)])
        cbs = (sx + ux * abs(h), sy + uy * abs(h))
        if dtype == 'aligned':
            p = (ex + ux * off, ey + uy * off)
            segs.append([p, (p[0] + ux * length, p[1] + uy * length)])
            cbe = (ex + ux * abs(h), ey + uy * abs(h))
        else:
            cbe = (ex, cbs[1]) if horizontal else (cbs[0], ey)
            vx, vy = (0.0, ey - cbe[1]) if horizontal else (ex - cbe[0], 0.0)
            ln2 = math.hypot(vx, vy)
            if ln2 > 0:
                vx, vy = vx / ln2, vy / ln2
                start = (cbe[0] - vx * ext_h, cbe[1] - vy * ext_h)
                l2 = ln2 - off + ext_h
                segs.append([start, (start[0] + vx * l2, start[1] + vy * l2)])
        segs.append([cbs, cbe])
        dx, dy = _unit(cbe[0] - cbs[0], cbe[1] - cbs[1])
        for tip, sgn in ((cbs, 1), (cbe, -1)):
            for da in (ARROW_ANGLE, -ARROW_ANGLE):
                r = math.radians(da)
                ax = sgn * (dx * math.cos(r) - dy * math.sin(r))
                ay = sgn * (dx * math.sin(r) + dy * math.cos(r))
                segs.append([tip, (tip[0] + ax * arrow, tip[1] + ay * arrow)])
    elif len(pts) >= 2:
        for i in range(len(pts) - 1):
            segs.append([pts[i], pts[i + 1]])
    return segs


def _bezier(ctrl, n=24):
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = ctrl
    out = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        out.append((u ** 3 * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t ** 3 * x3,
                    u ** 3 * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t ** 3 * y3))
    return out

