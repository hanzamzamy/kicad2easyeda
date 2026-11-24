"""Generate kicad2easyeda/newstroke.json from KiCad's common/newstroke_font.cpp.

Usage: python3 tools/build_font.py path/to/newstroke_font.cpp

Only glyphs below U+3000 are kept (Latin, Greek, Cyrillic, symbols); CJK is
dropped to keep the file small. The glyph data is KiCad's "newstroke" font
(GPL-2.0-or-later, see the header of newstroke_font.cpp).
"""

import json
import os
import re
import sys

LAST_CODEPOINT = 0x3000


def main():
    src = open(sys.argv[1], encoding='utf-8').read()
    body = src[src.index('newstroke_font[] ='):]
    body = body[body.index('{') + 1:body.index('};')]
    body = re.sub(r'/\*.*?\*/', '', body, flags=re.S)
    glyphs = [bytes(s, 'utf-8').decode('unicode_escape')
              for s in re.findall(r'"((?:[^"\\]|\\.)*)"', body)]
    glyphs = glyphs[:LAST_CODEPOINT - 0x20]
    out = os.path.join(os.path.dirname(__file__), '..', 'kicad2easyeda', 'newstroke.json')
    with open(out, 'w') as f:
        json.dump(glyphs, f, separators=(',', ':'))
    print('%d glyphs -> %s' % (len(glyphs), os.path.normpath(out)))


if __name__ == '__main__':
    main()
