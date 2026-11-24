"""Project-level export: locate the KiCad files, run the exporters, write the outputs."""

import io
import json
import os
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import sexpr
from .common import NetNames, Warnings
from .pcb import PcbExporter
from .sch import export_schematic

README = ('Exported from KiCad by kicad2easyeda.\n\n'
          'How to use: in EasyEDA open the documents via Top menu - File - Open - EasyEDA..., '
          'select the json file, then save it into a project.\n')


@dataclass
class ExportResult:
    """What :func:`export_project` produced."""

    name: str
    files: Dict[str, str] = field(default_factory=dict)   # kind -> written path
    summary: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    renamed_nets: Dict[str, str] = field(default_factory=dict)


def read_project(pro_path):
    """Text variables and Default net class rules from a .kicad_pro file."""
    info = {'text_variables': {}, 'rules': {}}
    if not pro_path or not os.path.exists(pro_path):
        return info
    with open(pro_path, encoding='utf-8') as f:
        pro = json.load(f)
    info['text_variables'] = pro.get('text_variables') or {}
    for cls in (pro.get('net_settings') or {}).get('classes') or []:
        if cls.get('name') == 'Default':
            for key in ('track_width', 'clearance', 'via_diameter', 'via_drill'):
                if isinstance(cls.get(key), (int, float)):
                    info['rules'][key] = cls[key]
    return info


def locate(path):
    """Return (name, pro, pcb, sch) paths for a .kicad_pro / .kicad_pcb / .kicad_sch file or
    a project directory; missing files are None."""
    path = os.path.abspath(path)
    if os.path.isdir(path):
        pros = [f for f in os.listdir(path) if f.endswith('.kicad_pro')]
        if len(pros) != 1:
            raise ValueError('Expected exactly one .kicad_pro in %s, found %d'
                             % (path, len(pros)))
        path = os.path.join(path, pros[0])
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    directory = os.path.dirname(path)
    name = os.path.splitext(os.path.basename(path))[0]
    found = []
    for ext in ('.kicad_pro', '.kicad_pcb', '.kicad_sch'):
        p = os.path.join(directory, name + ext)
        found.append(p if os.path.exists(p) else None)
    return (name,) + tuple(found)


def _write_json(path, doc):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))


def _backup_zip(out_path, name, docs):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('README.txt', README)
        for fname, doc in docs:
            z.writestr(fname, json.dumps(doc, ensure_ascii=False, separators=(',', ':')))
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('%s_%s.zip' % (name, uuid.uuid4().hex), inner.getvalue())


def export_project(path, output_dir='easyeda_out', pcb=True, schematic=True,
                   name: Optional[str] = None) -> ExportResult:
    """Export a KiCad project to EasyEDA Standard files in ``output_dir``.

    Writes ``PCB_<name>.json``, ``SCH_<name>.json``, ``BackupProjects_<name>.zip`` and
    ``<name>_export_report.txt``.
    """
    pname, pro, pcb_path, sch_path = locate(path)
    name = name or pname
    project = read_project(pro)
    os.makedirs(output_dir, exist_ok=True)
    nets = NetNames()
    warn = Warnings()
    result = ExportResult(name)
    docs = []
    board = sexpr.load(pcb_path) if pcb_path else None

    if board is not None and pcb:
        exporter = PcbExporter(board, nets, warn, project, name)
        doc = exporter.export()
        out = os.path.join(output_dir, 'PCB_%s.json' % name)
        _write_json(out, doc)
        docs.append(('1-PCB_%s.json' % name, doc))
        result.files['pcb'] = out
        result.summary.append('PCB: %d footprints, %d top-level shapes -> %s'
                              % (len(exporter.placed), len(doc['shape']),
                                 os.path.basename(out)))

    if sch_path and schematic:
        doc, info = export_schematic(sch_path, project, nets, warn, name, board)
        out = os.path.join(output_dir, 'SCH_%s.json' % name)
        _write_json(out, doc)
        docs.insert(0, ('1-Schematic_%s.json' % name, doc))
        result.files['schematic'] = out
        result.summary.append('Schematic: %s -> %s' % (info, os.path.basename(out)))

    if not docs:
        raise ValueError('Nothing to export: no .kicad_pcb / .kicad_sch found for %s' % path)

    out = os.path.join(output_dir, 'BackupProjects_%s.zip' % name)
    _backup_zip(out, name, docs)
    result.files['backup'] = out
    result.summary.append('Project backup -> %s' % os.path.basename(out))

    result.renamed_nets = nets.renamed()
    result.notes = warn.lines()
    report = ['kicad2easyeda export report for %s' % name, ''] + result.summary + ['']
    if result.renamed_nets:
        report.append('Net names changed for EasyEDA (KiCad -> EasyEDA):')
        report += ['  %s -> %s' % kv for kv in sorted(result.renamed_nets.items())]
        report.append('')
    report.append('Conversion notes:')
    report += ['  - ' + line for line in result.notes] or ['  (none)']
    out = os.path.join(output_dir, '%s_export_report.txt' % name)
    with open(out, 'w', encoding='utf-8') as f:
        f.write('\n'.join(report) + '\n')
    result.files['report'] = out
    return result
