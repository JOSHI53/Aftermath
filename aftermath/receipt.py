"""A receipt for what was left behind: counts and sizes, made to be shared.

It never names packages, files, projects or commands, so posting one gives
nothing away.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time

from . import report, scan

WIDTH = 38
HOME_PAGE = "github.com/JOSHI53/Aftermath"


def _count(number):
    return "{:,}".format(number)


def lines_for(data, now=None):
    """The receipt as (style, left, right) rows. Styles: title, sub, rule, row, bold, center, bars, gap."""
    now = time.localtime(now)
    rows = [("title", "AFTERMATH", ""), ("sub", "what %s left behind" % " and ".join(data["agents"] or ["Claude"]), ""), ("gap", "", "")]
    rows.append(("row", time.strftime("%d %b %Y", now).upper(), time.strftime("%H:%M", now)))
    rows.append(("rule", "", ""))
    rows.append(("row", "SESSIONS", _count(data["sessions"])))
    rows.append(("row", "COMMANDS RUN", _count(data["commands"])))
    if data["since"]:
        rows.append(("row", "SINCE", time.strftime("%d %b", time.localtime(data["since"])).upper()))
    rows.append(("rule", "", ""))

    groups = {}
    for item in data["found"]:
        count, size = groups.get(item.change.kind, (0, 0))
        groups[item.change.kind] = (count + 1 + len(item.dependencies), size + (item.size or 0))
    listed = [(count, report._NOUNS.get(kind, kind), size) for kind, (count, size) in groups.items()]
    if data["running"]:
        listed.append((len(data["running"]), "process still running", 0))
    if data["files"]:
        listed.append((len(data["files"]), "file edited outside a repo", 0))
    listed.sort(key=lambda g: (-g[2], -g[0]))
    pad = max([len(_count(c)) for c, _, _ in listed] or [1])
    for count, noun, size in listed:
        words = _plural_words(count, noun)
        rows.append(("row", "%s %s" % (_count(count).rjust(pad), words), report.size_text(size)))
    if not listed:
        rows.append(("center", "NOTHING. SPOTLESS.", ""))
    rows.append(("rule", "", ""))
    total = sum(size for _, _, size in listed)
    rows.append(("bold", "TOTAL", report.size_text(total) or "%s ITEMS" % _count(sum(c for c, _, _ in listed))))
    if data["effects"]:
        rows.append(("gap", "", ""))
        rows.append(("bold", "NO REFUNDS ON", ""))
        for line in scan.effect_lines(data["effects"])[:5]:
            service, _, what = line.partition(": ")
            rows.append(("row", "  " + service, what))
    rows += [("gap", "", ""), ("center", "THANK YOU FOR LETTING IT RUN", ""), ("bars", "", ""), ("center", HOME_PAGE, "")]
    return rows


def _plural_words(count, noun):
    if count == 1:
        return noun
    if noun.startswith("process "):
        return "processes " + noun[8:]
    if noun.startswith("file "):
        return "files " + noun[5:]
    return report.plural(count, noun).split(" ", 1)[1]


def _bars(data):
    """A barcode that depends only on the numbers printed above it."""
    seed = data["sessions"] * 7919 + data["commands"] * 104729 + len(data["found"]) * 1299709 + 17
    bits = []
    for _ in range(WIDTH - 6):
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        bits.append((seed >> 16) % 4)
    bits[0] = bits[-1] = 2  # so it always looks centred
    return bits


def _row(left, right):
    left = report.fit(left, WIDTH - len(right) - 1) if right else report.fit(left, WIDTH)
    return left + " " * (WIDTH - len(left) - len(right)) + right


def text(data, color=False, now=None):
    style = report.Style(color)
    out = ["", "  " + "▁" * (WIDTH + 4)]
    for kind, left, right in lines_for(data, now):
        if kind == "title":
            line = style.bold(" ".join(left).center(WIDTH))
        elif kind in ("sub", "center"):
            line = left.center(WIDTH)
        elif kind == "rule":
            line = "-" * WIDTH
        elif kind == "bars":
            line = "".join(" ▏▌█"[b] for b in _bars(data)).center(WIDTH)
        elif kind == "bold":
            line = style.bold(_row(left, right))
        else:
            line = _row(left, right)
        out += ["    " + line] * (2 if kind == "bars" else 1)
    out += ["  " + "╲╱" * ((WIDTH + 4) // 2), ""]
    return "\n".join(l.rstrip() for l in out)


def svg(data, now=None):
    """The same receipt as an image."""
    from html import escape

    rows, step, left, right = lines_for(data, now), 22, 34, 406
    y, body = 58, []

    def put(x, words, anchor="start", size=15, weight=400, spacing=0, fill="#1c1b19"):
        body.append('<text x="%s" y="%d" text-anchor="%s" font-size="%d" font-weight="%d"%s fill="%s" xml:space="preserve">%s</text>' % (
            x, y, anchor, size, weight, ' letter-spacing="%s"' % spacing if spacing else "", fill, escape(words)))

    for kind, one, two in rows:
        if kind == "title":
            put(222, one, "middle", 27, 700, 6)
            y += 24
        elif kind == "sub":
            put(220, one, "middle", 14, 400, 0, "#6d6a63")
            y += 10
        elif kind == "gap":
            y += 14
        elif kind == "rule":
            body.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#1c1b19" stroke-width="1.4" stroke-dasharray="5 4"/>' % (left, y - 7, right, y - 7))
            y += 16
        elif kind == "center":
            put(220, one, "middle", 13 if "/" in one else 14, 400 if "/" in one else 600, 0 if "/" in one else 1)
            y += step
        elif kind == "bars":
            x, bars = 82.0, []
            for value in _bars(data):
                if value:
                    bars.append('<rect x="%.1f" y="%d" width="%.1f" height="44"/>' % (x, y - 6, 1.8 * value))
                x += 8.7
            body.append('<g fill="#1c1b19">%s</g>' % "".join(bars))
            y += 64
        else:
            put(left, one.replace("  ", "  "), weight=700 if kind == "bold" else 400)
            if two:
                put(right, two, "end", weight=700 if kind == "bold" else 400)
            y += step
    bottom, teeth = y + 6, []
    for number in range(21, -1, -1):
        teeth.append("%d,%d" % (20 + number * 400 // 21, bottom + (10 if number % 2 else 0)))
    paper = "M20,20 H420 V%d L%s Z" % (bottom, " ".join(teeth))
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 440 {h}" width="440" height="{h}" role="img" aria-label="Aftermath receipt" '
        'font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, \'DejaVu Sans Mono\', monospace">'
        '<defs><filter id="s" x="-10%" y="-5%" width="120%" height="112%"><feDropShadow dx="0" dy="3" stdDeviation="6" flood-opacity=".28"/></filter></defs>'
        '<path d="{paper}" fill="#fdfbf5" filter="url(#s)"/>{body}</svg>\n'
    ).format(h=bottom + 30, paper=paper, body="".join(body))


def _to_png(source, target):
    """Convert with whatever this machine has. True when it worked."""
    chrome = next((p for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", shutil.which("google-chrome"),
                               shutil.which("chromium"), shutil.which("chromium-browser")) if p and os.path.exists(p)), None)
    height = int(open(source, encoding="utf-8").read().split('height="')[1].split('"')[0])
    attempts = [["rsvg-convert", "--zoom", "2", "--output", target, source], ["magick", "-density", "192", "-background", "none", source, target]]
    if chrome:
        as_root = ["--no-sandbox"] if hasattr(os, "geteuid") and os.geteuid() == 0 else []  # Chrome won't start as root otherwise
        attempts.append([chrome, "--headless", "--hide-scrollbars", "--force-device-scale-factor=2", "--default-background-color=00000000",
                         "--window-size=440,%d" % height, "--screenshot=" + target] + as_root + ["file://" + source])
    for argv in attempts:
        if shutil.which(argv[0]) or os.path.exists(argv[0]):
            try:
                subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            except (OSError, subprocess.SubprocessError):
                continue
            if os.path.exists(target) and os.path.getsize(target):
                return True
    return False


def save(data, path):
    """Write an SVG or PNG. Returns the path written."""
    path = os.path.abspath(os.path.expanduser(path))
    if not path.endswith(".png"):
        path = path if path.endswith(".svg") else path + ".svg"
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(svg(data))
        return path
    fd, source = tempfile.mkstemp(suffix=".svg")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(svg(data))
    try:
        if _to_png(source, path):
            return path
    finally:
        os.unlink(source)
    return save(data, path[:-4] + ".svg")


def main(argv):
    data = scan.scan(scan._progress())
    wanted = argv[argv.index("--save") + 1] if "--save" in argv and argv.index("--save") + 1 < len(argv) else None
    if "--save" in argv and not wanted:
        wanted = "aftermath-receipt.svg"
    print(text(data, report.use_color()))
    if wanted:
        written = save(data, wanted)
        print("Saved to %s" % written)
        if wanted.endswith(".png") and not written.endswith(".png"):
            print("(No tool here could make a PNG, so this is an SVG. It opens in any browser.)")
    else:
        print("To save it as an image: aftermath receipt --save receipt.png", file=sys.stderr)
    return 0
