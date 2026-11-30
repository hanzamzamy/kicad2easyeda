import collections
import json
import os
import zipfile

import pytest

from kicad2easyeda import export_project
from kicad2easyeda.__main__ import main

DEMO = os.path.join(os.path.dirname(__file__), 'fixtures', 'demo', 'demo.kicad_pro')

# Field counts of each shape type in files saved by the EasyEDA Std editor (6.5.x)
PCB_FIELDS = {'TRACK': 7, 'VIA': 8, 'PAD': 20, 'TEXT': 17, 'COPPERAREA': 19,
              'SOLIDREGION': 10, 'ARC': 8, 'CIRCLE': 10, 'HOLE': 6, 'LIB': 15}
SCH_FIELDS = {'W': 8, 'J': 7, 'N': 13, 'O': 7, 'T': 18, 'R': 14, 'E': 11, 'PL': 8,
              'PG': 8, 'A': 9, 'LIB': 16}


@pytest.fixture(scope='module')
def result(tmp_path_factory):
    return export_project(DEMO, str(tmp_path_factory.mktemp('out')))


def shapes(doc):
    for s in doc['shape']:
        parts = s.split('#@$')
        yield parts[0]
        for p in parts[1:]:
            yield p


def test_outputs_written(result):
    for key in ('pcb', 'schematic', 'backup', 'report'):
        assert os.path.exists(result.files[key])
    with zipfile.ZipFile(result.files['backup']) as z:
        (inner,) = z.namelist()
        import io
        names = zipfile.ZipFile(io.BytesIO(z.read(inner))).namelist()
    assert {'README.txt', '1-PCB_demo.json', '1-Schematic_demo.json'} <= set(names)


def test_pcb_content(result):
    doc = json.load(open(result.files['pcb']))
    kinds = [s.split('~')[0] for s in shapes(doc)]
    for k in ('LIB', 'PAD', 'TRACK', 'VIA', 'COPPERAREA', 'TEXT'):
        assert k in kinds, k
    for s in shapes(doc):
        f = s.split('~')
        if f[0] in PCB_FIELDS:
            assert len(f) == PCB_FIELDS[f[0]], s[:80]
    lib = next(s for s in doc['shape'] if s.startswith('LIB~')).split('~')[3]
    assert 'BOM_Supplier Part`C25744' in lib
    # EasyEDA regions hold exactly one outline
    for s in shapes(doc):
        if s.startswith('SOLIDREGION~'):
            assert s.split('~')[3].count('M') == 1
    pads = [s.split('~') for s in shapes(doc) if s.startswith('PAD~')]
    assert {p[7] for p in pads} == {'/SIG_IN', 'GND'}


def test_schematic_content(result):
    doc = json.load(open(result.files['schematic']))
    (sheet,) = doc['schematics']
    data = sheet['dataStr']
    for s in shapes(data):
        f = s.split('~')
        if f[0] in SCH_FIELDS and '^^' not in s:
            assert len(f) == SCH_FIELDS[f[0]], s[:80]
    lib = next(s for s in data['shape'] if s.startswith('LIB~')).split('~')[3]
    assert 'Supplier Part`C25744' in lib
    labels = [s.split('~')[5] for s in data['shape'] if s.startswith('N~')]
    assert labels == ['/SIG_IN']
    assert any(s.startswith('F~part_netLabel_gnD') for s in data['shape'])
    # multi-line text is split into one text item per line, bottom line on the anchor
    texts = [s.split('~') for s in data['shape'] if s.startswith('T~L')]
    lines = {t[12]: float(t[3]) for t in texts}
    assert lines['Demo'] < lines['multi-line']
    assert abs(lines['multi-line'] - 100 / 0.254) < 0.5


def test_schematic_connectivity(result):
    """R1's pins must reach the label and the GND flag under EasyEDA's rules."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
    from check_sch import easyeda_nets
    groups, names = easyeda_nets(json.load(open(result.files['schematic'])))
    net_of = {pin: names.get(g, set()) for g, pins in groups.items() for pin in pins}
    assert net_of[('R1', '1')] == {'/SIG_IN'}
    assert net_of[('R1', '2')] == {'GND'}


def test_cli(tmp_path, capsys):
    assert main([DEMO, '-o', str(tmp_path), '-q']) == 0
    assert os.path.exists(tmp_path / 'PCB_demo.json')
    assert main([str(tmp_path / 'missing.kicad_pro'), '-o', str(tmp_path)]) == 1


TINY_SCH = '''(kicad_sch (version 20250114) (generator "eeschema") (uuid "00000000-0000-0000-0000-000000000001")
  (paper "A4")
  (lib_symbols
    (symbol "X_1"
      (symbol "X_1_1_1"
        (pin passive line (at -5.08 0 0) (length 2.54) (name "G") (number "1"))
        (pin passive line (at 5.08 0 180) (length 2.54) (name "D") (number "3"))
        (pin unspecified line (at -5.08 0 0) (length 2.54) (hide yes) (name "") (number "4"))
        (pin unspecified line (at 5.08 0 180) (length 2.54) (hide yes) (name "") (number "1"))
        (pin no_connect line (at 0 5.08 270) (length 2.54) (hide yes) (name "NC") (number "3"))
        (pin no_connect line (at 0 -5.08 90) (length 2.54) (hide yes) (name "NC") (number "5"))
        (pin no_connect line (at 0 -5.08 90) (length 2.54) (hide yes) (name "NC") (number "6")))))
  (symbol (lib_name "X_1") (lib_id "lib:X") (at 100 100 0) (unit 1) (on_board %s)
    (uuid "00000000-0000-0000-0000-000000000002")
    (property "Reference" "U1" (at 100 95 0))
    (property "Value" "X" (at 100 105 0))
    (property "Footprint" "Pkg:SOT" (at 100 100 0))
    (instances (project "tiny" (path "/00000000-0000-0000-0000-000000000001"
      (reference "U1") (unit 1)))))
  (sheet_instances (path "/" (page "1"))))
'''


def _tiny_pins(tmp_path, on_board='yes'):
    sch = tmp_path / 'tiny.kicad_sch'
    sch.write_text(TINY_SCH % on_board)
    res = export_project(str(sch), str(tmp_path / 'out'))
    doc = json.load(open(res.files['schematic']))
    lib = [s for s in doc['schematics'][0]['dataStr']['shape'] if s.startswith('LIB')]
    assert len(lib) == 1, 'symbol placed via (lib_name ...) must be found'
    pins = [p.split('^^')[0].split('~') for p in lib[0].split('#@$') if p.startswith('P~')]
    return lib[0], [(g[3], (g[4], g[5])) for g in pins]


def test_pin_number_quirks(tmp_path):
    _, pins = _tiny_pins(tmp_path)
    numbers = sorted(n for n, _ in pins)
    # hidden NC "3" duplicates real pin 3 -> dropped; visible G "1" stacked on hidden
    # "4" takes that number, so number 1 only remains at the drain
    assert numbers == ['1', '3', '4', '4', '5', '6']
    at = collections.defaultdict(set)
    for n, p in pins:
        at[n].add(p)
    assert len(at['1']) == 1 and at['1'] == at['3']
    # stacked hidden NC pins 5/6 must not share an end point (EasyEDA would join them)
    assert at['5'] != at['6']


def test_excluded_from_board_has_no_package(tmp_path):
    lib, _ = _tiny_pins(tmp_path, 'no')
    assert '~package`NONE`' in lib
