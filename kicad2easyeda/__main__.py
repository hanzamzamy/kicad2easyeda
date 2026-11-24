"""kicad2easyeda: export a KiCad project to an EasyEDA Standard project.

Writes, into the output directory (default: ./easyeda_out):
  PCB_<name>.json, SCH_<name>.json      open via File > Open > EasyEDA...
  BackupProjects_<name>.zip             EasyEDA project backup (both documents)
  <name>_export_report.txt              everything that could not be mapped 1:1
"""

import argparse
import os
import sys

from . import __version__
from .project import export_project


def main(argv=None):
    ap = argparse.ArgumentParser(prog='kicad2easyeda', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('project', help='.kicad_pro, .kicad_pcb, .kicad_sch or project directory')
    ap.add_argument('-o', '--output', default='easyeda_out', help='output directory')
    ap.add_argument('--name', help='document name (default: the project name)')
    ap.add_argument('--no-sch', action='store_true', help='skip the schematic')
    ap.add_argument('--no-pcb', action='store_true', help='skip the PCB')
    ap.add_argument('-q', '--quiet', action='store_true', help='print nothing on success')
    ap.add_argument('--version', action='version', version='%(prog)s ' + __version__)
    args = ap.parse_args(argv)

    try:
        result = export_project(args.project, args.output, pcb=not args.no_pcb,
                                schematic=not args.no_sch, name=args.name)
    except (OSError, ValueError) as e:
        print('kicad2easyeda: error: %s' % e, file=sys.stderr)
        return 1
    if not args.quiet:
        print('\n'.join(result.summary))
        print('Notes: %d (see %s)' % (len(result.notes),
                                      os.path.basename(result.files['report'])))
    return 0


if __name__ == '__main__':
    sys.exit(main())
