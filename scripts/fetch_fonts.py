#!/usr/bin/env python3
"""Download the bundled open fonts (OFL/Apache) into assets/fonts.

Core families are committed to the repo; `--all` also pre-fetches the scripts
(CJK, Arabic, Devanagari...) that are otherwise downloaded on first use.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.engine import fonts  # noqa: E402

CORE = ["Arimo", "Tinos", "Cousine", "Carlito", "Caladea", "Gelasio", "Noto Sans", "Noto Serif", "Open Sans", "Roboto",
        "Montserrat", "Roboto Condensed"]
EXTRA = [f for fams in fonts.SCRIPT_FAMILIES.values() for f in fams] + ["Lato", "Poppins", "Inter", "EB Garamond",
                                                                         "Source Sans 3", "PT Sans", "PT Serif"]

if __name__ == "__main__":
    dest = fonts.BUNDLED if "--all" not in sys.argv else fonts.BUNDLED
    for fam in CORE + (EXTRA if "--all" in sys.argv else []):
        for w in (400, 700):
            for it in (False, True):
                p = fonts.download(fam, w, it, dest)
                print(fam, w, "italic" if it else "", "->", p.name if p else "not available")
