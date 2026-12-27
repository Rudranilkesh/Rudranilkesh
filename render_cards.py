"""Render the SVG profile cards, optionally refreshing GitHub's public calendar."""

import argparse
import base64
import calendar
from collections import Counter
from datetime import date, timedelta
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
from random import Random
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
DATA = ROOT / "data" / "contributions.json"
COMMITS = ROOT / "data" / "commits.json"
STATIC = os.environ.get("STATIC") == "1"
DAY = timedelta(days=1)
WIDTH = 840
PAPER = "#f8f7f3"
INK = "#1f2823"
MUTED = "#4c5750"
GREEN = "#27624d"
MINT = "#a8e3c7"
RULE = "#d5dbd3"
LEVELS = ("#e9ece5", "#86c9a5", "#39a476", "#107049", "#033c29")


class ContributionCalendar(HTMLParser):
    def __init__(self):
        super().__init__()
        self.days = {}
        self.tooltips = {}
        self.tooltip_id = None
        self.in_heading = False
        self.heading = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "h2" and attrs.get("id") == "js-contribution-activity-description":
            self.in_heading = True
        if tag == "td" and {"id", "data-date", "data-level"} <= attrs.keys():
            self.days[attrs["id"]] = (attrs["data-date"], int(attrs["data-level"]))
        if tag == "tool-tip" and "for" in attrs:
            self.tooltip_id = attrs["for"]
            self.tooltips[self.tooltip_id] = ""

    def handle_data(self, value):
        if self.in_heading:
            self.heading += value
        if self.tooltip_id is not None:
            self.tooltips[self.tooltip_id] += value

    def handle_endtag(self, tag):
        if tag == "h2":
            self.in_heading = False
        if tag == "tool-tip":
            self.tooltip_id = None

    def counts(self):
        counts = {}
        for cell_id, (day, level) in self.days.items():
            match = re.match(r"\s*(No|[\d,]+) contributions?\b", self.tooltips.get(cell_id, ""))
            if not match:
                raise ValueError(f"Missing contribution count for {day}")
            value = match[1]
            counts[day] = (0 if value == "No" else int(value.replace(",", "")), level)
        return counts


def read_calendar(html):
    parser = ContributionCalendar()
    parser.feed(html)
    counts = parser.counts()
    heading = " ".join(parser.heading.split())
    match = re.fullmatch(r"([\d,]+) contributions? in the last year", heading)
    if not match:
        raise ValueError(f"Missing GitHub's last-year contribution total: {heading!r}")
    total = int(match[1].replace(",", ""))
    if sum(count for count, _ in counts.values()) != total:
        raise ValueError("GitHub's calendar cells do not match its displayed contribution total")
    return {"total": total, "days": [{"date": day, "count": count, "level": level}
                                     for day, (count, level) in sorted(counts.items())]}


def refresh_calendar(username):
    url = f"https://github.com/users/{quote(username, safe='')}/contributions"
    request = Request(url, headers={"Accept-Language": "en-US", "Cache-Control": "no-cache",
                                    "User-Agent": "profile-card-renderer"})
    with urlopen(request, timeout=30) as response:
        return read_calendar(response.read().decode("utf-8"))


def refresh_commits(username, end):
    start = end - 6 * DAY
    query = urlencode({"q": f"author:{username} author-date:{start}..{end} is:public", "per_page": 1})
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "profile-card-renderer"}
    token = os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"https://api.github.com/search/commits?{query}", headers=headers)
    with urlopen(request, timeout=30) as response:
        results = json.load(response)
    if results["incomplete_results"]:
        raise ValueError("GitHub returned an incomplete commit search")
    return {"end": end.isoformat(), "count": results["total_count"]}


def text(x, y, value, size=20, color=INK, bold=False, anchor="start", *, serif=False):
    weight = ' font-weight="700"' if bold else ""
    family = ' class="serif"' if serif else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
            f'text-anchor="{anchor}"{weight}{family}>{escape(str(value))}</text>')


def rect(x, y, w, h, color, radius=0, extra=""):
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" '
            f'fill="{color}" {extra}/>')


def arrow(x, y, color=GREEN):
    return (f'<path d="M{x} {y + 17}l17 -17m-12 0h12v12" fill="none" '
            f'stroke="{color}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>')


