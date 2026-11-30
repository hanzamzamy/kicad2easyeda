"""KiCad .kicad_sch hierarchy -> EasyEDA Standard schematic (docType 5, one sheet
per KiCad sheet instance).

EasyEDA Std has no hierarchy: every net label / net flag / net port with the
same name is connected across all sheets. Labels are therefore renamed to the
full KiCad net name (taken from the PCB pads when a PCB is available) so the
connectivity and the net names match the exported PCB.
"""

import collections
import math
import os
import re
import uuid

from . import sexpr
from .common import (EDITOR_VERSION, bom_fields, IdGen, arc_center, arc_sweep, clean_field, num,
                     plain_text)
from .sexpr import Node

MM = 1 / 0.254
PIN_TYPES = {'input': '1', 'output': '2', 'bidirectional': '3', 'passive': '4'}
GROUND_WORDS = ('GND', 'VSS', 'EARTH', 'GROUND', 'CHASSIS')
STROKE_STYLE = {'dash': '1', 'dot': '2', 'dash_dot': '1', 'dash_dot_dot': '1'}
BODY_COLOR, PIN_COLOR, TEXT_COLOR, WIRE_COLOR = '#880000', '#880000', '#000080', '#008800'
LABEL_COLOR, JUNCTION_COLOR = '#000080', '#CC0000'

# rotation matrices (a, b, c, d): x' = a*x + b*y, y' = c*x + d*y; CCW on screen (Y down)
ROT = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}
MIRROR = {None: (1, 0, 0, 1), 'x': (1, 0, 0, -1), 'y': (-1, 0, 0, 1)}


def _mul(m, n):
    a, b, c, d = m
    e, f, g, h = n
    return (a * e + b * g, a * f + b * h, c * e + d * g, c * f + d * h)


def _xy(node, i=1):
    return float(node[i]), float(node[i + 1])


def _angle(node):
    return float(node[3]) if node is not None and len(node) > 3 else 0.0


def _key(p):
    return (round(p[0], 3), round(p[1], 3))


class UnionFind:
    def __init__(self):
        self.parent = {}

    def find(self, a):
        self.parent.setdefault(a, a)
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


class SheetInstance:
    def __init__(self, node, path, name, human, number, filename):
        self.node = node          # parsed .kicad_sch root
        self.path = path          # KiCad instance path "/<root uuid>/<sheet uuid>"
        self.name = name          # sheet name ("Control")
        self.human = human        # "/Control/"
        self.number = number
        self.filename = filename
        self.children = []        # (sheet node in this file, SheetInstance)


def load_hierarchy(root_file, warn):
    directory = os.path.dirname(root_file)
    cache = {}

    def load(fname):
        if fname not in cache:
            cache[fname] = sexpr.load(os.path.join(directory, fname))
        return cache[fname]

    root = load(os.path.basename(root_file))
    root_uuid = root.value('uuid')
    pages = {}
    for p in (root.find('sheet_instances') or Node(['x'])).findall('path'):
        pages[p[1]] = p.value('page', '')
    sheets = []

    def walk(node, path, human, name, fname, depth):
        inst = SheetInstance(node, path, name, human, pages.get(path, ''), fname)
        sheets.append(inst)
        if depth > 32:
            return inst
        for sh in node.findall('sheet'):
            props = {p[1]: p[2] for p in sh.findall('property')}
            sname = props.get('Sheetname', props.get('Sheet name', 'Sheet'))
            sfile = props.get('Sheetfile', props.get('Sheet file', ''))
            child_path = path.rstrip('/') + '/' + sh.value('uuid')
            for inst_node in sh.find('instances').findall('project') \
                    if sh.find('instances') is not None else []:
                for p in inst_node.findall('path'):
                    pages.setdefault(child_path, p.value('page', ''))
            try:
                child_node = load(sfile)
            except OSError:
                warn.add('Sheet file %s not found' % sfile)
                continue
            child = walk(child_node, child_path, human + sname + '/', sname, sfile, depth + 1)
            inst.children.append((sh, child))
        return inst

    walk(root, '/' + root_uuid, '/', 'Root', os.path.basename(root_file), 0)
    return sheets


