# kicad2easyeda

Export a KiCad project (schematic + PCB) to an **EasyEDA Standard** project.
EasyEDA Pro (also the editor inside JLCONE) can import EasyEDA Standard files too.

The tool reads the KiCad files directly. It has no dependencies (Python 3.10+ standard
library only), does not need KiCad installed, and ignores S-expression tokens it does not
know, so files from newer KiCad versions still load. It was developed against KiCad 10.

## Install

```
pip install kicad2easyeda
# or the latest code
pip install git+https://github.com/hanzamzamy/kicad2easyeda
```

`pipx install .` works too if you only want the command.

## Usage

```
kicad2easyeda path/to/project.kicad_pro -o easyeda_out
```

The argument can be a `.kicad_pro`, `.kicad_pcb` or `.kicad_sch` file, or a project folder.
`python3 -m kicad2easyeda ...` works without installing.

From Python:

```python
from kicad2easyeda import export_project

result = export_project("path/to/project.kicad_pro", "easyeda_out")
print(result.files)   # {'pcb': ..., 'schematic': ..., 'backup': ..., 'report': ...}
print(result.notes)   # everything that could not be mapped 1:1
```

Output:

| File | Use |
|---|---|
| `PCB_<name>.json` | EasyEDA Std: File > Open > EasyEDA... |
| `SCH_<name>.json` | EasyEDA Std: File > Open > EasyEDA... (all sheets in one document) |
| `BackupProjects_<name>.zip` | Both documents packaged like an EasyEDA Std project backup |
| `<name>_export_report.txt` | Renamed nets and everything that could not be mapped 1:1 |

Options: `--no-sch`, `--no-pcb`, `--name NAME`, `-q`, `--version`.

## What is converted

**PCB**
- Tracks, arcs and vias.
- Pads: rect, round, oval, rounded-rect, chamfered, trapezoid and custom shapes; slots,
  plated and non-plated holes, mask and paste margins.
- Footprints and symbols, with part numbers mapped to the EasyEDA BOM attributes. Field names
  are matched loosely: `LCSC ID`, `LCSC Part #`, `JLCPCB Part`... (any field with "LCSC" or
  "JLC" holding a `C123456` number), plus `MPN` / `Manufacturer Part` and `Manufacturer`.
- Copper zones, including their current fill, priority, clearance, thermal and island settings.
- Rule-area pour keepouts.
- Graphics on all layers, and the board outline.
- Text: rendered with KiCad's own stroke font, so the silkscreen matches KiCad.
- TrueType text (e.g. a custom logo font) and knockout text: exported as filled silkscreen
  shapes from KiCad's cached outlines, exactly as KiCad draws them. They are not editable
  text in EasyEDA, because EasyEDA would redraw them in a substitute font, at a different
  size and position.
- Knockout text in KiCad's stroke font: exported as filled silkscreen shapes (the box with
  the strokes cut out, traced on a 0.02 mm row grid).
- Custom pad shapes keep their paste and mask openings; pads without paste or mask in KiCad
  get none in EasyEDA either.
- QR-code barcodes: module-for-module identical to KiCad's.
- Dimensions.

**Schematic**
- Every sheet instance becomes an EasyEDA sheet.
- Symbols, with their exact KiCad graphics and pins.
- Wires, junctions, no-connects and text. Multi-line text is split into one item per line,
  placed exactly as KiCad justifies it.
- Labels, power symbols and global labels become EasyEDA net labels, net flags and net ports.
- Multi-unit parts get EasyEDA's `U1.1` / `U1.2` designators.
- Parts excluded from the board get no package, so EasyEDA keeps them off the PCB (this also
  leaves them out of the EasyEDA BOM).
- Pin-numbering quirks are resolved the way KiCad's PCB resolves them: stacked hidden NC pins
  are kept apart, hidden NC pins that repeat a real pin's number are dropped, and a visible pin
  that reuses a number elsewhere in the symbol takes the number of the pin it is stacked on.

## Net names

EasyEDA Std has no hierarchy: every net label with the same name is connected across all
sheets. So all labels are written with the **full KiCad net name** (e.g. `/Power/V_SYS`),
taken from the PCB pads. This keeps sheet-local nets apart, and the schematic and PCB net
names identical.

KiCad text markup is flattened, because `~` and `^^` are separators in the EasyEDA format:

| KiCad | EasyEDA |
|---|---|
| `~{RST}` | `RST#` |
| `V_{BAT}` | `V_BAT` |
| `I^{2}C` | `I2C` |

## Known limitations

These are listed per project in the report.

- No hierarchy: sheet symbols become drawn boxes. Buses are not converted.
- Things EasyEDA Std cannot represent:
  - DNP markers
  - blind / buried vias
  - hatched zones
- 3D models are not exported. EasyEDA uses its own model library.

## Development

```
pip install -e ".[test]"
pytest
```

The tests export a small KiCad 10 demo project (`tests/fixtures/demo`) and check the
documents: field layout, connectivity under EasyEDA's rules, BOM attributes and text placement.

### Verification tools

These need KiCad (`kicad-cli`, and the `pcbnew` Python module for the PCB check).

- `tools/roundtrip_pcb.py board.kicad_pcb PCB_x.json`: re-imports the export with KiCad's own
  EasyEDA importer and compares footprints, every pad, track, via, zone and net.
- `tools/check_drc.py board.kicad_pcb [workdir]`: runs KiCad DRC on the original and on the
  re-imported export (same rules) and compares violation counts per type. Expected noise from
  the importer: larger courtyards, text re-imported as strokes, lost DRC exclusions.
- `tools/check_visual.py board.kicad_pcb [workdir]`: plots every layer of the original and of
  the export and compares the pixels (diff image per layer). Copper goes through KiCad's
  importer; paste, mask, silkscreen, fab and drawings are drawn from the EasyEDA file itself,
  because the importer drops regions inside footprints. TrueType text in a font that is not
  installed differs by nature: kicad-cli substitutes the font, the export keeps KiCad's outlines.
- `tools/check_sch.py root.kicad_sch SCH_x.json`: compares KiCad's netlist with the connectivity
  EasyEDA would derive from the exported schematic.
- `tools/preview_sch.py SCH_x.json outdir`: SVG preview of the exported sheets.
- `tools/build_font.py newstroke_font.cpp`: regenerates `kicad2easyeda/newstroke.json` from
  KiCad's source.

## License

GPL-3.0-or-later (see `LICENSE`). `kicad2easyeda/newstroke.json` is derived from KiCad's
newstroke font (GPL-2.0-or-later). The QR encoder follows Project Nayuki's algorithm.
