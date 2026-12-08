import os
import pwd
import grp
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPLOYMENT = ROOT / "deployment"
OUTPUT = DEPLOYMENT / "rendered"

USER = pwd.getpwuid(os.getuid()).pw_name
GROUP = grp.getgrgid(os.getgid()).gr_name

if os.getuid() == 0:
    raise SystemExit("Run as a normal user, not root.")

if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(ROOT)):
    raise SystemExit("Unsupported installation path.")

replacements = {
    "__AIRVIEW_USER__": USER,
    "__AIRVIEW_GROUP__": GROUP,
    "__AIRVIEW_DIR__": str(ROOT),
}

templates = sorted(DEPLOYMENT.glob("*.service.in"))

if len(templates) != 4:
    raise SystemExit("Expected four service templates.")

OUTPUT.mkdir(exist_ok=True)

for template in templates:
    source = template.read_text(encoding="utf-8")

    for old, new in replacements.items():
        source = source.replace(old, new)

    if "__AIRVIEW_" in source:
        raise SystemExit("Unresolved placeholder.")

    target = OUTPUT / template.name.removesuffix(".in")
    target.write_text(source, encoding="utf-8")

    print(f"[OK] {target.name}")

for timer in DEPLOYMENT.glob("*.timer"):
    shutil.copy2(timer, OUTPUT / timer.name)
    print(f"[OK] {timer.name}")

print(f"\nUser: {USER}")
print(f"Group: {GROUP}")
print(f"Project: {ROOT}")
print(f"Output: {OUTPUT}")
print("No system services were installed.")
