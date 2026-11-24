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