def embed(file):
    return base64.b64encode(file.read_bytes()).decode("ascii")


def fonts(body, dark):
    nodes = ElementTree.fromstring(f'<g xmlns:xlink="http://www.w3.org/1999/xlink">{body}</g>')
    fonts_to_subset = [("Card", "400", "Tinos-Regular"), ("Card", "700", "Tinos-Bold")] if dark else [
        ("Studio", "100 900", "Inter"), ("Editorial", "700", "Tinos-Bold")]
    css = []
    with TemporaryDirectory() as temp:
        for family, weight, name in fonts_to_subset:
            if dark:
                elements = [node for node in nodes.iter("text") if node.get("font-weight", "400") == weight]
            else:
                elements = [node for node in nodes.iter("text")
                            if (node.get("class") == "serif") == (family == "Editorial")]
            chars = {ch for node in elements for ch in "".join(node.itertext())}
            if not chars:
                continue
            target = Path(temp) / f"{name}.woff"
            unicodes = ",".join(f"U+{ord(ch):04X}" for ch in sorted(chars))
            # This is the module entry point for pyftsubset on every platform.
            subprocess.run([sys.executable, "-m", "fontTools.subset", str(ASSETS / f"{name}.ttf"),
                            f"--unicodes={unicodes}", "--drop-tables+=Debg", "--flavor=woff",
                            f"--output-file={target}"], check=True)
            css.append(f'@font-face{{font-family:{family};src:url(data:font/woff;base64,{embed(target)}) '
                       f'format("woff");font-weight:{weight};font-display:swap}}')
    return "\n".join(css)


