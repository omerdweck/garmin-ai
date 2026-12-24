"""
Writes manifest.xml and monkey.jungle for every downloaded watch the app supports.

Supported: a watch that can show an app's notification (Connect IQ 5.1), since
the morning alert is the app's main job. Each model gets the font bucket that
fits its screen width and a launcher icon in its own size.

    python3 tools/make_manifest.py
"""

import json
import pathlib

from PIL import Image, ImageDraw

DEVICES = pathlib.Path.home() / "Library/Application Support/Garmin/ConnectIQ/Devices"
OUT = pathlib.Path(__file__).resolve().parent.parent
APP_ID = "6f1c3f0e8a5b4c0d9f27b1d4c5e8a913"


def bucket(width: int) -> str:
    return "s" if width <= 240 else "m" if width <= 300 else "l" if width <= 416 else "xl"


def icon(size: int) -> None:
    """A speech bubble with a pulse line, drawn large and scaled down."""
    folder = OUT / f"resources-icon-{size}" / "drawables"
    folder.mkdir(parents=True, exist_ok=True)
    s = 400
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((25, 40, 375, 305), 95, fill="#F06A2B")
    d.polygon([(95, 280), (205, 290), (105, 385)], fill="#F06A2B")
    d.line([(70, 180), (140, 180), (175, 105), (225, 245), (260, 180), (330, 180)], fill="white", width=30, joint="curve")
    img.resize((size, size), Image.LANCZOS).save(folder / "launcher.png")
    (folder / "drawables.xml").write_text('<drawables>\n    <bitmap id="Launcher" filename="launcher.png" />\n</drawables>\n')


# Bike computers and handhelds: no wrist, no wake event, a different layout.
NOT_WATCHES = ("edge", "etrex", "gpsmap", "montana", "oregon", "rino")

products = []
for folder in sorted(DEVICES.iterdir()):
    spec = folder / "compiler.json"
    if not spec.exists() or folder.name.startswith(NOT_WATCHES):
        continue
    c = json.loads(spec.read_text())
    version = min(tuple(int(x) for x in p["connectIQVersion"].split(".")) for p in c["partNumbers"])
    kinds = {a["type"] for a in c["appTypes"]}
    if version >= (5, 1, 0) and {"watchApp", "background"} <= kinds:
        products.append((folder.name, c["resolution"]["width"], c["launcherIcon"]["width"]))

for size in {p[2] for p in products}:
    icon(size)

ids = "\n".join(f'            <iq:product id="{p[0]}"/>' for p in products)
(OUT / "manifest.xml").write_text(f"""<?xml version="1.0"?>
<!-- Written by tools/make_manifest.py -->
<iq:manifest version="3" xmlns:iq="http://www.garmin.com/xml/connectiq">
    <iq:application id="{APP_ID}" type="watch-app" name="@Strings.AppName" entry="App" launcherIcon="@Drawables.Launcher" minApiLevel="5.1.0" version="0.1.0">
        <iq:products>
{ids}
        </iq:products>
        <iq:permissions>
            <iq:uses-permission id="AudioInput"/>
            <iq:uses-permission id="Background"/>
            <iq:uses-permission id="Communications"/>
            <iq:uses-permission id="Notifications"/>
        </iq:permissions>
        <iq:languages>
            <iq:language>heb</iq:language>
            <iq:language>eng</iq:language>
        </iq:languages>
    </iq:application>
</iq:manifest>
""")
paths = "\n".join(f"{n}.resourcePath = resources;resources-{bucket(w)};resources-icon-{i}" for n, w, i in products)
for name, where in (("monkey", "prod"), ("monkey-dev", "dev")):
    (OUT / f"{name}.jungle").write_text(
        f"# Written by tools/make_manifest.py. {'The real server.' if where == 'prod' else 'A server on this computer, for the simulator.'}\n"
        f"project.manifest = manifest.xml\nbase.sourcePath = source;source-{where}\n{paths}\n")
print(len(products), "models:", " ".join(p[0] for p in products))
