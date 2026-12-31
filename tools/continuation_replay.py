"""Offline continuation diagnostics. Reads only supplied files, never attaches to a window."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / x) for x in ("consumer-runtime", "consumer-runtime/vendor", "relay")]
from backend.screen_vision import WindowVisionRecognizer


def summarize(path):
    counts = Counter()
    colors = Counter()
    malformed = pairs = 0
    last = None
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                code = row["code"]
                if not isinstance(code, str):
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                malformed += 1
                last = None
                continue
            counts[code] += 1
            details = row.get("details")
            if isinstance(details, dict) and isinstance(details.get("table_theme"), dict):
                color = details["table_theme"].get("color")
                if color in ("red","orange","yellow","green","cyan","blue","purple","pink","neutral","unknown"):
                    colors[color] += 1
            if (last == "auto_next_max_steps_exceeded" and code == "auto_next_infinite_retry"
                    and isinstance(details, dict) and details.get("outcome") == "max_steps"):
                pairs += 1
            last = code
    return dict(events=sum(counts.values()), codes=counts, table_colors=colors, adjacent_step_retries=pairs, malformed=malformed)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", type=Path)
    parser.add_argument("--expect", help="Expected screen for a homogeneous set of PNG files")
    parser.add_argument("--phase", help="Vision phase, e.g. settling")
    parser.add_argument("--target", help="Require a located, unlocked target in every frame")
    parser.add_argument("paths", type=Path, nargs="*")
    args = parser.parse_args()
    paths = [image for p in args.paths for image in (sorted(p.glob("*.png")) if p.is_dir() else [p])]
    if not paths and (args.paths or args.expect or args.target or not args.log):
        parser.error("No input frames")
    report = {}
    if args.log:
        report["log"] = summarize(args.log)
    if paths:
        rec = WindowVisionRecognizer()
        screens = Counter()
        by_color = {}
        misses = []
        methods = Counter()
        points = []
        for path in paths:
            with Image.open(path) as image:
                frame = np.array(image.convert("RGB"))
            analysis = rec.analyze_screen_state(frame, expected_phase=args.phase)
            theme = (analysis.details or {}).get("table_theme") or {}
            bucket = by_color.setdefault(theme.get("color") or "unknown", Counter())
            bucket["frames"] += 1
            bucket["adapted"] += int(bool(theme.get("adapted")))
            screens[analysis.screen] += 1
            target = analysis.targets.get(args.target)
            usable = bool(target and not target.locked and (target.grounded or target.used_template))
            if usable:
                methods[target.cv_method] += 1
                points.append((target.x_1280, target.y_720))
            if (args.expect and analysis.screen != args.expect) or (args.target and not usable):
                bucket["misses"] += 1
                misses.append(dict(file=path.name, screen=analysis.screen, target_usable=usable))
        if points:
            report["bounds_1280x720"] = [[min(values), max(values)] for values in zip(*points)]
        report.update(frames=len(paths), by_color=by_color, screens=screens, target_methods=methods, misses=misses)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report.get("misses") or report.get("log", {}).get("malformed")))


if __name__ == "__main__":
    raise SystemExit(main())
