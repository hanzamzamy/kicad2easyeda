"""Connectivity check: KiCad's own netlist (via kicad-cli) vs. the nets an
EasyEDA Std editor would derive from our exported schematic JSON.

    python3 tools/check_sch.py project.kicad_sch SCH_project.json

EasyEDA rules modelled: wires connect at their end points, pins / labels /
flags / ports connect at their anchor point, and every net label, net flag and
net port with the same name is one net across all sheets.
"""

import collections
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from kicad2easyeda import sexpr  # noqa: E402
from kicad2easyeda.common import NetNames  # noqa: E402


def kicad_netlist(sch):
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, 'n.net')
        subprocess.run(['kicad-cli', 'sch', 'export', 'netlist', '--format', 'kicadsexpr',
                        '-o', out, sch], check=True, capture_output=True)
        root = sexpr.load(out)
    nets = {}
    for net in root.find('nets').findall('net'):
        name = str(net.value('name'))
        nets[name] = {(str(n.value('ref')), str(n.value('pin'))) for n in net.findall('node')}
    return nets


class UF(dict):
    def find(self, a):
        self.setdefault(a, a)
        while self[a] != a:
            self[a] = self[self[a]]
            a = self[a]
        return a

    def union(self, a, b):
        self[self.find(a)] = self.find(b)


def easyeda_nets(doc):
    uf = UF()
    pins = []
    for si, sheet in enumerate(doc['schematics']):
        for shape in sheet['dataStr']['shape']:
            parts = shape.split('#@$')
            f = parts[0].split('~')
            pt = lambda x, y: (si, round(float(x), 2), round(float(y), 2))  # noqa: E731
            if f[0] == 'W':
                c = f[1].split()
                pts = [pt(c[i], c[i + 1]) for i in range(0, len(c), 2)]
                for a, b in zip(pts, pts[1:]):
                    uf.union(a, b)
            elif f[0] == 'N':
                uf.union(pt(f[1], f[2]), ('name', f[5]))
            elif f[0] == 'F':
                segs = shape.split('^^')
                head = segs[0].split('~')
                name = segs[2].split('~')[0]
                uf.union(pt(head[2], head[3]), ('name', name))
            elif f[0] == 'LIB':
                ref = None
                if '`package`NONE`' in '`' + f[3] + '`':
                    continue    # no package: EasyEDA keeps it off the PCB / netlist
                for p in parts[1:]:
                    g = p.split('~')
                    if g[0] == 'T' and g[1] == 'P':
                        ref = g[12].split('.')[0]   # "U1.2" sub-part -> U1
                for p in parts[1:]:
                    if p.startswith('P~'):
                        g = p.split('^^')[0].split('~')
                        pins.append(((ref, g[3]), pt(g[4], g[5])))
    nets = collections.defaultdict(set)
    names = collections.defaultdict(set)
    for (ref, num), p in pins:
        nets[uf.find(p)].add((ref, num))
    for k in list(uf):
        if isinstance(k, tuple) and k[0] == 'name':
            names[uf.find(k)].add(k[1])
    return nets, names


def pcb_pad_nets(path):
    """(ref, pad number) -> net name from the board, if there is one."""
    if not os.path.exists(path):
        return {}
    out = {}
    for fp in sexpr.load(path).findall('footprint'):
        ref = next((str(p[2]) for p in fp.findall('property') if p[1] == 'Reference'), None)
        for pad in fp.findall('pad'):
            net = pad.find('net')
            if ref and net is not None and len(net) > 1:
                out[(ref, str(pad[1]))] = str(net[-1])
    return out


def main():
    truth = kicad_netlist(sys.argv[1])
    # a pin listed in several nets (duplicate pin numbers in a symbol) is ambiguous in
    # KiCad itself; its PCB pad takes one of them. Leave such pins out of the comparison.
    count = collections.Counter(m for members in truth.values() for m in members)
    ambiguous = sorted(m for m, c in count.items() if c > 1)
    pads = pcb_pad_nets(os.path.splitext(sys.argv[1])[0] + '.kicad_pcb')
    resolved = {m: pads[m] for m in ambiguous if m in pads}
    truth = {k: {m for m in v if count[m] == 1 or resolved.get(m) == k}
             for k, v in truth.items()}
    truth = {k: v for k, v in truth.items() if v}
    ambiguous = [m for m in ambiguous if m not in resolved]
    if resolved:
        print('  in several KiCad nets, checked against the PCB pad net: %s' % sorted(resolved))
    if ambiguous:
        print('  in several KiCad nets, no PCB pad (skipped): %s' % ambiguous)
    doc = json.load(open(sys.argv[2]))
    groups, names = easyeda_nets(doc)
    groups = {g: set(m) - set(ambiguous) for g, m in groups.items()}
    mapper = NetNames()
    pin_group = {}
    for g, members in groups.items():
        for m in members:
            pin_group[m] = g
    split = merged = wrong_name = ok = 0
    examples = collections.defaultdict(list)
    seen_groups = {}
    for kname, members in truth.items():
        gs = {pin_group.get(m) for m in members}
        if None in gs:
            examples['pin missing'].append((kname, [m for m in members if m not in pin_group]))
            continue
        if len(gs) > 1:
            split += 1
            examples['split'].append((kname, [sorted(m for m in members if pin_group[m] == g)
                                              for g in gs]))
            continue
        g = gs.pop()
        if g in seen_groups:
            merged += 1
            examples['merged'].append((kname, seen_groups[g]))
            continue
        seen_groups[g] = kname
        if groups[g] != members:
            examples['extra pins'].append((kname, sorted(groups[g] - members)))
        expect = mapper(kname)
        got = names.get(g, set())
        if got and expect not in got:
            wrong_name += 1
            examples['name'].append((kname, sorted(got)))
        elif not got and not kname.startswith(('Net-(', 'unconnected-(')):
            examples['unnamed (auto-named in EasyEDA)'].append(kname)
        ok += 1
    print('KiCad nets: %d   matched: %d   split: %d   merged: %d   name mismatches: %d'
          % (len(truth), ok, split, merged, wrong_name))
    for k, v in examples.items():
        print('  %s (%d): %s' % (k, len(v), v[:4]))


if __name__ == '__main__':
    main()