def card(title, body, height, delay, width=WIDTH, *, dark=False, cover=False, motion_css=""):
    motion = ""
    flash = ""
    if not STATIC:
        motion = f"""
          .panel-content {{ animation: entrance .48s cubic-bezier(.18,.75,.25,1) {delay:.2f}s both; }}
          @keyframes entrance {{ from {{ opacity:.18; transform:translateY(8px); }} to {{ opacity:1; transform:translateY(0); }} }}{motion_css}
          @media (prefers-reduced-motion: reduce) {{
            * {{ animation:none !important; }}
            .flash,.motion-only {{ display:none; }}
          }}"""
        if not cover:
            flash_color = "#738bff" if dark else "#5eb98b"
            flash = (f'<g class="flash" opacity="0"><path d="M16 2H{width - 16}" stroke="{flash_color}" '
                     f'stroke-width="2" pathLength="100" stroke-dasharray="16 100">'
                     f'<animate attributeName="stroke-dashoffset" from="16" to="-100" begin="{delay:.2f}s" dur=".72s"/>'
                     f'</path><animate attributeName="opacity" values="0;.9;0" begin="{delay:.2f}s" dur=".72s"/></g>')
    if dark:
        type_css = 'text { font-family:Card,"Times New Roman",serif; }'
        frame = rect(5, 5, width - 7, height - 7, "#141a32", 15)
        frame += rect(2, 2, width - 8, height - 8, "#090d23", 14, 'stroke="#141a32" stroke-width="2"')
    else:
        type_css = 'text { font-family:Studio,Arial,sans-serif; } .serif { font-family:Editorial,Georgia,serif; }'
        frame = rect(1, 1, width - 2, height - 2, "#0d261e" if cover else PAPER, 13, f'stroke="{RULE}"')
    return f'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
     width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">
  <title>{escape(title)}</title>
  <style>
    {fonts(body, dark)}
    {type_css}{motion}
  </style>
  {frame}
  <g class="panel-content">{body}</g>
{flash}
</svg>
'''


def hero(portrait):
    motion = """
          .write { animation: reveal .78s cubic-bezier(.22,.6,.26,1) .12s backwards; }
          .intro { animation: reveal .82s ease-out .54s backwards; }
          .photo { transform-origin:702px 167px; animation: develop .65s ease-out .48s backwards; }
          .comet { animation: trace 1.35s cubic-bezier(.27,.56,.41,1) .12s both; }
          .twinkle { transform-box:fill-box; transform-origin:center;
                     animation: glint 4.8s ease-in-out var(--start) infinite both; }
          @keyframes reveal { from { clip-path:inset(0 100% 0 0); } to { clip-path:inset(0); } }
          @keyframes develop { from { opacity:0; transform:scale(.88) rotate(-7deg); } }
          @keyframes trace {
            0% { opacity:0; transform:translateX(0); }
            14%,74% { opacity:1; }
            100% { opacity:0; transform:translateX(765px); }
          }
          @keyframes glint {
            0%,29%,100% { opacity:0; transform:scale(.2) rotate(-35deg); }
            11% { opacity:1; transform:scale(1.1) rotate(0); }
            20% { opacity:.65; transform:scale(.7) rotate(22deg); }
          }"""
    body = '''<defs>
      <linearGradient id="field" x1="0" y1="0" x2="0.65" y2="1">
        <stop stop-color="#081511"/><stop offset="1" stop-color="#245e46"/>
      </linearGradient>
      <pattern id="grain" width="13" height="13" patternUnits="userSpaceOnUse">
        <circle cx="3" cy="3" r=".8" fill="#a8e3c7" opacity=".25"/>
      </pattern>
    </defs>
    <rect x="2" y="2" width="836" height="276" rx="12" fill="url(#field)"/>
    <rect x="586" y="25" width="218" height="229" fill="url(#grain)"/>
    <path d="M36 63H804" stroke="#a8e3c7" stroke-opacity=".28"/>
    <circle cx="42" cy="38" r="4" fill="#a8e3c7"/>'''
    body += '<g class="photo">'
    if portrait.is_file():
        shadow = rect(625, 83, 171, 172, "#081511", 3, 'opacity=".34"')
        body += (f'<g transform="rotate(4 707 167)">{shadow}{rect(618, 76, 171, 172, PAPER, 2)}'
                 f'<image x="626" y="84" width="155" height="146" preserveAspectRatio="xMidYMid slice" '
                 f'xlink:href="data:image/jpeg;base64,{embed(portrait)}"/>'
                 '<path d="M676 67l57-3 2 17-59 4Z" fill="#e6d9b1" opacity=".88"/></g>')
    else:
        body += text(704, 189, "RK", 75, MINT, True, "middle", serif=True)
    body += '</g>' + text(55, 43, "BACKEND DEVELOPER · WEST BENGAL, INDIA", 13, "#e0f1e8", True)
    body += '<g class="write">'
    body += '<text x="34" y="143" font-size="72" class="serif" font-weight="700" fill="#f8f7f3">Rudranil <tspan fill="#a8e3c7">Kesh</tspan></text>'
    body += '</g><g class="intro">'
    body += text(38, 185, "I build web apps, APIs and AI tools", 23, "#e0f1e8")
    body += text(38, 214, "that help people get everyday work done.", 23, "#e0f1e8")
    body += text(38, 252, "Visit portfolio", 16, MINT, True) + arrow(167, 236, MINT)
    body += '</g>'
    if not STATIC:
        body += '''<defs>
          <linearGradient id="trail">
            <stop stop-color="#a8e3c7" stop-opacity="0"/><stop offset="1" stop-color="#edfff6"/>
          </linearGradient>
          <radialGradient id="aura">
            <stop stop-color="#bfffe0" stop-opacity=".75"/><stop offset="1" stop-color="#8dffbd" stop-opacity="0"/>
          </radialGradient>
          <path id="spark" d="M0-11Q1-1 9 0Q1 1 0 11Q-1 1-9 0Q-1-1 0-11Z"/>
        </defs>
        <g class="motion-only" fill="#e0ffea">
          <g class="comet">
            <rect x="-94" y="62" width="130" height="2" fill="url(#trail)"/>
            <circle cx="36" cy="63" r="22" fill="url(#aura)"/>
            <use x="36" y="63" xlink:href="#spark"/>
          </g>'''
        for x, y, scale, start in ((506, 102, 1.1, .40), (526, 84, .55, .62), (602, 134, .82, .82),
                                   (770, 48, .72, 1.02), (789, 232, 1.25, 1.27), (808, 213, .52, 1.5)):
            body += (f'<g transform="translate({x} {y}) scale({scale})">'
                     f'<g class="twinkle" style="--start:{start}s"><circle r="17" fill="url(#aura)"/>'
                     '<use xlink:href="#spark"/></g></g>')
        body += '</g>'
    return card("Rudranil Kesh, backend developer", body, 280, .03, cover=True, motion_css=motion)


def tile(title, detail, symbol, delay):
    body = rect(16, 18, 38, 38, LEVELS[0], 8)
    body += text(35, 43, symbol, 17, GREEN, True, "middle")
    body += text(66, 33, title, 21, INK, True) + text(66, 54, detail, 14, MUTED)
    body += arrow(232, 26)
    return card(title, body, 74, delay, 273)


def skills():
    technologies = (("java", "Java"), ("javascript", "JavaScript"), ("typescript", "TypeScript"),
                    ("react", "React"), ("nodejs", "Node.js"), ("express", "Express"),
                    ("mongodb", "MongoDB"), ("postgresql", "PostgreSQL"))
    motion = """
          .reel { animation: scroll 33s linear 2.5s infinite; }
          .skill { animation: entrance .45s ease-out var(--start) backwards; }
          @keyframes scroll { to { transform:translateX(-800px); } }"""
    body = '''<defs>
      <clipPath id="window"><rect x="20" y="5" width="800" height="88"/></clipPath>
      <linearGradient id="edge">
        <stop stop-color="#f8f7f3"/><stop offset=".012" stop-color="#f8f7f3" stop-opacity="0"/>
        <stop offset=".988" stop-color="#f8f7f3" stop-opacity="0"/><stop offset="1" stop-color="#f8f7f3"/>
      </linearGradient>
    </defs>
    <g clip-path="url(#window)"><g class="reel"><g id="tools">'''
    for index, (icon, label) in enumerate(technologies):
        x = 70 + index * 100
        logo = embed(ASSETS / "skills" / f"{icon}.svg")
        body += (f'<g class="skill" style="--start:{.63 + index * .08:.2f}s">'
                 f'<image x="{x - 18}" y="16" width="36" height="36" '
                 f'xlink:href="data:image/svg+xml;base64,{logo}"/>')
        body += text(x, 76, label, 14, INK, True, "middle") + '</g>'
    body += '</g>'
    if not STATIC:
        body += '<use class="motion-only" xlink:href="#tools" x="800"/>'
    body += '</g></g>' + rect(20, 7, 800, 80, "url(#edge)")
    return card("Skills: " + ", ".join(label for _, label in technologies), body, 94, .55, motion_css=motion)


def commit_sun(snapshot):
    count = snapshot["count"]
    if type(count) is not int or count < 0:
        raise ValueError("Commit count must be a non-negative integer")
    end = date.fromisoformat(snapshot["end"])
    start = end - 6 * DAY
    heat = min(count / 10, 1)
    glow = .52 + heat * .48
    delay = 1.56
    pulse = 6.8 - heat * 3.6
    motion = f"""
          .solar-glow {{ animation: solar-pulse {pulse:.2f}s ease-in-out {delay + .55:.2f}s infinite; }}
          .solar-orbit {{ transform-origin:0px 0px; animation: solar-orbit {pulse * 2.5:.2f}s linear {delay + .55:.2f}s infinite; }}
          .solar-surface {{ animation: solar-drift {pulse * 3.5:.2f}s ease-in-out {delay + .55:.2f}s infinite; }}
          @keyframes solar-pulse {{ 50% {{ opacity:{max(.14, glow - .33):.2f}; }} }}
          @keyframes solar-orbit {{ to {{ transform:rotate(360deg); }} }}
          @keyframes solar-drift {{ 50% {{ transform:translate(12px,-4px); }} }}"""
    body = f'''<defs>
      <radialGradient id="nebula" cx="72%" cy="49%" r="62%">
        <stop stop-color="#25245a"/><stop offset="1" stop-color="#090d23" stop-opacity="0"/>
      </radialGradient>
      <radialGradient id="corona">
        <stop offset=".42" stop-color="#fff3bd" stop-opacity=".72"/>
        <stop offset=".53" stop-color="#ffb342" stop-opacity=".73"/>
        <stop offset=".73" stop-color="#fc6018" stop-opacity=".28"/>
        <stop offset="1" stop-color="#ec481e" stop-opacity="0"/>
      </radialGradient>
      <radialGradient id="photosphere" cx="35%" cy="29%" r="76%">
        <stop stop-color="#fff7cb"/><stop offset=".30" stop-color="#ffdb70"/>
        <stop offset=".64" stop-color="#f9a035"/><stop offset=".86" stop-color="#c4441d"/>
        <stop offset="1" stop-color="#631944"/>
      </radialGradient>
      <radialGradient id="surface-light" cx="30%" cy="25%" r="80%">
        <stop stop-color="#fff8d0" stop-opacity=".80"/><stop offset=".75" stop-color="#ffb13d" stop-opacity="0"/>
      </radialGradient>
      <linearGradient id="orbit-line"><stop stop-color="#7d86f6" stop-opacity=".26"/>
        <stop offset=".72" stop-color="#ffd797" stop-opacity=".66"/>
        <stop offset="1" stop-color="#6d70e0" stop-opacity=".1"/>
      </linearGradient>
      <clipPath id="solar-disk"><circle cx="616" cy="151" r="85"/></clipPath>
    </defs>
    {rect(4, 4, 828, 294, 'url(#nebula)', 12)}'''

    stars = Random(19)
    for _ in range(85):
        x, y = stars.randint(398, 814), stars.randint(21, 280)
        body += (f'<circle cx="{x}" cy="{y}" r="{stars.uniform(.35, 1.25):.2f}" '
                 f'fill="#aabaff" opacity="{stars.uniform(.18, .56):.2f}"/>')

    body += f'''<circle class="solar-glow" cx="616" cy="151" r="{151 + 21 * heat:.2f}" fill="url(#corona)" opacity="{glow:.2f}"/>
      <ellipse cx="616" cy="151" rx="163" ry="63" transform="rotate(23 616 151)"
        fill="none" stroke="#8394ee" stroke-opacity=".21" stroke-dasharray="2 6"/>
      <g transform="translate(616 151) rotate(-23) scale(1 .37)">
        <circle r="151" fill="none" stroke="url(#orbit-line)" stroke-width="1.6"/>
        <g class="solar-orbit"><g transform="translate(151 0) scale(1 2.7)">
          <circle r="8.5" fill="#af9aff" opacity=".28"/><circle r="3.6" fill="#ece4ff"/>
        </g></g>
      </g>
      <circle cx="616" cy="151" r="85" fill="url(#photosphere)"/>
      <g clip-path="url(#solar-disk)">
        <g class="solar-surface">'''
    texture = Random(35)
    for _ in range(74):
        x, y = texture.randint(522, 697), texture.randint(62, 238)
        w = texture.randint(5, 26)
        tone = texture.choice(("#ffefb2", "#f06021", "#9f2e29", "#febd52"))
        body += (f'<path d="M{x} {y}q{w / 2:.1f} {texture.randint(-7, 8)} {w} -3" fill="none" '
                 f'stroke="{tone}" stroke-width="{texture.uniform(.5, 3.0):.2f}" '
                 f'stroke-opacity="{texture.uniform(.20, .53):.2f}" stroke-linecap="round"/>')
    body += '''</g><circle cx="616" cy="151" r="85" fill="url(#surface-light)"/></g>
      <circle cx="616" cy="151" r="85" fill="none" stroke="#ffe19c" stroke-opacity=".37"/>
      <path d="M477 183c16 26 102 16 180-18 75-33 123-76 99-97" fill="none"
        stroke="url(#orbit-line)" stroke-width="1.3"/>
      <path d="M744 54h18m-9-9v18" stroke="#bbc6ff" stroke-linecap="round" opacity=".66"/>'''

    date_range = f"{start:%b} {start.day} – {end:%b} {end.day}, {end.year}"
    body += text(33, 45, "GITHUB ACTIVITY", 15, "#b9c4ff", True)
    body += text(29, 97, "Commit Sun", 53, "#fffdf6", True)
    body += text(33, 127, "More commits, brighter glow, faster pulse.", 19, "#c7d0fa")
    body += '<path d="M34 148h332" stroke="#485382" stroke-opacity=".72"/>'
    body += text(33, 199, f"{count:,}", 45, "#ffdb83", True)
    body += text(34, 223, "Public commits in 7 days", 18, "#fffdf6", True)
    body += text(34, 248, date_range, 16, "#b9c4ff")
    body += text(34, 278, "Browse commits", 17, "#ffdb83", True) + arrow(169, 263, "#ffdb83")
    return card(f"Commit Sun. {count:,} public commits from {date_range}.", body, 306, delay,
                dark=True, motion_css=motion)


def repo(title, description, tools, preview, delay):
    body = (f'<defs><clipPath id="preview">{rect(16, 15, 174, 106, PAPER, 8)}</clipPath></defs>'
            f'<image x="16" y="15" width="174" height="106" clip-path="url(#preview)" '
            f'preserveAspectRatio="xMidYMid slice" xlink:href="data:image/jpeg;base64,{embed(preview)}"/>')
    body += rect(16, 15, 174, 106, "none", 8, f'stroke="{RULE}"')
    body += text(212, 43, title, 26, INK, True)
    body += text(213, 69, description[0], 17, MUTED) + text(213, 91, description[1], 17, MUTED)
    body += text(213, 115, tools, 14, GREEN, True)
    body += arrow(790, 27)
    return card(title, body, 137, delay)


def monthly(days):
    motion = """
          .month { transform-box:fill-box; transform-origin:center bottom;
                   animation: rise .55s cubic-bezier(.2,.8,.3,1.2) var(--start) backwards; }
          @keyframes rise { from { transform:scaleY(.04); } }"""
    months = Counter()
    for day, count, _ in days:
        months[(day.year, day.month)] += count
    active = sum(count > 0 for _, count, _ in days)
    busiest, peak, _ = max(days, key=lambda row: row[1])
    streak = 0
    # A zero-count day still in progress does not break yesterday's streak.
    trailing = days if days[-1][1] else days[:-1]
    for _, count, _ in reversed(trailing):
        if not count:
            break
        streak += 1

    body = text(28, 44, "Monthly contributions", 34, INK, True, serif=True)
    body += text(810, 43, "LAST YEAR", 14, GREEN, True, "end")
    peak_label = f"{busiest:%b} {busiest.day} · {peak}" if peak else "—"
    streak_label = f"{streak} {'day' if streak == 1 else 'days'}"
    for x, value, label in ((28, streak_label, "Current streak"), (293, active, "Active days"),
                            (558, peak_label, "Busiest day")):
        body += rect(x, 61, 253, 58, LEVELS[0], 8)
        body += text(x + 13, 88, value, 24, GREEN, True) + text(x + 13, 107, label, 15, MUTED)
    baseline = 263
    body += f'<path d="M28 {baseline}h783" stroke="{RULE}"/>'
    step = 783 / len(months)
    maximum = max(1, *months.values())
    bars = labels = ""
    for i, ((_, month), count) in enumerate(months.items()):
        x = round(28 + step * (i + .5), 1)
        h = max(2, round(109 * count / maximum))
        bars += rect(x - 15, baseline - h, 30, h, LEVELS[4] if count == maximum else LEVELS[2], 4,
                     f'class="month" style="--start:{2.16 + .07 * i:.2f}s"')
        labels += text(x, baseline - h - 7, count, 15, INK, True, "middle")
        labels += text(x, 285, calendar.month_abbr[month], 14, MUTED, False, "middle")
    return card("Monthly GitHub contributions, streak, active days and busiest day",
                body + bars + labels, 308, 1.96, motion_css=motion)


def heatmap(days):
    motion = """
          .day { transform-box:fill-box; transform-origin:center;
                 animation: pop .46s ease-out var(--start) backwards; }
          .active { animation: pop .46s ease-out var(--start) backwards,
                     ripple 9s ease-in-out calc(var(--start) + 5s) infinite; }
          @keyframes pop {
            0% { opacity:.16; transform:scale(.25); }
            65% { opacity:1; transform:scale(1.23); }
            100% { transform:scale(1); }
          }
          @keyframes ripple {
            0%,6%,100% { transform:scale(1); }
            2.5% { transform:scale(1.20); }
          }"""
    first = days[0][0]
    start = first - ((first.weekday() + 1) % 7) * DAY
    end = days[-1][0]
    body = text(27, 43, "Contribution calendar", 34, INK, True, serif=True)
    body += text(810, 42, f"{sum(count for _, count, _ in days):,} CONTRIBUTIONS", 15, GREEN, True, "end")
    for row, label in ((1, "Mon"), (3, "Wed"), (5, "Fri")):
        body += text(28, 91 + row * 14, label, 13, MUTED)
    last_month_column = -4
    for day, _, level in days:
        column, row = divmod((day - start).days, 7)
        x = 66 + column * 14
        classes = "day active" if level else "day"
        delay = 1.93 + column * .036 + row * .014
        body += rect(x, 80 + row * 14, 11, 11, LEVELS[level], 2,
                     f'class="{classes}" style="--start:{delay:.3f}s"')
        if (day.day == 1 or (day == first and day.day <= 7)) and column - last_month_column >= 3 and column <= 51:
            body += text(x, 71, day.strftime("%b"), 14, MUTED)
            last_month_column = column
    body += text(28, 204, f"{first:%d %b %Y} – {end:%d %b %Y}", 15, MUTED)
    body += text(672, 204, "Less", 14, MUTED) + text(815, 204, "More", 14, MUTED, False, "end")
    for i, color in enumerate(LEVELS):
        body += rect(706 + i * 14, 193, 11, 11, color, 2)
    return card("GitHub contribution calendar for the last year", body, 226, 1.78, motion_css=motion)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--refresh", metavar="USERNAME", help="Download the public GitHub calendar")
    sources.add_argument("--calendar-html", type=Path, help="Import a saved public GitHub calendar")
    parser.add_argument("--output", type=Path, default=ROOT / "cards")
    parser.add_argument("--portrait", type=Path, default=ASSETS / "portrait.jpg")
    args = parser.parse_args()

    if args.refresh:
        snapshot = refresh_calendar(args.refresh)
    elif args.calendar_html:
        snapshot = read_calendar(args.calendar_html.read_text(encoding="utf-8"))
    else:
        snapshot = json.loads(DATA.read_text(encoding="utf-8"))
    days = [(date.fromisoformat(item["date"]), item["count"], item["level"]) for item in snapshot["days"]]
    # GitHub's rolling calendar starts on a Sunday, so the number of visible days varies.
    if not 365 <= len(days) <= 373 or any((day - days[0][0]).days != i or count < 0 or not 0 <= level <= 4
                                          for i, (day, count, level) in enumerate(days)):
        raise ValueError("Expected a full year of consecutive GitHub calendar dates")
    total = sum(count for _, count, _ in days)
    if snapshot.get("total", total) != total:
        raise ValueError("Saved calendar days do not add up to GitHub's total")
    commits = (refresh_commits(args.refresh, days[-1][0]) if args.refresh
               else json.loads(COMMITS.read_text(encoding="utf-8")))

    cards = {
        "hero": hero(args.portrait),
        "portfolio-link": tile("Portfolio", "Work and experience", "RK", .29),
        "repos": tile("GitHub", "Browse repositories", "<>", .37),
        "linkedin": tile("LinkedIn", "Connect with me", "in", .45),
        "skills": skills(),
        "agentra": repo("Agentra", ("Build AI agents, follow their web research,", "and download reports with sources."),
                        "React · Node.js · MongoDB · Vercel AI SDK", ASSETS / "agentra.jpg", .70),
        "socialsync-ai": repo("SocialSync AI", ("Create captions and visuals, schedule posts,", "and track them through publication."),
                              "React · Express · MongoDB · Gemini", ASSETS / "socialsync.jpg", .86),
        "url_shortner": repo("URL Shortener", ("Create short links with custom slugs and see", "how often people click them."),
                             "React · Node.js · Express · MongoDB", ASSETS / "url-shortener.jpg", 1.07),
        "portfolio": repo("Personal Portfolio", ("Explore my selected work, experience,", "résumé and project demos."),
                          "React · Vite", ASSETS / "portfolio.jpg", 1.28),
        "commit-sun": commit_sun(commits),
        "contributions": heatmap(days),
        "monthly": monthly(days),
    }
    args.output.mkdir(parents=True, exist_ok=True)
    for name, svg in cards.items():
        (args.output / f"{name}.svg").write_text(svg, encoding="utf-8", newline="\n")
    if args.refresh or args.calendar_html:
        DATA.parent.mkdir(exist_ok=True)
        rows = ",\n".join(f"    {json.dumps(row)}" for row in snapshot["days"])
        DATA.write_text(f'{{\n  "total": {total},\n  "days": [\n{rows}\n  ]\n}}\n', encoding="utf-8", newline="\n")
    if args.refresh:
        COMMITS.write_text(json.dumps(commits, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
