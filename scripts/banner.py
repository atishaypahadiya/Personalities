"""Render docs/banner.png (1280x640) for the README with headless Chrome.

    uv run python scripts/banner.py [--chrome PATH]

The page uses the same embedded fonts and meadow crops as report.html, so the
banner and the report look like one thing.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from council import viewer  # noqa: E402

# (left, top, size, seat) from the banner mockup: the council in a heap, one voice off on its own.
SEEDS = [(852, 184, 54, "prioritizer"), (938, 169, 62, "skeptic"), (852, 168, 54, "taste"), (833, 258, 80, "outsider"),
         (850, 211, 54, "realist"), (894, 188, 62, "attacker"), (962, 190, 62, "long-horizon"),
         (890, 205, 80, "first-principles"), (903, 223, 54, "auditor"), (904, 235, 62, "simplicity")]
LONE = (1150, 120, 44, "advocate")

CHROME = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "google-chrome", "chromium"]


def page() -> str:
    seeds = "".join(
        f'<span class="dot" style="left:{x}px;top:{y}px">{viewer.seed(k, d)}</span>' for x, y, d, k in SEEDS)
    x, y, d, k = LONE
    seeds += f'<span class="dot lone" style="left:{x}px;top:{y}px">{viewer.seed(k, d)}</span>'
    css = viewer.CSS.replace("{{meadow}}", viewer._b64("meadow.jpg"))
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{viewer.fonts_css()}{css}
body{{margin:0;width:1280px;height:640px;overflow:hidden;background:var(--mist);background-size:auto}}
.banner{{position:relative;width:1280px;height:640px;overflow:hidden}}
.glow{{position:absolute;left:-30%;bottom:-62%;width:120%;height:120%;filter:blur(30px);transform:rotate(-8deg);
background:radial-gradient(46% 52% at 32% 74%,#0F3B1E 0%,#276B2E 26%,#78B23A 46%,rgba(190,206,120,.7) 60%,
rgba(214,224,190,.32) 70%,rgba(238,240,234,0) 80%)}}
.words{{position:absolute;left:84px;top:92px;width:600px}}
.name{{font-family:var(--display);font-weight:270;font-size:104px;line-height:.95;letter-spacing:-.035em}}
.tag{{margin:26px 0 0;font-size:28px;line-height:1.3;font-weight:300;color:#2F3E33}}
.tag b{{font-weight:650}}
.dot{{position:absolute;border-radius:50%;box-shadow:0 14px 30px -18px rgba(15,59,30,.6);line-height:0}}
.lone{{box-shadow:none}}
</style></head><body><div class="banner">
<div class="glow"></div>
<div class="words"><div class="name">personalities</div>
<p class="tag">Simulated reviewers on one local model read your work, <b>argue about it,</b> and leave notes in the margins.</p></div>
{seeds}</div></body></html>"""


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--chrome", help="path to Chrome or Chromium")
    p.add_argument("--out", type=Path, default=ROOT / "docs" / "banner.png")
    args = p.parse_args()
    chrome = args.chrome or next((c for c in CHROME if shutil.which(c) or Path(c).exists()), None)
    if not chrome:
        sys.exit("no Chrome found; pass --chrome PATH")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        html = Path(tmp) / "banner.html"
        html.write_text(page())
        subprocess.run([chrome, "--headless=new", "--hide-scrollbars", "--force-device-scale-factor=1",
                        "--window-size=1280,640", "--virtual-time-budget=2000",
                        f"--screenshot={args.out.resolve()}", html.as_uri()],
                       check=True, capture_output=True)
    print(args.out)


if __name__ == "__main__":
    main()
