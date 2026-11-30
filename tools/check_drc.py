"""DRC parity check: KiCad DRC of the original board vs. KiCad DRC of our EasyEDA
export re-imported by KiCad's own EasyEDA Std importer (needs kicad-cli and the
pcbnew Python module). The original's .kicad_pro / .kicad_dru rules are used for both.

    /usr/bin/python3 tools/check_drc.py board.kicad_pcb [workdir]

Prints violation counts per type side by side. Known importer artefacts:
courtyards come back ~0.1 mm larger per side (extra courtyards_overlap), and
teardrops are re-imported as zones, so teardrop-specific rules may not fire.
"""

import collections
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from kicad2easyeda import export_project  # noqa: E402

IGNORED = {'lib_footprint_issues', 'lib_footprint_mismatch'}


def drc(pcb, out):
    subprocess.run(['kicad-cli', 'pcb', 'drc', '--format', 'json', '-o', out, pcb],
                   check=True, capture_output=True)
    d = json.load(open(out))
    c = collections.Counter(v['type'] for v in d['violations'] if v['type'] not in IGNORED)
    c['unconnected_items'] += len(d.get('unconnected_items', []))
    return c


def main():
    src = os.path.abspath(sys.argv[1])
    work = sys.argv[2] if len(sys.argv) > 2 else tempfile.mkdtemp(prefix='drc_')
    os.makedirs(work, exist_ok=True)
    base = os.path.splitext(src)[0]
    name = os.path.basename(base)
    res = export_project(src, os.path.join(work, 'out'), schematic=False)
    js = res.files['pcb']
    rt = os.path.join(work, 'rt.kicad_pcb')
    # pcbnew tends to crash in its exit handlers, so import in a child process
    subprocess.run([sys.executable, __file__, '--import', js, rt], capture_output=True)
    if not os.path.exists(rt):
        sys.exit('KiCad could not import ' + js)
    for ext in ('.kicad_pro', '.kicad_dru'):
        if os.path.exists(base + ext):
            shutil.copy(base + ext, os.path.join(work, 'rt' + ext))
    ref = drc(src, os.path.join(work, 'ref_drc.json'))
    exp = drc(rt, os.path.join(work, 'rt_drc.json'))
    print('%s  (reports in %s)' % (name, work))
    print('  %-28s %8s %8s' % ('violation', 'kicad', 'export'))
    for k in sorted(set(ref) | set(exp)):
        mark = '' if ref[k] == exp[k] else '   <--'
        print('  %-28s %8d %8d%s' % (k, ref[k], exp[k], mark))


def import_easyeda(js, out):
    import pcbnew
    board = pcbnew.PCB_IO_MGR.Load(pcbnew.PCB_IO_MGR.FindPluginTypeFromBoardPath(js), js)
    # The importer names layers like EasyEDA (TopSilkLayer...). Custom rules such as
    # (layer "?.Silkscreen") then fail to resolve and KiCad drops the whole .kicad_dru.
    for lid in board.GetEnabledLayers().Seq():
        board.SetLayerName(lid, pcbnew.BOARD.GetStandardLayerName(lid))
    pcbnew.SaveBoard(out, board)
    sys.stdout.flush()
    os._exit(0)


if __name__ == '__main__':
    if sys.argv[1] == '--import':
        import_easyeda(sys.argv[2], sys.argv[3])
    main()
