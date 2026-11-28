#!/usr/bin/env python3
"""Render the Post 1 hero card (devlog-card.png) from the real devlog bundle.

Every number and the 96-bar waveform come from outputs/devlog_bundle.json, with
one exception. The bundle stores the frame-count duration (58.572 s), which
includes the leading Info frame. The headline uses the decoded playback length
instead (PLAYBACK_SECONDS, 58.484719 s from ffprobe, shown as 58.5s). See the
README Engineering notes for the measured breakdown.

Writes scripts/card.html (waveform as inline SVG rects) and screenshots it with
headless Chrome at exactly 1600 x 900. No sponsorship line or URL is drawn.

Font: scripts/fonts/inter-var.woff2 is not committed (the font is SIL OFL and
its license file is not shipped here). Without that file the card uses the
system UI font stack. The headline shrinks if needed so it stays on one line
inside the content width.

Usage: py -3 scripts/render_card.py
"""

from __future__ import annotations

import html
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
BUNDLE_PATH = ROOT / "outputs" / "devlog_bundle.json"
CARD_HTML = SCRIPTS_DIR / "card.html"
CARD_PNG = ROOT / "devlog-card.png"
FONT_PATH = SCRIPTS_DIR / "fonts" / "inter-var.woff2"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")

CANVAS_W = 1600
CANVAS_H = 900
MARGIN = 104
CONTENT_W = CANVAS_W - 2 * MARGIN
HEADLINE_PX = 96
# ffprobe format duration of outputs/devlog.mp3 (decoded playback). The bundle
# does not store this value. Its frame-count duration is 58.572 s.
PLAYBACK_SECONDS = 58.484719
EXPECTED_BARS = 96
EXPECTED_CHAPTERS = 6
PLAYED_FRACTION = 0.62  # first ~62% of bars form the played (ink) segment

# Palette: flat Swiss editorial. No gradients, shadows, or glow.
BG = "#F4F2EE"
INK = "#141414"
MUTED = "#57534E"
MUTED_2 = "#8A857C"
HAIRLINE = "#D4CFC7"
BAR_IDLE = "#CBC5BC"
ACCENT = "#FF5B1F"

# Waveform geometry in canvas pixels.
WAVE_CY = 440
WAVE_MAX_H = 240
BAR_W = 8
PLAYHEAD_PAD = 16
RAIL_Y = 616
TICK_H = 12
TICK_LABEL_BASELINE = RAIL_Y + 28

TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Devlog hero card</title>
<style>
__FONT_FACE__
* { margin: 0; padding: 0; box-sizing: border-box; }
html, body {
  width: __W__px;
  height: __H__px;
  overflow: hidden;
  background: __BG__;
}
body {
  position: relative;
  color: __INK__;
  font-family: "Inter Card", "Inter", system-ui, "Segoe UI", Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
}
.eyebrow {
  position: absolute;
  left: __M__px;
  top: __M__px;
  font-size: 24px;
  line-height: 1.2;
  font-weight: 600;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: __MUTED__;
  white-space: nowrap;
}
.headline {
  position: absolute;
  left: __M__px;
  top: 156px;
  font-size: __HEADLINE_PX__px;
  font-weight: 800;
  letter-spacing: -0.04em;
  line-height: 1.02;
  color: __INK__;
  white-space: nowrap;
}
.wave {
  position: absolute;
  left: 0;
  top: 0;
  width: __W__px;
  height: __H__px;
  display: block;
}
.tick-label {
  font-family: "Inter Card", "Inter", system-ui, "Segoe UI", Arial, sans-serif;
  font-size: 20px;
  font-weight: 500;
  fill: __MUTED_2__;
  font-variant-numeric: tabular-nums;
}
.stats {
  position: absolute;
  left: __M__px;
  top: 690px;
  width: __CW__px;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
}
.stat-value {
  font-size: 44px;
  font-weight: 700;
  line-height: 1.1;
  letter-spacing: -0.02em;
  color: __INK__;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.stat-label {
  margin-top: 6px;
  font-size: 30px;
  font-weight: 500;
  line-height: 1.2;
  color: __MUTED__;
  white-space: nowrap;
}
</style>
</head>
<body data-font="pending">
  <p class="eyebrow">__EYEBROW__</p>
  <h1 class="headline">__HEADLINE__</h1>
  <svg class="wave" xmlns="http://www.w3.org/2000/svg" width="__W__" height="__H__" viewBox="0 0 __W__ __H__" aria-hidden="true">
__WAVE__
  </svg>
  <div class="stats">
    __STATS__
  </div>
  <script>
    function fitHeadline() {
      var headline = document.querySelector('.headline');
      var size = __HEADLINE_PX__;
      var width = headline.getBoundingClientRect().width;
      if (width > __CW__) {
        size = Math.floor(size * __CW__ / width);
        headline.style.fontSize = size + 'px';
        width = headline.getBoundingClientRect().width;
      }
      document.body.setAttribute('data-headline-px', String(size));
      document.body.setAttribute('data-headline-width', width.toFixed(1));
      document.body.setAttribute('data-headline-fit', width <= __CW__ ? 'yes' : 'no');
    }
    function finish(state) {
      document.body.setAttribute('data-font', state);
      fitHeadline();
    }
    document.fonts.load('800 __HEADLINE_PX__px "Inter Card"').then(function (faces) {
      finish(faces.length ? 'inter' : 'fallback');
    }, function () {
      finish('error');
    });
  </script>
</body>
</html>
"""


def load_numbers() -> dict:
    with BUNDLE_PATH.open(encoding="utf-8") as handle:
        bundle = json.load(handle)
    repo = bundle["repo"]
    audio = bundle["audio"]
    gmi = bundle["gmi_run"]
    verification = bundle["verification"]
    stages = gmi["stages"]
    peaks = audio["waveform_peaks"]
    chapters = bundle["script"]["chapters"]

    if len(peaks) != EXPECTED_BARS:
        raise SystemExit(f"expected {EXPECTED_BARS} waveform peaks, found {len(peaks)}")
    if len(chapters) != EXPECTED_CHAPTERS:
        raise SystemExit(f"expected {EXPECTED_CHAPTERS} chapters, found {len(chapters)}")
    if verification.get("passed") is not True:
        raise SystemExit("bundle verification did not pass; refusing to render")
    if any(stage.get("status") != "success" for stage in stages):
        raise SystemExit("a GMI stage did not succeed; refusing to render")
    model_ids = " ".join(stage["model_id"] for stage in stages)
    if "Qwen3.6" not in model_ids or "speech-2.8" not in model_ids:
        raise SystemExit(f"unexpected model ids: {model_ids}")

    grounded = verification["grounded_commit_count"]
    total = verification["total_repo_commits"]
    if grounded != total or total != repo["commit_count"]:
        raise SystemExit("commit grounding mismatch; refusing to render")

    duration = float(audio["duration_seconds"])  # 58.572, frame-count based
    if abs(PLAYBACK_SECONDS - duration) > 0.5:
        raise SystemExit("PLAYBACK_SECONDS disagrees with the bundle duration; re-check with ffprobe")

    return {
        "commits": total,
        "grounded": grounded,
        "playback_seconds": PLAYBACK_SECONDS,  # 58.484719 -> 58.5
        "duration": duration,
        "api_calls": len(stages),
        "cost_usd": float(gmi["total_list_price_usd"]),
        "peaks": [float(p) for p in peaks],
        "chapters": chapters,
    }


def headline_text(numbers: dict) -> str:
    return (
        f"{numbers['commits']} commits. "
        f"{numbers['playback_seconds']:.1f}s audio. "
        f"${numbers['cost_usd']:.3f}."
    )


def waveform_svg(numbers: dict) -> str:
    peaks = numbers["peaks"]
    duration = numbers["duration"]
    pitch = CONTENT_W / len(peaks)
    played = round(PLAYED_FRACTION * len(peaks))
    right = MARGIN + CONTENT_W
    parts = [
        f'<line x1="{MARGIN}" y1="{WAVE_CY}" x2="{right}" y2="{WAVE_CY}" stroke="{HAIRLINE}" stroke-width="1"/>'
    ]
    for index, peak in enumerate(peaks):
        height = max(BAR_W, peak * WAVE_MAX_H)
        x = MARGIN + index * pitch + (pitch - BAR_W) / 2
        y = WAVE_CY - height / 2
        fill = INK if index < played else BAR_IDLE
        parts.append(
            f'<rect x="{x:.2f}" y="{y:.2f}" width="{BAR_W}" height="{height:.2f}" rx="{BAR_W / 2:g}" fill="{fill}"/>'
        )
    # Playhead: the single accent mark, centred in the gap between bars played-1 and played.
    playhead_x = MARGIN + played * pitch
    top = WAVE_CY - WAVE_MAX_H / 2 - PLAYHEAD_PAD
    bottom = WAVE_CY + WAVE_MAX_H / 2 + PLAYHEAD_PAD
    parts.append(
        f'<rect x="{playhead_x - 1.5:.2f}" y="{top:.2f}" width="3" height="{bottom - top:.2f}" fill="{ACCENT}"/>'
    )
    parts.append(f'<circle cx="{playhead_x:.2f}" cy="{top:.2f}" r="5" fill="{ACCENT}"/>')
    # Chapter rail: hairline baseline with a tick and label at each real chapter start.
    parts.append(
        f'<line x1="{MARGIN}" y1="{RAIL_Y}" x2="{right}" y2="{RAIL_Y}" stroke="{HAIRLINE}" stroke-width="1"/>'
    )
    for index, chapter in enumerate(numbers["chapters"]):
        x = MARGIN + CONTENT_W * float(chapter["start_sec"]) / duration
        parts.append(
            f'<line x1="{x:.2f}" y1="{RAIL_Y - TICK_H}" x2="{x:.2f}" y2="{RAIL_Y}" stroke="{MUTED_2}" stroke-width="1.5"/>'
        )
        parts.append(
            f'<text class="tick-label" x="{x + 6:.2f}" y="{TICK_LABEL_BASELINE}">{index + 1:02d}</text>'
        )
    return "\n".join("    " + part for part in parts)


def stats_html(numbers: dict) -> str:
    cells = [
        (f"{numbers['api_calls']} model calls", "Qwen3.6 + MiniMax 2.8"),
        (f"{numbers['grounded']} / {numbers['commits']} commits", "checked before TTS"),
        (f"${numbers['cost_usd']:.3f}", "GMI list cost"),
    ]
    return "\n    ".join(
        f'<div class="stat"><p class="stat-value">{html.escape(value)}</p>'
        f'<p class="stat-label">{html.escape(label)}</p></div>'
        for value, label in cells
    )


def font_face_css() -> str:
    if not FONT_PATH.is_file():
        return ""
    return (
        "@font-face {\n"
        '  font-family: "Inter Card";\n'
        '  src: url("fonts/inter-var.woff2") format("woff2");\n'
        "  font-weight: 100 900;\n"
        "  font-style: normal;\n"
        "  font-display: block;\n"
        "}"
    )


def build_html(numbers: dict) -> str:
    replacements = {
        "__W__": str(CANVAS_W),
        "__H__": str(CANVAS_H),
        "__M__": str(MARGIN),
        "__CW__": str(CONTENT_W),
        "__BG__": BG,
        "__INK__": INK,
        "__MUTED_2__": MUTED_2,
        "__MUTED__": MUTED,
        "__FONT_FACE__": font_face_css(),
        "__HEADLINE_PX__": str(HEADLINE_PX),
        "__EYEBROW__": "GIT LOG TO AUDIO DEVLOG",
        "__HEADLINE__": html.escape(headline_text(numbers)),
        "__WAVE__": waveform_svg(numbers),
        "__STATS__": stats_html(numbers),
    }
    out = TEMPLATE
    for token, value in replacements.items():
        out = out.replace(token, value)
    return out


def chrome_command(profile: Path, url: str, extra: list[str]) -> list[str]:
    return [
        str(CHROME),
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--no-first-run",
        "--no-default-browser-check",
        f"--user-data-dir={profile}",
        "--force-device-scale-factor=1",
        f"--window-size={CANVAS_W},{CANVAS_H}",
        "--virtual-time-budget=2000",
        *extra,
        url,
    ]


def png_size(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[:24]
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit(f"not a PNG: {path}")
    return struct.unpack(">II", header[16:24])


def dom_attr(dom: str, name: str) -> str:
    match = re.search(rf'{name}="([^"]*)"', dom)
    return match.group(1) if match else "missing"


def main() -> int:
    if not CHROME.exists():
        raise SystemExit(f"Chrome not found: {CHROME}")
    numbers = load_numbers()
    CARD_HTML.write_text(build_html(numbers), encoding="utf-8")
    font_present = FONT_PATH.is_file()
    if not font_present:
        print(f"note: {FONT_PATH} not found; rendering with the system UI font fallback")
    url = CARD_HTML.as_uri()
    profile = Path(tempfile.mkdtemp(prefix="devlog-card-chrome-"))
    dom = ""
    try:
        dom_run = subprocess.run(chrome_command(profile, url, ["--dump-dom"]), capture_output=True, timeout=180)
        dom = dom_run.stdout.decode("utf-8", errors="replace")
        if font_present and 'data-font="inter"' not in dom:
            raise SystemExit('Inter Card font did not load (expected data-font="inter"); check scripts/fonts/')
        if 'data-headline-fit="yes"' not in dom:
            raise SystemExit(
                f"headline does not fit on one line within {CONTENT_W}px "
                f"(measured {dom_attr(dom, 'data-headline-width')}px)"
            )
        if CARD_PNG.exists():
            CARD_PNG.unlink()
        shot_run = subprocess.run(
            chrome_command(profile, url, [f"--screenshot={CARD_PNG}"]), capture_output=True, timeout=180
        )
        if shot_run.returncode != 0 or not CARD_PNG.exists():
            err = shot_run.stderr.decode("utf-8", errors="replace")[-800:]
            raise SystemExit(f"screenshot failed (exit {shot_run.returncode}): {err}")
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    width, height = png_size(CARD_PNG)
    if (width, height) != (CANVAS_W, CANVAS_H):
        raise SystemExit(f"unexpected PNG size {width}x{height}")
    headline_px = dom_attr(dom, "data-headline-px")
    if headline_px != str(HEADLINE_PX):
        print(f"note: headline shrunk from {HEADLINE_PX}px to {headline_px}px to stay on one line")
    print(f"font state: {dom_attr(dom, 'data-font')}")
    print(f"headline: {headline_text(numbers)} ({headline_px}px, {dom_attr(dom, 'data-headline-width')}px wide)")
    print(f"wrote {CARD_HTML}")
    print(f"wrote {CARD_PNG} ({width}x{height})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
