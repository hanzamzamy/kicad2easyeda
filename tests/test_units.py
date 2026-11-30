from kicad2easyeda import qrcode, sexpr, strokefont
from kicad2easyeda.common import NetNames, bom_fields, clean_field, fracture, plain_text


def test_sexpr_keeps_unknown_tokens_and_strings():
    root = sexpr.parse('(kicad_pcb (version 20990101) (future_thing yes) (net "A \\"q\\""))')
    assert root.tag == 'kicad_pcb'
    assert root.value('version') == '20990101'
    assert root.find('future_thing') is not None
    net = root.find('net')[1]
    assert net == 'A "q"' and isinstance(net, sexpr.Str)


def test_plain_text_markup():
    assert plain_text('~{RST}') == 'RST#'
    assert plain_text('V_{BAT}') == 'V_BAT'
    assert plain_text('I^{2}C') == 'I2C'


def test_clean_field_removes_separators():
    assert '~' not in clean_field('a~b') and '`' not in clean_field('a`b')
    assert '#@$' not in clean_field('x#@$y') and '^^' not in clean_field('x^^y')


def test_net_names_unique():
    nets = NetNames()
    a, b = nets('/A/~{X}'), nets('/A/X#')
    assert a == '/A/X#' and b != a
    assert nets('/A/~{X}') == a


def test_bom_fields_loose_names():
    assert bom_fields({'LCSC ID': 'c25744'})['Supplier Part'] == 'C25744'
    assert bom_fields({'LCSC Part #': 'C1'}) == {}            # not an LCSC number
    assert bom_fields({'JLCPCB Part': 'C123456'})['Supplier Part'] == 'C123456'
    assert bom_fields({'LCSC ID': ''}) == {}
    got = bom_fields({'MPN': '0402WGF1002TCE', 'Manufacturer': 'UNI-ROYAL'})
    assert got == {'Manufacturer Part': '0402WGF1002TCE', 'Manufacturer': 'UNI-ROYAL'}


def test_qr_structure():
    m = qrcode.encode('BLRG-PCB-6001-00', 'L')
    assert len(m) == 21
    # finder patterns: dark 7x7 ring with dark 3x3 centre in three corners
    for ox, oy in ((0, 0), (14, 0), (0, 14)):
        assert all(m[oy][ox + i] and m[oy + 6][ox + i] for i in range(7))
        assert m[oy + 3][ox + 3] and not m[oy + 1][ox + 1]


def test_stroke_text_anchor_left_bottom():
    strokes, anchor = strokefont.render('A', (10.0, 10.0), (1.0, 1.0), 0.15, 0, False,
                                        'left', 'bottom')
    xs = [p[0] for s in strokes for p in s]
    ys = [p[1] for s in strokes for p in s]
    assert min(xs) >= 10.0 - 1e-6 and max(ys) <= 10.0 + 0.2
    assert abs(anchor[0] - min(xs)) < 0.2


def _inside(p, poly):
    c = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[i - 1]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            c = not c
    return c


def test_fracture_keeps_holes_open():
    outer = [(0, 0), (10, 0), (10, 10), (0, 10)]
    holes = [[(2, 2), (4, 2), (4, 4), (2, 4)], [(6, 6), (8, 6), (8, 8), (6, 8)]]
    ring = fracture(outer, holes)
    assert _inside((1, 1), ring) and _inside((5, 5), ring)
    assert not _inside((3, 3), ring) and not _inside((7, 7), ring)


def _pcb(body):
    from kicad2easyeda.pcb import PcbExporter
    board = sexpr.parse('(kicad_pcb (layers (0 "F.Cu" signal) (2 "B.Cu" signal)) %s)' % body)
    return PcbExporter(board, NetNames(), set())


def test_zone_holes_are_not_exported_as_zones():
    # KiCad writes a zone's holes as extra (polygon) blocks after the outline
    ex = _pcb('(zone (net "GND") (layer "F.Cu") (priority 1)'
              ' (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))'
              ' (polygon (pts (xy 4 4) (xy 6 4) (xy 6 6) (xy 4 6))))')
    ex.zones()
    areas = [s for s in ex.shapes if s.startswith('COPPERAREA')]
    assert len(areas) == 1
    assert areas[0].split('~')[4].count('M ') == 1    # one contour, hole bridged in


def test_zero_length_track_dropped():
    ex = _pcb('(segment (start 1 1) (end 1.000004 1) (width 0.1) (layer "F.Cu") (net "A"))'
              '(segment (start 1 1) (end 2 1) (width 0.1) (layer "F.Cu") (net "A"))')
    ex.tracks()
    assert len([s for s in ex.shapes if s.startswith('TRACK')]) == 1
