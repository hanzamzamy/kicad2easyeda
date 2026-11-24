"""Round-trip check: original .kicad_pcb vs. our EasyEDA JSON re-imported by
KiCad's own EasyEDA Std importer (needs KiCad's pcbnew Python module).

    /usr/bin/python3 tools/roundtrip_pcb.py board.kicad_pcb PCB_board.json
"""

import collections
import math
import os
import sys

import pcbnew

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from kicad2easyeda.common import NetNames  # noqa: E402

TOL = 0.01  # mm


def mm(v):
    return v / 1e6


def load_json(path):
    io = pcbnew.PCB_IO_MGR.FindPluginTypeFromBoardPath(path)
    return pcbnew.PCB_IO_MGR.Load(io, path)


def pads_by_key(board, rename=None):
    out = {}
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        for p in fp.Pads():
            key = (ref, p.GetNumber(), round(mm(p.GetPosition().x), 1), round(mm(p.GetPosition().y), 1))
            out.setdefault((ref, p.GetNumber()), []).append(p)
    return out


def main():
    orig = pcbnew.LoadBoard(sys.argv[1])
    rt = load_json(sys.argv[2])
    nets = NetNames()
    problems = collections.Counter()
    examples = {}

    def bad(kind, msg):
        problems[kind] += 1
        examples.setdefault(kind, msg)

    # --- footprints
    o_fps = {fp.GetReference(): fp for fp in orig.GetFootprints()}
    r_fps = {fp.GetReference(): fp for fp in rt.GetFootprints()}
    print('footprints: orig %d, roundtrip %d (refs matched %d)'
          % (len(o_fps), len(r_fps), len(set(o_fps) & set(r_fps))))
    for ref in set(o_fps) - set(r_fps):
        bad('missing footprint', ref)

    # --- translation (importer recenters the board)
    deltas = []
    for ref in set(o_fps) & set(r_fps):
        o, r = o_fps[ref].GetPosition(), r_fps[ref].GetPosition()
        deltas.append((mm(o.x - r.x), mm(o.y - r.y)))
    dx = sorted(d[0] for d in deltas)[len(deltas) // 2]
    dy = sorted(d[1] for d in deltas)[len(deltas) // 2]
    print('translation: %.4f %.4f mm' % (dx, dy))

    def pos(p, shift):
        return (mm(p.x) + (dx if shift else 0), mm(p.y) + (dy if shift else 0))

    # --- pads
    n_pads = 0
    for ref in set(o_fps) & set(r_fps):
        o_pads = list(o_fps[ref].Pads())
        r_pads = list(r_fps[ref].Pads())
        if len([p for p in o_pads if p.IsOnCopperLayer() or p.HasHole()]) != len(r_pads):
            bad('pad count', '%s: %d vs %d' % (ref, len(o_pads), len(r_pads)))
        for op in o_pads:
            if not op.IsOnCopperLayer() or op.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
                continue    # paste/mask-only apertures are exported as regions, not pads
            n_pads += 1
            opos = pos(op.GetPosition(), False)
            best = min(r_pads, key=lambda rp: math.dist(opos, pos(rp.GetPosition(), True)),
                       default=None)
            if best is None:
                continue
            d = math.dist(opos, pos(best.GetPosition(), True))
            if d > TOL:
                bad('pad position', '%s.%s off by %.4f mm' % (ref, op.GetNumber(), d))
                continue
            if best.GetNumber() != op.GetNumber():
                bad('pad number', '%s: %s vs %s' % (ref, op.GetNumber(), best.GetNumber()))
            if best.GetNetname() != nets(op.GetNetname()):
                bad('pad net', '%s.%s: %r vs %r' % (ref, op.GetNumber(), op.GetNetname(),
                                                    best.GetNetname()))
            if op.GetAttribute() != best.GetAttribute():
                bad('pad type', '%s.%s: %s vs %s' % (ref, op.GetNumber(), op.GetAttribute(),
                                                     best.GetAttribute()))
            # compare copper area footprint via bounding boxes on the pad's layer
            lyr = pcbnew.F_Cu if op.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
            ob = op.GetBoundingBox(lyr) if hasattr(op, 'GetBoundingBox') else op.GetBoundingBox()
            rb = best.GetBoundingBox(lyr) if hasattr(best, 'GetBoundingBox') else best.GetBoundingBox()
            if abs(mm(ob.GetWidth() - rb.GetWidth())) > 0.02 or \
                    abs(mm(ob.GetHeight() - rb.GetHeight())) > 0.02:
                bad('pad size', '%s.%s: %.3fx%.3f vs %.3fx%.3f' % (
                    ref, op.GetNumber(), mm(ob.GetWidth()), mm(ob.GetHeight()),
                    mm(rb.GetWidth()), mm(rb.GetHeight())))
            if op.HasHole() and abs(mm(op.GetDrillSizeX() - best.GetDrillSizeX())) > TOL:
                bad('drill', '%s.%s: %.3f vs %.3f' % (ref, op.GetNumber(), mm(op.GetDrillSizeX()),
                                                      mm(best.GetDrillSizeX())))
    print('pads checked: %d' % n_pads)

    # --- tracks & vias: every original item must have a round-trip twin within TOL
    def items(board, shift, rename):
        segs, vias = [], []
        for t in board.GetTracks():
            net = rename(t.GetNetname()) if rename else t.GetNetname()
            if t.GetClass() == 'PCB_VIA':
                vias.append((pos(t.GetPosition(), shift), (mm(t.GetWidth(pcbnew.F_Cu)),
                                                          mm(t.GetDrill())), net))
            else:
                ends = sorted([pos(t.GetStart(), shift), pos(t.GetEnd(), shift)],
                              key=lambda p: (round(p[0], 3), round(p[1], 3)))
                layer = pcbnew.BOARD.GetStandardLayerName(t.GetLayer())
                segs.append((ends, (mm(t.GetWidth()),), (layer, net, t.GetClass())))
        return segs, vias

    def unmatched(orig_items, rt_items):
        grid = collections.defaultdict(list)
        for i, it in enumerate(rt_items):
            p = it[0][0] if isinstance(it[0], list) else it[0]
            grid[(round(p[0]), round(p[1]))].append(i)
        used, missing = set(), []
        for it in orig_items:
            p = it[0][0] if isinstance(it[0], list) else it[0]
            cands = [i for gx in (-1, 0, 1) for gy in (-1, 0, 1)
                     for i in grid.get((round(p[0]) + gx, round(p[1]) + gy), [])]
            for i in cands:
                r = rt_items[i]
                pts_o = it[0] if isinstance(it[0], list) else [it[0]]
                pts_r = r[0] if isinstance(r[0], list) else [r[0]]
                if i not in used and r[2] == it[2] and \
                        all(math.dist(a, b) <= TOL / 2 for a, b in zip(pts_o, pts_r)) and \
                        all(abs(a - b) <= TOL / 2 for a, b in zip(it[1], r[1])):
                    used.add(i)
                    break
            else:
                missing.append(it)
        return missing

    os_, ov = items(orig, False, nets)
    rs, rv = items(rt, True, None)
    ms, mv = unmatched(os_, rs), unmatched(ov, rv)
    print('segments+arcs: orig %d, roundtrip %d, unmatched %d' % (len(os_), len(rs), len(ms)))
    print('vias: orig %d, roundtrip %d, unmatched %d' % (len(ov), len(rv), len(mv)))
    for k in ms[:3]:
        bad('track mismatch', str(k))
    for k in mv[:3]:
        bad('via mismatch', str(k))

    # --- zones
    oz = collections.Counter((nets(z.GetNetname()), pcbnew.BOARD.GetStandardLayerName(l))
                             for z in orig.Zones() for l in z.GetLayerSet().Seq()
                             if not z.GetIsRuleArea())
    rz = collections.Counter((z.GetNetname(), pcbnew.BOARD.GetStandardLayerName(z.GetLayer()))
                             for z in rt.Zones() if not z.GetIsRuleArea())
    print('zones (net, layer): orig %d, roundtrip %d, unmatched %d'
          % (sum(oz.values()), sum(rz.values()), sum((oz - rz).values())))
    for k in list(oz - rz)[:3]:
        bad('zone mismatch', str(k))

    # --- nets
    on = {nets(str(n)) for n in orig.GetNetsByName().keys() if str(n)}
    rn = {str(n) for n in rt.GetNetsByName().keys() if str(n)}
    print('nets: orig %d, roundtrip %d, missing %d' % (len(on), len(rn), len(on - rn)))

    print()
    if problems:
        print('PROBLEMS:')
        for k, v in problems.most_common():
            print('  %-18s %5d   e.g. %s' % (k, v, examples[k]))
    else:
        print('No problems found.')


if __name__ == '__main__':
    main()