class SchematicExporter:
    def __init__(self, sheets, nets, warn, pad_nets=None, project=None):
        self.sheets = sheets
        self.nets = nets
        self.warn = warn
        self.pad_nets = pad_nets or {}
        self.project = project or {}
        self.gid = IdGen(10000)
        self.uf = UnionFind()
        self.libs = {}
        self.items = {}       # sheet path -> collected electrical items
        self.net_of = {}      # union-find root -> KiCad net name

    # ------------------------------------------------------------ symbols
    def lib(self, inst, lib_id):
        key = (inst.filename, lib_id)
        if key not in self.libs:
            libs = inst.node.find('lib_symbols')
            found = None
            for s in (libs.findall('symbol') if libs is not None else []):
                if s[1] == lib_id:
                    found = s
            self.libs[key] = found
        return self.libs[key]

    @staticmethod
    def sym_transform(sym):
        at = sym.find('at')
        rot = int(round(_angle(at))) % 360
        return _mul(MIRROR.get(sym.value('mirror')), ROT.get(rot, ROT[0]))

    @staticmethod
    def apply(sym_pos, t, lx, ly):
        """Library point (Y up) -> sheet point (mm, Y down)."""
        ly = -ly
        return (sym_pos[0] + t[0] * lx + t[1] * ly, sym_pos[1] + t[2] * lx + t[3] * ly)

    def unit_items(self, lib, unit, body):
        """Drawable children for the symbol unit / body style (incl. inherited)."""
        out = []
        if lib is None:
            return out
        for sub in lib.findall('symbol'):
            m = re.match(r'.*_(\d+)_(\d+)$', sub[1])
            if not m:
                continue
            u, b = int(m.group(1)), int(m.group(2))
            if u in (0, unit) and b in (0, body):
                out.extend(sub.children())
        return out

    def instance_ref(self, sym, inst):
        ref, unit = None, None
        insts = sym.find('instances')
        if insts is not None:
            for proj in insts.findall('project'):
                for p in proj.findall('path'):
                    if p[1] == inst.path:
                        ref = p.value('reference')
                        unit = p.value('unit')
        props = {p[1]: p[2] for p in sym.findall('property')}
        if ref is None:
            ref = props.get('Reference', '?')
        unit = int(unit or sym.value('unit', '1'))
        return ref, unit, props

    def is_power(self, lib):
        if lib is None:
            return None
        p = lib.find('power')
        if p is None:
            return None
        return 'local' if 'local' in p.atoms() else 'global'

    # ------------------------------------------------------------ pass 1: connectivity
    def collect(self):
        for inst in self.sheets:
            self.collect_sheet(inst)
        # name every connected group
        votes = {}
        names = {}
        for inst in self.sheets:
            data = self.items[inst.path]
            for pin in data['pins']:
                root = self.uf.find(pin['node'])
                net = self.pad_nets.get((pin['ref'], pin['number']))
                if net:
                    votes.setdefault(root, {}).setdefault(net, 0)
                    votes[root][net] += 1
            for lbl in data['labels']:
                root = self.uf.find(lbl['node'])
                prio = {'global': 3, 'power_global': 4, 'hier': 1, 'local': 2,
                        'power_local': 2, 'sheetpin': 0}[lbl['kind']]
                name = lbl['text'] if lbl['kind'] in ('global', 'power_global') \
                    else inst.human + lbl['text']
                if root not in names or names[root][0] < prio:
                    names[root] = (prio, name)
        for root, v in votes.items():
            self.net_of[root] = max(v.items(), key=lambda kv: kv[1])[0]
        for root, (_, name) in names.items():
            self.net_of.setdefault(root, name)

    def collect_sheet(self, inst):
        s = inst.node
        P = inst.path
        data = {'pins': [], 'labels': [], 'wires': [], 'points': []}
        self.items[P] = data

        def node_at(p):
            return (P, 'pt') + _key(p)

        for w in s.findall('wire'):
            pts = [_xy(p) for p in w.find('pts').findall('xy')]
            for a, b in zip(pts, pts[1:]):
                data['wires'].append((a, b))
                self.uf.union(node_at(a), node_at(b))
        for j in s.findall('junction'):
            data['points'].append(_xy(j.find('at')))

        for sym in s.findall('symbol'):
            lib = self.lib(inst, sym.value('lib_name') or sym.value('lib_id'))
            ref, unit, props = self.instance_ref(sym, inst)
            pos = _xy(sym.find('at'))
            t = self.sym_transform(sym)
            body = int(sym.value('body_style', sym.value('convert', '1')) or 1)
            power = self.is_power(lib)
            for item in self.unit_items(lib, unit, body):
                if item.tag != 'pin':
                    continue
                lx, ly = _xy(item.find('at'))
                p = self.apply(pos, t, lx, ly)
                n = node_at(p)
                data['points'].append(p)
                number = str(item.value('number', ''))
                pin = {'ref': ref, 'number': number, 'pos': p, 'node': n,
                       'type': item[1], 'hidden': item.flag('hide')}
                data['pins'].append(pin)
                if power:
                    value = props.get('Value', '')
                    gkey = ('power', value) if power == 'global' else ('power', P, value)
                    self.uf.union(n, gkey)
                    data['labels'].append({'kind': 'power_' + power, 'text': value, 'node': n,
                                           'pos': p, 'sym': sym})
                elif item[1] == 'power_in' and item.flag('hide'):
                    self.uf.union(n, ('power', item.value('name', '')))
                    pin['implicit'] = True
            if sym.value('on_board') == 'no' and not power and sym.value('in_bom') != 'no':
                self.warn.add('Symbol %s is excluded from the board: exported without a '
                              'package, which also leaves it out of the EasyEDA BOM' % ref)

        for kind, tag in (('local', 'label'), ('global', 'global_label'),
                          ('hier', 'hierarchical_label')):
            for lbl in s.findall(tag):
                p = _xy(lbl.find('at'))
                n = node_at(p)
                text = str(lbl[1])
                data['points'].append(p)
                if kind == 'local':
                    self.uf.union(n, ('label', P, text))
                elif kind == 'global':
                    self.uf.union(n, ('global', text))
                else:
                    self.uf.union(n, ('hier', P, text))
                data['labels'].append({'kind': kind, 'text': text, 'node': n, 'pos': p,
                                       'item': lbl})

        for sh, child in inst.children:
            for pin in sh.findall('pin'):
                p = _xy(pin.find('at'))
                n = node_at(p)
                data['points'].append(p)
                self.uf.union(n, ('hier', child.path, str(pin[1])))
                data['labels'].append({'kind': 'sheetpin', 'text': str(pin[1]), 'node': n,
                                       'pos': p, 'item': pin})

        if s.findall('bus') or s.findall('bus_entry'):
            self.warn.add('Buses are not exported (only wires and labels)')

        # items touching a wire's interior are connected to it
        for a, b in data['wires']:
            for p in data['points'] + [q for w in data['wires'] for q in w]:
                if _on_segment(p, a, b):
                    self.uf.union(node_at(p), node_at(a))

        # hidden power-input pins join a global net by name in KiCad; EasyEDA only
        # sees them if they are also wired
        for pin in data['pins']:
            if pin.get('implicit'):
                touching = sum(1 for p in data['points'] if _key(p) == _key(pin['pos']))
                if touching <= 1 and not any(_on_segment(pin['pos'], a, b)
                                             for a, b in data['wires']):
                    self.warn.add('Hidden power pin %s.%s connects only implicitly in KiCad; '
                                  'it is unconnected in EasyEDA' % (pin['ref'], pin['number']))

    def net_name(self, node):
        name = self.net_of.get(self.uf.find(node))
        return self.nets(name) if name else ''

    # ------------------------------------------------------------ pass 2: shapes
    def export(self, title):
        self.collect()
        docs = []
        for inst in self.sheets:
            shapes = self.sheet_shapes(inst)
            if inst.path.count('/') == 1 and not shapes:
                continue
            docs.append({
                'docType': 1,
                'title': inst.name if inst.path.count('/') > 1 else title,
                'dataStr': {
                    'head': {'docType': '1', 'editorVersion': EDITOR_VERSION, 'newgId': True,
                             'c_para': {'Prefix Start': '1'}, 'c_spiceCmd': None,
                             'hasIdFlag': True},
                    'canvas': 'CA~1000~1000~#FFFFFF~yes~#CCCCCC~5~1000~1000~line~5~pixel~5~0~0',
                    'shape': shapes,
                    'BBox': _bbox(shapes),
                    'colors': [],
                },
            })
        return {'schematics': docs, 'docType': 5, 'title': title, 'name': title}

    def E(self, p):
        return p[0] * MM, p[1] * MM

    def P(self, pts):
        return ' '.join('%s %s' % (num(x * MM), num(y * MM)) for x, y in pts)

    def sheet_shapes(self, inst):
        s = inst.node
        data = self.items[inst.path]
        out = []
        cut_points = {_key(p) for p in data['points']}
        cut_points |= {_key(q) for w in data['wires'] for q in w}

        # wires, split at every connection point so EasyEDA connects at end points
        for a, b in data['wires']:
            pts = [a, b] + [p for p in map(lambda k: (k[0], k[1]), cut_points)
                            if _on_segment(p, a, b)]
            pts.sort(key=lambda p: (p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2)
            for p, q in zip(pts, pts[1:]):
                if _key(p) != _key(q):
                    out.append('W~%s~%s~1~0~none~%s~0' % (self.P([p, q]), WIRE_COLOR, self.gid()))
        for j in s.findall('junction'):
            x, y = self.E(_xy(j.find('at')))
            out.append('J~%s~%s~2.5~%s~%s~0' % (num(x), num(y), JUNCTION_COLOR, self.gid()))
        for nc in s.findall('no_connect'):
            x, y = self.E(_xy(nc.find('at')))
            d = 'M %s %s L %s %s M %s %s L %s %s' % (num(x - 4), num(y - 4), num(x + 4), num(y + 4),
                                                     num(x + 4), num(y - 4), num(x - 4), num(y + 4))
            out.append('O~%s~%s~%s~%s~#FF0000~0' % (num(x), num(y), self.gid(), d))

        for lbl in data['labels']:
            name = self.net_name(lbl['node'])
            if not name:
                name = clean_field(lbl['text'])
                self.warn.add('Label without resolvable net kept its own text')
            if lbl['kind'].startswith('power'):
                out.append(self.netflag(lbl, name, inst))
            elif lbl['kind'] == 'global':
                out.append(self.netport(lbl, name))
            else:
                out.append(self.netlabel(lbl, name))

        for sym in s.findall('symbol'):
            lib = self.lib(inst, sym.value('lib_name') or sym.value('lib_id'))
            if self.is_power(lib):
                continue
            shape = self.symbol(sym, lib, inst)
            if shape:
                out.append(shape)

        for sh, child in inst.children:
            out.extend(self.sheet_box(sh, child))

        for item in s.children():
            tag = item.tag
            if tag in ('text', 'rectangle', 'polyline', 'circle', 'arc', 'bezier', 'text_box'):
                out.extend(self.graphic(item, None, None))
            elif tag in ('image', 'table'):
                self.warn.add('Schematic %ss are not exported' % tag)
        return out

    # ------------------------------------------------------------ net items
    def text_pt(self, effects):
        size = 1.27
        if effects is not None and effects.find('font') is not None:
            sz = effects.find('font').find('size')
            if sz is not None:
                size = float(sz[1])
        return '%spt' % num(size / 0.254 * 10 / 9.5, 1)

    def netlabel(self, lbl, name):
        item = lbl['item']
        x, y = self.E(lbl['pos'])
        angle = int(round(_angle(item.find('at')))) % 360
        if lbl['kind'] == 'sheetpin':
            side = item.find('at')
            angle = (int(round(_angle(side))) + 180) % 360
        rot = 0 if angle in (0, 180) else 90
        anchor = 'start' if angle in (0, 90) else 'end'
        tx, ty = (x + (2 if angle == 0 else -2), y - 2) if rot == 0 else \
            (x - 2, y - (2 if angle == 90 else -2))
        return 'N~%s~%s~%d~%s~%s~%s~%s~%s~%s~Times New Roman~%s~0' % (
            num(x), num(y), rot, LABEL_COLOR, name, self.gid(), anchor, num(tx), num(ty),
            self.text_pt(item.find('effects')))

    def netport(self, lbl, name):
        item = lbl['item']
        x, y = self.E(lbl['pos'])
        angle = int(round(_angle(item.find('at')))) % 360
        # arrow body drawn away from the connection point
        d = {0: (1, 0), 90: (0, -1), 180: (-1, 0), 270: (0, 1)}[angle]
        n = (-d[1], d[0])
        length = 6 + 4.2 * len(name)
        pts = [(0, 0), (4, 4), (length, 4), (length, -4), (4, -4), (0, 0)]
        poly = ' '.join('%s %s' % (num(x + d[0] * a + n[0] * b), num(y + d[1] * a + n[1] * b))
                        for a, b in pts)
        tx, ty = x + d[0] * 7, y + d[1] * 7 + 3
        anchor = 'end' if angle == 180 else 'start'
        rot = {0: 0, 180: 0, 90: 270, 270: 90}[angle]
        gid = self.gid()
        return '^^'.join([
            'F~part_netLabel_netPort~%s~%s~%d~%s~~0' % (num(x), num(y), rot, gid),
            '%s~%s' % (num(x), num(y)),
            '%s~#000000~%s~%s~0~%s~1~Times New Roman~%s~%s' % (
                name, num(tx), num(ty), anchor, self.text_pt(item.find('effects')), self.gid()),
            'PL~%s~#000000~1~0~transparent~%s~0' % (poly, self.gid()),
        ])

    def netflag(self, lbl, name, inst):
        sym = lbl['sym']
        lib = self.lib(inst, sym.value('lib_name') or sym.value('lib_id'))
        value = lbl['text'].upper()
        ground = any(w in value for w in GROUND_WORDS) or \
            any(w in str(sym.value('lib_id')).upper() for w in GROUND_WORDS)
        # direction from pin to body, from the library graphics
        t = self.sym_transform(sym)
        pos = _xy(sym.find('at'))
        cx, cy, n = 0.0, 0.0, 0
        for item in self.unit_items(lib, 1, 1):
            for p in _item_points(item):
                q = self.apply(pos, t, *p)
                cx, cy, n = cx + q[0] - lbl['pos'][0], cy + q[1] - lbl['pos'][1], n + 1
        if n == 0 or (abs(cx) < 1e-6 and abs(cy) < 1e-6):
            cx, cy = (0, 1) if ground else (0, -1)
        if abs(cx) > abs(cy):
            d = (1 if cx > 0 else -1, 0)
        else:
            d = (0, 1 if cy > 0 else -1)
        x, y = self.E(lbl['pos'])
        nrm = (-d[1], d[0])

        def pt(a, b):
            return '%s %s' % (num(x + d[0] * a + nrm[0] * b), num(y + d[1] * a + nrm[1] * b))

        lines = [[pt(0, 0), pt(10, 0)]]
        if ground:
            ftype = 'part_netLabel_gnD'
            for i, half in enumerate((9, 6, 3, 1)):
                lines.append([pt(10 + 2 * i, -half), pt(10 + 2 * i, half)])
            rot = {(0, 1): 0, (1, 0): 90, (0, -1): 180, (-1, 0): 270}[d]
            tdist = 22
        else:
            ftype = 'part_netLabel_VCC'
            lines.append([pt(10, -5), pt(10, 5)])
            rot = {(0, -1): 0, (-1, 0): 90, (0, 1): 180, (1, 0): 270}[d]
            tdist = 13
        effects, value_angle = None, 0
        for p in sym.findall('property'):
            if p[1] == 'Value':
                effects = p.find('effects')
                value_angle = int(round(_angle(p.find('at')))) % 360
        # KiCad shows the value vertically when the field angle and the symbol rotation
        # make it so; follow that, otherwise adjacent vertical flags overlap
        text_vertical = (value_angle in (90, 270)) != (t[1] != 0)
        tx, ty = x + d[0] * tdist, y + d[1] * tdist
        trot = 0
        if d[1] == 0:
            anchor = 'start' if d[0] > 0 else 'end'
            ty += 3
        elif text_vertical:
            trot = 270
            anchor = 'start' if d[1] < 0 else 'end'
            tx += 3
        else:
            anchor = 'middle'
            ty += 7 if d[1] > 0 else 0
        gid = self.gid()
        parts = ['F~%s~%s~%s~%d~%s~~0' % (ftype, num(x), num(y), rot, gid),
                 '%s~%s' % (num(x), num(y)),
                 '%s~#000000~%s~%s~%d~%s~1~Times New Roman~%s~%s' % (
                     name, num(tx), num(ty), trot, anchor, self.text_pt(effects), self.gid())]
        for ln in lines:
            parts.append('PL~%s~#000000~1~0~transparent~%s~0' % (' '.join(ln), self.gid()))
        return '^^'.join(parts)

    def sheet_box(self, sh, child):
        out = []
        x, y = _xy(sh.find('at'))
        w, h = _xy(sh.find('size'))
        ex, ey = self.E((x, y))
        out.append('R~%s~%s~~~%s~%s~%s~1~0~#FFFFC2~%s~0~' % (
            num(ex), num(ey), num(w * MM), num(h * MM), BODY_COLOR, self.gid()))
        out.append('T~L~%s~%s~0~#000000~~%s~~~~comment~%s~1~start~%s~0~' % (
            num(ex), num(ey - 2), '8pt', clean_field('Sheet: %s (%s)' % (child.name,
                                                                        child.filename)),
            self.gid()))
        self.warn.add('Hierarchical sheet symbols exported as drawn boxes (EasyEDA Std has '
                      'no hierarchy; nets connect by label name)')
        return out

    # ------------------------------------------------------------ symbols
    def symbol(self, sym, lib, inst):
        ref, unit, props = self.instance_ref(sym, inst)
        if lib is None:
            self.warn.add('Symbol library entry missing for %s' % sym.value('lib_id'))
            return None
        pos = _xy(sym.find('at'))
        t = self.sym_transform(sym)
        body = int(sym.value('body_style', sym.value('convert', '1')) or 1)
        parts = []
        pin_names_node = lib.find('pin_names')
        name_offset = pin_names_node.num('offset', 0.508) if pin_names_node is not None else 0.508
        names_hidden = pin_names_node is not None and pin_names_node.flag('hide')
        numbers_hidden = lib.find('pin_numbers') is not None and lib.find('pin_numbers').flag('hide')

        items = list(self.unit_items(lib, unit, body))
        # a hidden NC pin repeating the number of a real pin (e.g. "NC 7" next to "B 7")
        # adds nothing in KiCad, but in EasyEDA it could take over the pad's net mapping
        real = {str(i.value('number', '')) for i in items
                if i.tag == 'pin' and i[1] != 'no_connect'}
        items = [i for i in items if not (i.tag == 'pin' and i[1] == 'no_connect' and i.flag('hide')
                                          and str(i.value('number', '')) in real)]
        # KiCad never connects no_connect pins, even when stacked on one point (common
        # for hidden NC pins). EasyEDA joins every pin end point it finds, so stacked
        # hidden NC pins get their (invisible) end pulled into the body, one step each.
        ends = collections.Counter(_xy(i.find('at')) for i in items if i.tag == 'pin')
        live = {_xy(i.find('at')) for i in items if i.tag == 'pin' and i[1] != 'no_connect'}
        seen = collections.Counter()
        renumber = self.duplicate_pin_numbers([i for i in items if i.tag == 'pin'])
        for item in items:
            if item.tag == 'pin':
                if id(item) in renumber:
                    new_number = renumber[id(item)]
                    item = Node(list(item))
                    i = item.index(item.find('number'))
                    item[i] = Node(list(item[i]))
                    item[i][1] = new_number
                inset = 0.0
                end = _xy(item.find('at'))
                if item[1] == 'no_connect' and item.flag('hide') and ends[end] > 1 \
                        and end not in live:
                    seen[end] += 1
                    inset = min(0.254, 0.9 * item.num('length', 2.54) / ends[end]) * seen[end]
                parts.append(self.pin(item, pos, t, name_offset, names_hidden, numbers_hidden,
                                      inset))
            elif item.tag == 'text' and item.flag('hide'):
                continue
            else:
                parts.extend(self.graphic(item, pos, t))

        # fields; multi-unit parts use EasyEDA's "U1.1" sub-part designators
        n_units = max([int(m.group(1)) for s in lib.findall('symbol')
                       for m in [re.match(r'.*_(\d+)_\d+$', s[1])] if m] or [1])
        for prop in sym.findall('property'):
            pname = prop[1]
            effects = prop.find('effects')
            hidden = prop.flag('hide') or (effects is not None and effects.flag('hide'))
            if pname == 'Reference':
                kind, text = 'P', ref if n_units <= 1 else '%s.%d' % (ref, unit)
            elif pname == 'Value':
                kind, text = 'N', plain_text(str(prop[2]))
            else:
                if hidden or not str(prop[2]).strip():
                    continue
                kind, text = 'L', plain_text(str(prop[2]))
            parts.append(self.field_text(prop, kind, text, hidden, t))

        footprint = props.get('Footprint', '')
        package = footprint.split(':')[-1] if footprint else ''
        if sym.value('on_board') == 'no':
            package = 'NONE'    # EasyEDA does not convert parts without a package to the PCB
        attrs = [('package', package),
                 ('nameAlias', 'Value'),
                 ('Contributor', 'kicad2easyeda'),
                 ('spicePre', re.sub(r'[\d?]+$', '', ref) or 'U'),
                 ('spiceSymbolName', str(sym.value('lib_id')).split(':')[-1])]
        bom = bom_fields(props)
        for key in ('Supplier Part', 'Manufacturer Part', 'Manufacturer'):
            if key in bom:
                attrs.append((key, bom[key]))
        if 'Supplier Part' in bom:
            attrs.append(('Supplier', 'LCSC'))
        if props.get('Datasheet') and props['Datasheet'] != '~':
            attrs.append(('link', props['Datasheet']))
        attr_str = ''.join('%s`%s`' % (clean_field(k), clean_field(v)) for k, v in attrs)
        x, y = self.E(pos)
        rot = int(round(_angle(sym.find('at')))) % 360
        head = 'LIB~%s~%s~%s~%d~0~%s~%s~%s~0~~yes~yes~~~' % (
            num(x), num(y), attr_str, rot, self.gid(), uuid.uuid4().hex, uuid.uuid4().hex)
        if sym.flag('dnp'):
            self.warn.add('DNP markings are not shown in EasyEDA')
        return '#@$'.join([head] + [p for p in parts if p])

    @staticmethod
    def duplicate_pin_numbers(pins):
        """Some symbols reuse a pin number at two places, e.g. visible G/S/D pins 1-3
        stacked on hidden pad pins 1-5. KiCad's PCB then takes the hidden pins; EasyEDA
        would map the number to either. A visible duplicate stacked on a pin with another
        number gets that number (same node, so connectivity is unchanged)."""
        locs = collections.defaultdict(set)
        for p in pins:
            locs[str(p.value('number', ''))].add(_xy(p.find('at')))
        out = {}
        for p in pins:
            n = str(p.value('number', ''))
            if len(locs[n]) < 2 or p.flag('hide'):
                continue
            at = _xy(p.find('at'))
            others = sorted(str(q.value('number', '')) for q in pins
                            if _xy(q.find('at')) == at and str(q.value('number', '')) != n
                            and len(locs[str(q.value('number', ''))]) == 1)
            if others:
                out[id(p)] = others[0]
        return out

    def pin(self, item, pos, t, name_offset, names_hidden, numbers_hidden, inset=0.0):
        etype = PIN_TYPES.get(item[1], '0')
        at = item.find('at')
        lx, ly = _xy(at)
        ang = int(round(_angle(at))) % 360
        length = item.num('length', 2.54)
        dl = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[ang]   # lib, Y up
        if inset:
            lx, ly, length = lx + dl[0] * inset, ly + dl[1] * inset, length - inset
        end = self.apply(pos, t, lx, ly)
        body = self.apply(pos, t, lx + dl[0] * length, ly + dl[1] * length)
        ex, ey = self.E(end)
        bx, by = self.E(body)
        dx, dy = ex - bx, ey - by
        rot = 0 if dx > 0.01 else 180 if dx < -0.01 else 90 if dy < 0 else 270
        path = ('M %s %s h %s' % (num(bx), num(by), num(dx))) if rot in (0, 180) else \
            ('M %s %s v %s' % (num(bx), num(by), num(dy)))
        name = str(item.value('name', ''))
        if name == '~':
            name = ''
        name = plain_text(name)
        number = str(item.value('number', ''))
        hidden = item.flag('hide')
        # unit vector from end towards body (screen)
        ln = math.hypot(dx, dy) or 1
        ux, uy = -dx / ln, -dy / ln
        off = name_offset * MM
        if off > 0:
            nx, ny = bx + ux * (off + 1), by + uy * (off + 1)
            nanchor = 'start' if (ux > 0.5 or uy < -0.5) else 'end'
        else:
            nx, ny = (bx + ex) / 2 - abs(uy) * 3, (by + ey) / 2 - abs(ux) * 3
            nanchor = 'middle'
        mx, my = (bx + ex) / 2 - abs(uy) * 2, (by + ey) / 2 - abs(ux) * 2
        text_rot = 0 if rot in (0, 180) else 270
        name_vis = '0' if (names_hidden or hidden or not name) else '1'
        num_vis = '0' if (numbers_hidden or hidden) else '1'
        segs = [
            'P~show~%s~%s~%s~%s~%d~%s~0' % (etype, clean_field(number), num(ex), num(ey), rot,
                                           self.gid()),
            '%s~%s' % (num(ex), num(ey)),
            '%s~%s' % (path, PIN_COLOR),
            '%s~%s~%s~%d~%s~%s~~~%s' % (name_vis, num(nx), num(ny + (2 if text_rot == 0 else 0)),
                                        text_rot, clean_field(name), nanchor, '#000000'),
            '%s~%s~%s~%d~%s~middle~~~%s' % (num_vis, num(mx), num(my), text_rot,
                                            clean_field(number), '#000000'),
            '0~%s~%s' % (num(bx), num(by)),
            '0~M %s %s' % (num(bx), num(by)),
        ]
        shapes = ['^^'.join(segs)]
        style = item[2] if len(item) > 2 and not isinstance(item[2], Node) else 'line'
        if 'inverted' in style:
            r = 0.635 / 2 * MM
            shapes.append('E~%s~%s~%s~%s~%s~1~0~none~%s~0' % (
                num(bx - ux * r), num(by - uy * r), num(r), num(r), PIN_COLOR, self.gid()))
        if 'clock' in style:
            c = 0.635 * MM
            pts = [(bx + uy * c, by - ux * c), (bx + ux * c, by + uy * c), (bx - uy * c, by + ux * c)]
            shapes.append('PL~%s~%s~1~0~none~%s~0' % (
                ' '.join('%s %s' % (num(px), num(py)) for px, py in pts), PIN_COLOR, self.gid()))
        return '#@$'.join(shapes)

    def field_text(self, prop, kind, text, hidden, t):
        at = prop.find('at')
        x, y = self.E(_xy(at))
        effects = prop.find('effects')
        just = effects.find('justify') if effects is not None else None
        jflags = just.atoms() if just is not None else []
        ang = int(round(_angle(at))) % 360
        vertical = ang in (90, 270)
        if t[1] != 0:   # symbol rotated by 90/270: field orientation toggles
            vertical = not vertical
        anchor = 'start' if 'left' in jflags else 'end' if 'right' in jflags else 'middle'
        if t[0] < 0 or t[1] < 0:
            anchor = {'start': 'end', 'end': 'start'}.get(anchor, anchor)
        size = self.text_pt(effects)
        # EasyEDA places text on its baseline; KiCad fields are vertically centred
        h = float(size[:-2]) * 0.95 / 10 * 10 * 0.0254 * MM
        if vertical:
            x += h / 2
        else:
            y += h / 2
        return 'T~%s~%s~%s~%d~%s~~%s~~~~comment~%s~%d~%s~%s~0~' % (
            kind, num(x), num(y), 270 if vertical else 0, TEXT_COLOR, size, clean_field(text),
            0 if hidden else 1, anchor, self.gid())

    # ------------------------------------------------------------ graphics
    def graphic(self, item, pos, t):
        """Symbol body item (pos/t given) or sheet graphic (pos None)."""
        if pos is None:
            tf = lambda x, y: (x, y)  # noqa: E731
        else:
            tf = lambda x, y: self.apply(pos, t, x, y)  # noqa: E731
        stroke = item.find('stroke')
        width = 1
        style = '0'
        color = BODY_COLOR if pos is not None else '#000000'
        if stroke is not None:
            w = stroke.num('width', 0)
            width = max(1, round(w * MM, 2)) if w else 1
            style = STROKE_STYLE.get(stroke.value('type', 'solid'), '0')
        fill = item.find('fill')
        ftype = fill.value('type', 'none') if fill is not None else 'none'
        fcolor = {'none': 'none', 'outline': color, 'background': '#FFFFC2'}.get(ftype, 'none')
        tag = item.tag
        out = []
        if tag == 'rectangle':
            a = tf(*_xy(item.find('start')))
            b = tf(*_xy(item.find('end')))
            x1, y1 = self.E((min(a[0], b[0]), min(a[1], b[1])))
            x2, y2 = self.E((max(a[0], b[0]), max(a[1], b[1])))
            out.append('R~%s~%s~~~%s~%s~%s~%s~%s~%s~%s~0~' % (
                num(x1), num(y1), num(x2 - x1), num(y2 - y1), color, num(width), style, fcolor,
                self.gid()))
        elif tag == 'circle':
            c = tf(*_xy(item.find('center')))
            r = item.num('radius', 1.0) * MM
            cx, cy = self.E(c)
            out.append('E~%s~%s~%s~%s~%s~%s~%s~%s~%s~0' % (
                num(cx), num(cy), num(r), num(r), color, num(width), style, fcolor, self.gid()))
        elif tag == 'polyline':
            pts = [tf(*_xy(p)) for p in item.find('pts').findall('xy')]
            if len(pts) >= 2:
                closed = len(pts) > 2 and _key(pts[0]) == _key(pts[-1]) and fcolor != 'none'
                kind = 'PG' if closed else 'PL'
                if closed:
                    pts = pts[:-1]
                out.append('%s~%s~%s~%s~%s~%s~%s~0' % (kind, self.P(pts), color, num(width), style,
                                                     fcolor, self.gid()))
        elif tag == 'bezier':
            ctrl = [tf(*_xy(p)) for p in item.find('pts').findall('xy')]
            if len(ctrl) == 4:
                c = [self.E(p) for p in ctrl]
                d = 'M %s %s C %s %s %s %s %s %s' % tuple(num(v) for p in c for v in p)
                out.append('PT~%s~%s~%s~%s~%s~%s~0~' % (d, color, num(width), style, fcolor,
                                                        self.gid()))
        elif tag == 'arc':
            s, m, e = (tf(*_xy(item.find(k))) for k in ('start', 'mid', 'end'))
            c = arc_center(s, m, e)
            if c is None:
                out.append('PL~%s~%s~%s~%s~none~%s~0' % (self.P([s, e]), color, num(width), style,
                                                         self.gid()))
            else:
                sweep = arc_sweep(s, m, e, c)
                r = math.hypot(s[0] - c[0], s[1] - c[1]) * MM
                (sx, sy), (ex, ey) = self.E(s), self.E(e)
                d = 'M %s %s A %s %s 0 %d %d %s %s' % (num(sx), num(sy), num(r), num(r),
                                                       1 if abs(sweep) > 180 else 0,
                                                       1 if sweep > 0 else 0, num(ex), num(ey))
                out.append('A~%s~~%s~%s~%s~%s~%s~0' % (d, color, num(width), style, fcolor,
                                                      self.gid()))
        elif tag in ('text', 'text_box'):
            out.extend(self.text_item(item, tf, pos, t))
        return out

    def text_item(self, item, tf, pos, t):
        """Free text / text box. Each line becomes its own EasyEDA text placed where
        KiCad draws it, so multi-line and bottom/centre-justified text stay in place."""
        effects = item.find('effects') or Node(['effects'])
        font = effects.find('font') or Node(['font'])
        size = float(font.find('size')[1]) if font.find('size') is not None else 1.27
        just = effects.find('justify')
        jflags = just.atoms() if just is not None else []
        out = []
        if item.tag == 'text_box':
            if item.find('start') is not None:
                a = tf(*_xy(item.find('start')))
                b = tf(*_xy(item.find('end'))) if item.find('end') is not None else \
                    tf(*(v + w for v, w in zip(_xy(item.find('start')), _xy(item.find('size')))))
            else:
                a = tf(*_xy(item.find('at')))
                sz = _xy(item.find('size'))
                b = (a[0] + sz[0], a[1] + sz[1])
            stroke = item.find('stroke')
            if stroke is not None and stroke.num('width', 0) >= 0 and \
                    stroke.value('type', 'solid') != 'none':
                out.extend(self.graphic(Node(['rectangle', Node(['start', str(a[0]), str(a[1])]),
                                              Node(['end', str(b[0]), str(b[1])]), stroke]),
                                        None, None))
            m = item.num('margins', size * 0.4)
            x1, x2 = min(a[0], b[0]) + m, max(a[0], b[0]) - m
            y1, y2 = min(a[1], b[1]) + m, max(a[1], b[1]) - m
            hal = 'left' if 'left' in jflags or not jflags else \
                'right' if 'right' in jflags else 'center'
            val = 'bottom' if 'bottom' in jflags else 'center' if 'center' in jflags else 'top'
            ax = {'left': x1, 'right': x2, 'center': (x1 + x2) / 2}[hal]
            ay = {'top': y1, 'bottom': y2, 'center': (y1 + y2) / 2}[val]
            p, angle = (ax, ay), int(round(_angle(item.find('at')))) % 360 \
                if item.find('at') is not None else 0
        else:
            p = tf(*_xy(item.find('at')))
            angle = int(round(_angle(item.find('at')))) % 360
            if pos is not None and t[1] != 0:
                angle = (angle + 90) % 180
            hal = 'left' if 'left' in jflags else 'right' if 'right' in jflags else 'center'
            val = 'top' if 'top' in jflags else 'bottom' if 'bottom' in jflags else 'center'
        anchor = {'left': 'start', 'right': 'end', 'center': 'middle'}[hal]
        lines = plain_text(str(item[1])).split('\n')
        pitch = size * 1.61          # KiCad stroke-font interline
        first = {'top': size, 'center': size / 2 - (len(lines) - 1) * pitch / 2,
                 'bottom': -(len(lines) - 1) * pitch}[val]
        vertical = angle in (90, 270)
        sign = 1 if angle != 270 else -1
        color = TEXT_COLOR if pos is not None else '#0000FF'
        c = font.find('color')
        if c is not None and len(c) >= 4 and any(float(v) for v in c[1:4]):
            color = '#%02X%02X%02X' % tuple(int(float(v)) for v in c[1:4])
        weight = 'bold' if font.flag('bold') else ''
        style = 'italic' if font.flag('italic') else ''
        for i, line in enumerate(lines):
            d = first + i * pitch     # distance from the anchor towards the glyph bottom
            q = (p[0] + sign * d, p[1]) if vertical else (p[0], p[1] + d)
            x, y = self.E(q)
            if not line.strip():
                continue
            out.append('T~L~%s~%s~%d~%s~~%s~%s~%s~~comment~%s~1~%s~%s~0~' % (
                num(x), num(y), (360 - angle) % 360, color, self.text_pt(effects), weight,
                style, clean_field(line), anchor, self.gid()))
        return out


def _item_points(item):
    pts = []
    for tag in ('start', 'end', 'center', 'mid'):
        n = item.find(tag)
        if n is not None:
            pts.append(_xy(n))
    p = item.find('pts')
    if p is not None:
        pts += [_xy(q) for q in p.findall('xy')]
    if item.tag == 'pin':
        return []
    return pts


def _on_segment(p, a, b, tol=1e-3):
    (px, py), (ax, ay), (bx, by) = p, a, b
    if min(ax, bx) - tol > px or px > max(ax, bx) + tol or \
            min(ay, by) - tol > py or py > max(ay, by) + tol:
        return False
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    ln = math.hypot(bx - ax, by - ay)
    return ln > 0 and abs(cross) / ln <= tol


def _bbox(shapes):
    xs, ys = [], []
    for s in shapes:
        f = s.split('~')
        try:
            xs.append(float(f[1]))
            ys.append(float(f[2]))
        except (ValueError, IndexError):
            continue
    if not xs:
        return {'x': 0, 'y': 0, 'width': 0, 'height': 0}
    return {'x': min(xs), 'y': min(ys), 'width': max(xs) - min(xs), 'height': max(ys) - min(ys)}


def pcb_pad_nets(board):
    """(reference, pad number) -> KiCad net name, from a parsed .kicad_pcb."""
    codes = {n[1]: n[2] for n in board.findall('net') if len(n) > 2}
    out = {}
    for fp in board.findall('footprint'):
        ref = None
        for p in fp.findall('property'):
            if p[1] == 'Reference':
                ref = str(p[2])
        if ref is None:
            continue
        for pad in fp.findall('pad'):
            n = pad.find('net')
            if n is None:
                continue
            name = n[2] if len(n) > 2 else (n[1] if isinstance(n[1], sexpr.Str)
                                            else codes.get(n[1], ''))
            if name:
                out[(ref, str(pad[1]))] = str(name)
    return out


def export_schematic(sch_path, project, nets, warn, name, board=None):
    sheets = load_hierarchy(sch_path, warn)
    pad_nets = pcb_pad_nets(board) if board is not None else {}
    if board is None:
        warn.add('No PCB found: schematic net names derived from labels only')
    exp = SchematicExporter(sheets, nets, warn, pad_nets, project)
    doc = exp.export(name)
    n_sym = sum(1 for d in doc['schematics'] for s in d['dataStr']['shape'] if s.startswith('LIB~'))
    return doc, '%d sheets, %d symbols' % (len(doc['schematics']), n_sym)
