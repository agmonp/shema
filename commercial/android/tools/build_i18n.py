r"""Build app/src/main/assets/i18n_en.json: the PC's dictionary (server/ui/i18n.js) + the app's own (i18n_android.json).

The app's entries win where both have the same Hebrew. Run after adding a string to either file:
    python -X utf8 commercial\android\tools\build_i18n.py
"""
import json, re
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent            # commercial/android
WEB = HERE.parent.parent / "server" / "ui" / "i18n.js"
APP = HERE / "i18n_android.json"
OUT = HERE / "app" / "src" / "main" / "assets" / "i18n_en.json"

pairs = {}
for he, en in re.findall(r'\["((?:[^"\\]|\\.)*)",\s*"((?:[^"\\]|\\.)*)"\]', WEB.read_text(encoding="utf-8")):   # several per line too
    pairs[json.loads(f'"{he}"')] = json.loads(f'"{en}"')
for he, en in json.loads(APP.read_text(encoding="utf-8")):
    pairs[he] = en
OUT.write_text(json.dumps([[k, v] for k, v in pairs.items()], ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
print(f"{len(pairs)} entries -> {OUT}")
