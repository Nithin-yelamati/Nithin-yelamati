#!/usr/bin/env python3
"""Animated GitHub profile README renderer.

Writes every card into profile/cards/ and regenerates README.md.

  python profile/render.py            # live data (needs GITHUB_TOKEN), falls back to sample data
  STATIC=1 python profile/render.py   # render the final frame only (no animation)

Every card is a self-contained SVG that works inside GitHub's image sandbox:
no JavaScript, only an inline <style> with CSS keyframes plus SMIL, fonts subset
and embedded as base64 WOFF, layout measured from the font's hmtx table.
"""
from __future__ import annotations

import base64
import colorsys
import datetime as dt
import io
import json
import math
import os
import random
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

from fontTools import subset as ft_subset
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
CARDS = ROOT / "cards"
FONTS = ROOT / "fonts"
STATIC = os.environ.get("STATIC") == "1"
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LOGIN = CFG["login"]
TODAY = dt.date.today()

# ---------------------------------------------------------------- palette
BG, BORDER, TXT, MUTED = "#0F1012", "#26292E", "#F3EEE6", "#A29C94"
TAN, BUT, SAGE, BLUSH = "#FF8A3D", "#FFD45C", "#8FD694", "#FF9EB1"
HEAT = ["#1C1E22", "#2E4429", "#4C7A38", "#8FD694", "#FFD45C", "#FF8A3D"]
INK = "#16171A"  # dark text on solid cards
W, HALF = 1280, 630


def log(*a):
    print("[render]", *a, file=sys.stderr)


def esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def f(v, nd=2) -> str:
    """Compact number formatting for SVG attributes."""
    s = f"{v:.{nd}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def hex_rgb(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgb_hex(r, g, b):
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(round(x)))) for x in (r, g, b))


def mix(a, b, t):
    ra, rb = hex_rgb(a), hex_rgb(b)
    return rgb_hex(*[ra[i] + (rb[i] - ra[i]) * t for i in range(3)])


def lum(h):
    r, g, b = [x / 255 for x in hex_rgb(h)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def heat(n, mx):
    if n <= 0:
        return HEAT[0]
    if mx <= 0:
        return HEAT[1]
    q = n / mx
    return HEAT[1 if q < .15 else 2 if q < .35 else 3 if q < .6 else 4 if q < .85 else 5]


def fmt_num(n):
    n = int(n)
    if n >= 10000:
        return f"{n / 1000:.1f}k".replace(".0k", "k")
    return f"{n:,}"


# ---------------------------------------------------------------- network
def http_get(url, headers=None, data=None, timeout=25):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "profile-cards", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- fonts
FONT_SPECS = {
    # key: (fontsource package, weight, local fallback, css family)
    "b5": ("bricolage-grotesque", 500, "BricolageGrotesque-Regular.ttf", "BG5"),
    "b7": ("bricolage-grotesque", 700, "BricolageGrotesque-Bold.ttf", "BG7"),
    "b8": ("bricolage-grotesque", 800, "BricolageGrotesque-Bold.ttf", "BG8"),
    "m": ("fragment-mono", 400, "DMMono-Regular.ttf", "FM"),
}


class Font:
    def __init__(self, key):
        pkg, wt, fallback, fam = FONT_SPECS[key]
        self.key, self.family = key, fam
        cached = FONTS / f"{pkg}-latin-{wt}-normal.woff"
        if not cached.exists():
            url = f"https://cdn.jsdelivr.net/npm/@fontsource/{pkg}@5/files/{pkg}-latin-{wt}-normal.woff"
            try:
                cached.write_bytes(http_get(url))
                log("downloaded font", cached.name)
            except Exception as e:  # offline: use the bundled fallback
                log(f"font download failed ({e.__class__.__name__}); using {fallback}")
                cached = FONTS / fallback
        self.path = cached
        self.tt = TTFont(str(cached))
        self.cmap = self.tt.getBestCmap()
        self.hmtx = self.tt["hmtx"].metrics
        self.upm = self.tt["head"].unitsPerEm
        self.notdef = self.hmtx[".notdef"][0] if ".notdef" in self.hmtx else self.upm // 2

    def adv(self, ch):
        g = self.cmap.get(ord(ch))
        return self.hmtx[g][0] if g in self.hmtx else self.notdef

    def width(self, text, size, ls=0.0):
        text = str(text)
        return sum(self.adv(c) for c in text) * size / self.upm + ls * max(0, len(text) - 1)

    def subset_b64(self, chars):
        opts = ft_subset.Options()
        opts.flavor = "woff"
        opts.hinting = False
        opts.desubroutinize = True
        opts.layout_features = ["kern"]
        opts.name_IDs = []
        opts.notdef_outline = True
        tt = TTFont(str(self.path))
        sub = ft_subset.Subsetter(opts)
        sub.populate(text="".join(sorted(set(chars) | {" "})))
        sub.subset(tt)
        buf = io.BytesIO()
        tt.flavor = "woff"
        tt.save(buf)
        return base64.b64encode(buf.getvalue()).decode()


FONT = {k: Font(k) for k in FONT_SPECS}


def tw(text, size, font="b7", ls=0.0):
    return FONT[font].width(text, size, ls)


# ---------------------------------------------------------------- icons
ICONS_PATH = ROOT / "icons.json"
ICONS = json.loads(ICONS_PATH.read_text(encoding="utf-8"))


def ensure_icons():
    """Fill missing simple-icons path data (cached back into icons.json)."""
    changed = False
    online = True
    for key, ic in ICONS.items():
        if ic.get("path") or not ic.get("slugs") or not online:
            continue
        for slug in ic["slugs"]:
            got = None
            for ver in ("latest", "13", "11", "9"):
                try:
                    svg = http_get(f"https://cdn.jsdelivr.net/npm/simple-icons@{ver}/icons/{slug}.svg", timeout=12).decode()
                    m = re.search(r'<path d="([^"]+)"', svg)
                    if m:
                        got = m.group(1)
                        break
                except urllib.error.HTTPError:
                    continue
                except Exception as e:
                    log(f"icons offline ({e.__class__.__name__}); using monograms")
                    online = False
                    break
            if got or not online:
                if got:
                    ic["path"], changed = got, True
                break
    if changed:
        ICONS_PATH.write_text(json.dumps(ICONS, indent=2) + "\n", encoding="utf-8")
        log("icons.json updated")


def brand(key, on="light"):
    """Brand colour adjusted for contrast on a light (cream) or dark surface."""
    h = "#" + ICONS.get(key, {}).get("hex", "FF8A3D")
    if on == "light" and lum(h) > .62:
        return mix(h, "#000000", .38)
    if on == "dark" and lum(h) < .18:
        return TXT
    if on == "dark" and lum(h) < .34:
        return mix(h, "#ffffff", .38)
    return h


# ---------------------------------------------------------------- SVG card builder
class Card:
    def __init__(self, name, w, h, title=None, sample=False, frame=True):
        self.name, self.w, self.h = name, w, h
        self.body, self.defs, self.css = [], [], []
        self.used = defaultdict(set)
        self.sample, self.frame, self.title = sample, frame, title
        self._id = 0

    def uid(self, p="i"):
        self._id += 1
        return f"{p}{self._id}"

    def add(self, *parts):
        self.body.extend(parts)

    def text(self, x, y, s, font="b7", size=16, fill=TXT, anchor="start", ls=0, extra="", cls=""):
        s = str(s)
        self.used[font].update(s)
        a = f' text-anchor="{anchor}"' if anchor != "start" else ""
        l = f' letter-spacing="{f(ls)}"' if ls else ""
        c = f' class="{cls}"' if cls else ""
        return (f'<text x="{f(x)}" y="{f(y)}" font-family="{FONT_SPECS[font][3]}" font-size="{f(size)}" '
                f'fill="{fill}"{a}{l}{c}{extra}>{esc(s)}</text>')

    def icon(self, key, cx, cy, size, color=None, on="light", extra=""):
        ic = ICONS.get(key, {})
        col = color or brand(key, on)
        if ic.get("path"):
            s = size / 24
            return (f'<g transform="translate({f(cx - size / 2)} {f(cy - size / 2)}) scale({f(s, 4)})"{extra}>'
                    f'<path d="{ic["path"]}" fill="{col}"/></g>')
        mono = ic.get("mono") or (ic.get("title", key)[:2])
        fs = min(size * .6, size * .92 / max(.01, tw(mono, 1, "b8")))
        return f'<g{extra}>' + self.text(cx, cy + fs * .36, mono, "b8", fs, col, "middle") + "</g>"

    def svg(self):
        tail = []
        if self.sample:
            lbl = "SAMPLE DATA"
            wd = tw(lbl, 10, "m", 1.2) + 18
            tail.append(f'<g opacity=".9"><rect x="{f(self.w - wd - 16)}" y="14" width="{f(wd)}" height="20" rx="10" '
                        f'fill="{BG}" stroke="{BLUSH}" stroke-width="1.2"/>'
                        + self.text(self.w - 16 - wd / 2, 27.5, lbl, "m", 10, BLUSH, "middle", 1.2) + "</g>")
        fonts = []
        for k, chars in self.used.items():
            if chars:
                fonts.append(f"@font-face{{font-family:{FONT_SPECS[k][3]};"
                             f"src:url(data:font/woff;base64,{FONT[k].subset_b64(chars)}) format('woff');}}")
        css = "\n".join(fonts + self.css)
        css += "\n@media (prefers-reduced-motion: reduce){*{animation:none!important;transition:none!important}}"
        if STATIC:
            css += "\n*{animation:none!important}"
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
               f'width="{self.w}" height="{self.h}" viewBox="0 0 {self.w} {self.h}" role="img" '
               f'aria-label="{esc(self.title or self.name)}">',
               f"<title>{esc(self.title or self.name)}</title>",
               f"<style>\n{css}\n</style>"]
        if self.defs:
            out.append("<defs>" + "".join(self.defs) + "</defs>")
        if self.frame:
            out.append(f'<rect x="1" y="1" width="{self.w - 2}" height="{self.h - 2}" rx="18" fill="{BG}" stroke="{BORDER}" stroke-width="2"/>')
        out.extend(self.body)
        out.extend(tail)
        out.append("</svg>")
        return "\n".join(out)

    def save(self):
        CARDS.mkdir(parents=True, exist_ok=True)
        p = CARDS / f"{self.name}.svg"
        p.write_text(self.svg(), encoding="utf-8")
        log(f"wrote {p.relative_to(REPO)} ({p.stat().st_size // 1024} KB)")
        return p


def smil(s):
    return "" if STATIC else s


def card_title(c, x, y, label, accent=TAN, sub=None):
    """Small mono kicker + bold title used at the top of most cards."""
    parts = [f'<rect x="{x}" y="{y - 13}" width="8" height="8" rx="2" fill="{accent}"/>',
             c.text(x + 16, y - 5, label.upper(), "m", 13, MUTED, ls=2)]
    if sub:
        parts.append(c.text(c.w - 28, y - 5, sub, "m", 12, MUTED, "end", 1))
    return "".join(parts)


# ---------------------------------------------------------------- data
GQL = """
query($login:String!){
  user(login:$login){
    name login avatarUrl createdAt
    followers{totalCount}
    pullRequests{totalCount}
    issues{totalCount}
    repositoriesContributedTo(first:1, contributionTypes:[COMMIT,PULL_REQUEST,ISSUE,REPOSITORY]){totalCount}
    repositories(first:100, ownerAffiliations:OWNER, isFork:false, orderBy:{field:STARGAZERS,direction:DESC}){
      totalCount
      nodes{ name stargazerCount
        languages(first:10, orderBy:{field:SIZE,direction:DESC}){ edges{ size node{ name color } } } }
    }
    contributionsCollection{
      totalCommitContributions restrictedContributionsCount
      contributionCalendar{ totalContributions weeks{ contributionDays{ date contributionCount } } }
    }
  }
}"""

GQL_YEAR = """
query($login:String!,$from:DateTime!,$to:DateTime!){
  user(login:$login){ contributionsCollection(from:$from,to:$to){
    contributionCalendar{ weeks{ contributionDays{ date contributionCount } } } } }
}"""


def gql(query, **variables):
    body = json.dumps({"query": query, "variables": variables}).encode()
    raw = http_get("https://api.github.com/graphql", {"Authorization": f"bearer {TOKEN}",
                                                      "Content-Type": "application/json"}, body)
    j = json.loads(raw)
    if j.get("errors"):
        raise RuntimeError(j["errors"][0].get("message"))
    return j["data"]


def streaks(days):
    """days: sorted list of (date, count). Returns current/longest streak info."""
    longest = (0, None, None)
    run, start = 0, None
    for d, n in days:
        if n > 0:
            if run == 0:
                start = d
            run += 1
            if run > longest[0]:
                longest = (run, start, d)
        else:
            run = 0
    # current: today may still be empty
    cur, end, i = 0, None, len(days) - 1
    if i >= 0 and days[i][1] == 0 and days[i][0] == TODAY:
        i -= 1
    while i >= 0 and days[i][1] > 0:
        cur += 1
        end = end or days[i][0]
        start = days[i][0]
        i -= 1
    return {"current": cur, "cur_start": start if cur else None, "cur_end": end,
            "longest": longest[0], "long_start": longest[1], "long_end": longest[2]}


def sample_data():
    rnd = random.Random(42)
    start = TODAY - dt.timedelta(days=(TODAY.weekday() + 1) % 7 + 52 * 7)
    all_days = []
    d0 = dt.date(2023, 1, 8)
    d = d0
    while d <= TODAY:
        base = .55 if d.weekday() < 5 else .3
        burst = 1 + (2 if (d.toordinal() // 23) % 4 == 0 else 0)
        n = 0 if rnd.random() > base else int(rnd.random() ** 2 * 9 * burst) + 1
        all_days.append((d, n))
        d += dt.timedelta(days=1)
    # a tidy recent streak so the streak card has something to show
    for k in range(12):
        dd = TODAY - dt.timedelta(days=k)
        idx = (dd - d0).days
        all_days[idx] = (dd, max(1, all_days[idx][1]))
    weeks = []
    d = start
    while d <= TODAY:
        week = []
        for _ in range(7):
            if d <= TODAY:
                week.append((d, all_days[(d - d0).days][1]))
            d += dt.timedelta(days=1)
        weeks.append(week)
    year_total = sum(n for w in weeks for _, n in w)
    return {
        "sample": True, "name": CFG["name"], "login": LOGIN, "followers": 18, "stars": 24, "repos": 11,
        "contributed_to": 3, "commits": 412, "prs": 21, "issues": 9, "year_total": year_total,
        "total_all": sum(n for _, n in all_days), "created": d0, "first_day": d0,
        "languages": [("Python", 61, "#3572A5"), ("HTML", 14, "#E34C26"), ("JavaScript", 11, "#F1E05A"),
                      ("CSS", 8, "#563D7C"), ("TypeScript", 4, "#3178C6"), ("Jupyter Notebook", 2, "#DA5B0B")],
        "weeks": weeks, "days": all_days,
        "achievements": [("Pull Shark", 2), ("Quickdraw", 1), ("YOLO", 1), ("Pair Extraordinaire", 1), ("Starstruck", 1)],
        "avatar_url": None,
    }


def live_data():
    u = gql(GQL, login=LOGIN)["user"]
    created = dt.date.fromisoformat(u["createdAt"][:10])
    weeks = [[(dt.date.fromisoformat(x["date"]), x["contributionCount"]) for x in w["contributionDays"]]
             for w in u["contributionsCollection"]["contributionCalendar"]["weeks"]]
    weeks = [[(d, n) for d, n in w if d <= TODAY] for w in weeks]
    weeks = [w for w in weeks if w][-53:]
    # all-time calendar for streaks
    days = {}
    for y in range(created.year, TODAY.year + 1):
        fr = dt.datetime(y, 1, 1).isoformat() + "Z"
        to = dt.datetime(y, 12, 31, 23, 59, 59).isoformat() + "Z"
        try:
            cc = gql(GQL_YEAR, login=LOGIN, **{"from": fr, "to": to})["user"]["contributionsCollection"]
            for w in cc["contributionCalendar"]["weeks"]:
                for x in w["contributionDays"]:
                    dd = dt.date.fromisoformat(x["date"])
                    if created <= dd <= TODAY:
                        days[dd] = x["contributionCount"]
        except Exception as e:
            log("year query failed", y, e)
    for w in weeks:
        for d, n in w:
            days[d] = n
    all_days = sorted(days.items())
    langs = defaultdict(lambda: [0, "#A29C94"])
    stars = 0
    for r in u["repositories"]["nodes"]:
        stars += r["stargazerCount"]
        for e in r["languages"]["edges"]:
            langs[e["node"]["name"]][0] += e["size"]
            langs[e["node"]["name"]][1] = e["node"]["color"] or "#A29C94"
    tot = sum(v[0] for v in langs.values()) or 1
    lang_list = sorted(((k, v[0] * 100 / tot, v[1]) for k, v in langs.items()), key=lambda x: -x[1])
    first = next((d for d, n in all_days if n > 0), created)
    cc = u["contributionsCollection"]
    return {
        "sample": False, "name": u["name"] or CFG["name"], "login": u["login"],
        "followers": u["followers"]["totalCount"], "stars": stars, "repos": u["repositories"]["totalCount"],
        "contributed_to": u["repositoriesContributedTo"]["totalCount"],
        "commits": cc["totalCommitContributions"] + cc["restrictedContributionsCount"],
        "prs": u["pullRequests"]["totalCount"], "issues": u["issues"]["totalCount"],
        "year_total": cc["contributionCalendar"]["totalContributions"],
        "total_all": sum(n for _, n in all_days), "created": created, "first_day": first,
        "languages": lang_list[:8], "weeks": weeks, "days": all_days,
        "achievements": scrape_achievements(), "avatar_url": u["avatarUrl"],
    }


def scrape_achievements():
    try:
        html = http_get(f"https://github.com/{LOGIN}?tab=achievements").decode("utf-8", "replace")
    except Exception as e:
        log("achievements scrape failed:", e)
        return None
    out, seen = [], set()
    for m in re.finditer(r'alt="Achievement: ([^"]+)"', html):
        name = m.group(1).strip()
        if name in seen:
            continue
        seen.add(name)
        tail = html[m.end():m.end() + 1500]
        nxt = tail.find("Achievement: ")
        tail = tail if nxt < 0 else tail[:nxt]
        t = re.search(r">\s*x(\d)\s*<", tail)
        out.append((name, int(t.group(1)) if t else 1))
    return out or None


def load_avatar(url):
    if url:
        try:
            raw = http_get(url + ("&" if "?" in url else "?") + "s=480")
            return Image.open(io.BytesIO(raw)).convert("RGB"), False
        except Exception as e:
            log("avatar download failed:", e)
    # labelled fallback portrait: warm gradient with initials
    n = 480
    im = Image.new("RGB", (n, n))
    px = im.load()
    for y in range(n):
        for x in range(n):
            t = (x + y) / (2 * n)
            r = math.hypot(x - n * .35, y - n * .3) / n
            c1, c2 = hex_rgb(TAN), hex_rgb("#3A2A22")
            k = min(1, r * 1.3)
            px[x, y] = tuple(int(c1[i] * (1 - k) + c2[i] * k + 30 * t) for i in range(3))
    dr = ImageDraw.Draw(im)
    fnt = ImageFont.truetype(str(FONTS / "BricolageGrotesque-Bold.ttf"), 190)
    initials = "".join(p[0] for p in CFG["name"].split()[:2]).upper()
    bb = dr.textbbox((0, 0), initials, font=fnt)
    dr.text(((n - (bb[2] - bb[0])) / 2 - bb[0], (n - (bb[3] - bb[1])) / 2 - bb[1]), initials, font=fnt, fill=(255, 244, 228))
    return im, True


def get_data():
    data = None
    if TOKEN:
        try:
            data = live_data()
            log("live data for", LOGIN)
        except Exception as e:
            log("GitHub API failed, using sample data:", e)
    else:
        log("no GITHUB_TOKEN, using sample data")
    if data is None:
        data = sample_data()
        ach = scrape_achievements() if TOKEN else None
        if ach:
            data["achievements"] = ach
    if not data.get("achievements"):
        data["achievements"] = sample_data()["achievements"]
        data["ach_sample"] = True
    data["avatar"], data["avatar_sample"] = load_avatar(data.get("avatar_url"))
    data["streak"] = streaks(data["days"])
    return data


def img_uri(im, size, quality=86):
    im = im.resize((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def fmt_date(d, year=True):
    if d is None:
        return "—"
    return d.strftime("%b %-d, %Y") if year else d.strftime("%b %-d")


# === CARDS ===
# ---------------------------------------------------------------- (1) header
def glyph(kind, x, y, col):
    """Tiny hand-drawn line icons for the info lines (16x16 box at x,y)."""
    s = f'fill="none" stroke="{col}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"'
    if kind == "pin":
        return (f'<g transform="translate({x} {y})"><path d="M8 15s5-4.6 5-8.5A5 5 0 0 0 3 6.5C3 10.4 8 15 8 15z" {s}/>'
                f'<circle cx="8" cy="6.5" r="1.8" {s}/></g>')
    if kind == "cap":
        return (f'<g transform="translate({x} {y})"><path d="M1 6l7-3.5L15 6 8 9.5z" {s}/>'
                f'<path d="M4 7.6v3.6c1.2 1.3 2.5 1.8 4 1.8s2.8-.5 4-1.8V7.6M15 6v4" {s}/></g>')
    if kind == "book":
        return (f'<g transform="translate({x} {y})"><path d="M2 3.5C4.5 2.5 6.5 2.7 8 4c1.5-1.3 3.5-1.5 6-.5v9.5'
                f'c-2.5-1-4.5-.8-6 .5-1.5-1.3-3.5-1.5-6-.5z" {s}/><path d="M8 4v9.5" {s}/></g>')
    return ""


def card_header(D):
    c = Card("header", W, 460, f"{D['name']} — GitHub profile header", D["sample"] and D["avatar_sample"])
    cx, cy, R = 250, 230, 118
    T = 14
    # --- tiles sampled from the photo
    rnd = random.Random(3)
    step = 9.7
    n = int(2 * R / step) + 1
    small = D["avatar"].resize((n, n), Image.BILINEAR)
    tiles = []
    for gy in range(n):
        for gx in range(n):
            tx = cx - R + gx * step
            ty = cy - R + gy * step
            if math.hypot(tx + step / 2 - cx, ty + step / 2 - cy) > R - 3:
                continue
            col = rgb_hex(*small.getpixel((gx, gy)))
            a = rnd.uniform(0, 2 * math.pi)
            dist = rnd.uniform(160, 330)
            a2 = math.atan2(ty - cy, tx - cx) + rnd.uniform(-.6, .6)
            d2 = rnd.uniform(120, 260)
            delay = math.hypot(tx - cx, ty - cy) / R * .7
            tiles.append(
                f'<rect class="tile" x="{f(tx)}" y="{f(ty)}" width="{f(step - .9)}" height="{f(step - .9)}" rx="1.6" fill="{col}" '
                f'style="--dx:{f(math.cos(a) * dist, 0)}px;--dy:{f(math.sin(a) * dist, 0)}px;--r:{rnd.randint(-200, 200)}deg;'
                f'--sx:{f(math.cos(a2) * d2, 0)}px;--sy:{f(math.sin(a2) * d2, 0)}px;animation-delay:{f(delay)}s"/>')
    log(f"header: {len(tiles)} avatar tiles")
    c.css.append(f"""
.tile{{transform-box:fill-box;transform-origin:center;opacity:0;animation:tile {T}s cubic-bezier(.22,.9,.3,1) infinite both}}
@keyframes tile{{0%{{transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.3);opacity:0}}
5%{{opacity:1}}17%{{transform:none;opacity:1}}31%{{transform:none;opacity:1}}39%{{transform:none;opacity:0}}
75%{{transform:none;opacity:0}}80%{{transform:none;opacity:1}}86%{{transform:none;opacity:1}}
97%{{transform:translate(var(--sx),var(--sy)) rotate(var(--r)) scale(.2);opacity:0}}
100%{{transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.3);opacity:0}}}}
.photo{{animation:photo {T}s ease-in-out infinite both}}
@keyframes photo{{0%,29%{{opacity:0}}39%,76%{{opacity:1}}83%,100%{{opacity:0}}}}
.scan{{opacity:0;animation:scan {T}s ease-in-out infinite both}}
@keyframes scan{{0%,42%{{transform:translateY(-270px);opacity:0}}44%{{opacity:.95}}56%{{transform:translateY(270px);opacity:.95}}57%,100%{{transform:translateY(270px);opacity:0}}}}
.spin{{transform-origin:{cx}px {cy}px;animation:spin 9s linear infinite}}
@keyframes spin{{to{{transform:rotate(360deg)}}}}
.hb{{animation:hb 3.2s ease-in-out infinite both}}
@keyframes hb{{0%,100%{{opacity:.55}}50%{{opacity:1}}}}
.dot{{animation:dot 1.6s ease-in-out infinite}}
@keyframes dot{{0%,100%{{opacity:1}}50%{{opacity:.35}}}}
.blink{{animation:blink 1s steps(1) infinite}}
@keyframes blink{{50%{{opacity:0}}}}
""")
    c.defs.append(f'<clipPath id="av"><circle cx="{cx}" cy="{cy}" r="{R}"/></clipPath>'
                  f'<linearGradient id="ring" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{TAN}"/>'
                  f'<stop offset=".5" stop-color="{BUT}"/><stop offset="1" stop-color="{SAGE}"/></linearGradient>'
                  f'<linearGradient id="scan" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
                  f'<stop offset=".5" stop-color="#FFF4DE" stop-opacity=".85"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>'
                  f'<radialGradient id="ball" cx=".36" cy=".3" r=".8"><stop offset="0" stop-color="#FFFFFF"/>'
                  f'<stop offset=".55" stop-color="#EDE6DA"/><stop offset="1" stop-color="#B7AD9E"/></radialGradient>'
                  f'<radialGradient id="glow" cx=".5" cy=".5" r=".5"><stop offset=".6" stop-color="{TAN}" stop-opacity=".18"/>'
                  f'<stop offset="1" stop-color="{TAN}" stop-opacity="0"/></radialGradient>')
    c.add(f'<circle cx="{cx}" cy="{cy}" r="215" fill="url(#glow)"/>')
    # --- halo of 52 weekly bars
    wk = [sum(n for _, n in w) for w in D["weeks"]][-52:]
    mx = max(wk) or 1
    bars = []
    for i, v in enumerate(wk):
        ang = math.radians(i / len(wk) * 360 - 90)
        r0, ln = R + 22, 5 + 27 * (v / mx) ** .8
        x1, y1 = cx + math.cos(ang) * r0, cy + math.sin(ang) * r0
        x2, y2 = cx + math.cos(ang) * (r0 + ln), cy + math.sin(ang) * (r0 + ln)
        bars.append(f'<line class="hb" x1="{f(x1)}" y1="{f(y1)}" x2="{f(x2)}" y2="{f(y2)}" stroke="{heat(v, mx) if v else "#2A2D33"}" '
                    f'stroke-width="4.2" stroke-linecap="round" style="animation-delay:{f(i * .06)}s"/>')
    c.add("<g>" + "".join(bars) + "</g>")
    # --- orbit of 8 logos
    ro = 197
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{ro}" fill="none" stroke="#3A3E45" stroke-width="1.3" stroke-dasharray="3 7"/>')
    orb = [f'<g>{smil(f"<animateTransform attributeName=\"transform\" type=\"rotate\" from=\"0 {cx} {cy}\" to=\"360 {cx} {cy}\" dur=\"48s\" repeatCount=\"indefinite\"/>")}']
    for i, key in enumerate(CFG["orbit"][:8]):
        ang = math.radians(i * 45 - 90 + 22.5)
        ox, oy = cx + math.cos(ang) * ro, cy + math.sin(ang) * ro
        orb.append(f'<g>{smil(f"<animateTransform attributeName=\"transform\" type=\"rotate\" from=\"0 {f(ox)} {f(oy)}\" to=\"-360 {f(ox)} {f(oy)}\" dur=\"48s\" repeatCount=\"indefinite\"/>")}'
                   f'<circle cx="{f(ox)}" cy="{f(oy + 2)}" r="18" fill="#000" opacity=".35"/>'
                   f'<circle cx="{f(ox)}" cy="{f(oy)}" r="18" fill="url(#ball)" stroke="#8C8273" stroke-width=".8"/>'
                   + c.icon(key, ox, oy, 19) + "</g>")
    orb.append("</g>")
    c.add("".join(orb))
    # --- gradient ring
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{R + 10}" fill="{BG}"/>'
          f'<g class="spin"><circle cx="{cx}" cy="{cy}" r="{R + 10}" fill="none" stroke="url(#ring)" stroke-width="5" '
          f'stroke-linecap="round" stroke-dasharray="560 90 40 40"/></g>')
    # --- avatar: photo + tiles + scan
    uri = img_uri(D["avatar"], 2 * R)
    c.add(f'<g clip-path="url(#av)"><circle cx="{cx}" cy="{cy}" r="{R}" fill="#1A1C20"/>'
          f'<image class="photo" href="{uri}" x="{cx - R}" y="{cy - R}" width="{2 * R}" height="{2 * R}" preserveAspectRatio="xMidYMid slice"/>'
          f'<rect class="scan" x="{cx - R}" y="{cy - 40}" width="{2 * R}" height="80" fill="url(#scan)"/></g>')
    c.add("<g>" + "".join(tiles) + "</g>")
    # --- status bubble
    st = CFG.get("status", "building")
    sw = tw(st, 13, "m") + 38
    bx, by = cx + 62, cy + 92
    c.add(f'<g><rect x="{f(bx)}" y="{by}" width="{f(sw)}" height="28" rx="14" fill="#17191C" stroke="{BORDER}" stroke-width="1.5"/>'
          f'<circle class="dot" cx="{f(bx + 15)}" cy="{by + 14}" r="4.5" fill="{SAGE}"/>'
          + c.text(bx + 27, by + 18.5, st, "m", 13, TXT) + "</g>")
    # --- right column
    x0 = 540
    p1, p2 = "~/github", " $ "
    c.add(c.text(x0, 96, p1, "m", 18, SAGE) + c.text(x0 + tw(p1, 18, "m"), 96, p2, "m", 18, TAN)
          + c.text(x0 + tw(p1 + p2, 18, "m"), 96, "whoami", "m", 18, TXT))
    c.add(c.text(x0 - 3, 168, CFG["name"], "b8", 70, TXT, ls=-1.5))
    # typewriter
    roles = CFG["roles"][:4]
    TT, nr = 16, len(roles)
    slot = 100 / nr
    ty, fs = 222, 25
    pre = "> "
    c.add(c.text(x0, ty, pre, "m", fs, TAN))
    rx = x0 + tw(pre, fs, "m")
    css = []
    for i, role in enumerate(roles):
        wdt = tw(role, fs, "m")
        s = i * slot
        nch = max(1, len(role))
        css.append(f".op{i}{{animation:op{i} {TT}s infinite}}"
                   f"@keyframes op{i}{{0%{{opacity:{1 if i == 0 else 0}}}"
                   + (f"{f(s - .01)}%{{opacity:0}}" if i else "")
                   + f"{f(s)}%{{opacity:1}}{f(s + slot - .01)}%{{opacity:1}}{f(min(100, s + slot))}%{{opacity:0}}"
                   + ("100%{opacity:0}" if s + slot < 100 else "") + "}"
                   f".rv{i}{{animation:rv{i} {TT}s infinite}}"
                   f"@keyframes rv{i}{{0%{{transform:translateX(-{f(wdt)}px)}}"
                   f"{f(s)}%{{transform:translateX(-{f(wdt)}px);animation-timing-function:steps({nch},end)}}"
                   f"{f(s + slot * .42)}%{{transform:translateX(0)}}"
                   f"{f(s + slot * .78)}%{{transform:translateX(0);animation-timing-function:steps({nch},end)}}"
                   f"{f(s + slot * .94)}%{{transform:translateX(-{f(wdt)}px)}}"
                   f"100%{{transform:translateX(-{f(wdt)}px)}}}}")
        cid = f"tw{i}"
        c.defs.append(f'<clipPath id="{cid}"><rect class="rv{i}" x="{f(rx)}" y="{ty - 26}" width="{f(wdt + 1)}" height="36"/></clipPath>')
        c.add(f'<g class="op{i}" opacity="{1 if i == 0 else 0}"><g clip-path="url(#{cid})">'
              + c.text(rx, ty, role, "m", fs, BUT) + "</g>"
              f'<g class="rv{i}"><rect class="blink" x="{f(rx + wdt + 3)}" y="{ty - 21}" width="13" height="26" rx="2" fill="{TAN}"/></g></g>')
    c.css.append("\n".join(css))
    # info lines
    lines = [("pin", CFG["location"]), ("cap", CFG["college"]), ("book", "Learning  " + CFG["learning"])]
    for k, (g, t) in enumerate(lines):
        y = 274 + k * 31
        c.add(glyph(g, x0, y - 13, [TAN, BUT, SAGE][k]) + c.text(x0 + 28, y, t, "m", 15, TXT if k < 2 else MUTED))
    # stats row
    stats = [(D["followers"], "followers"), (D["stars"], "stars earned"), (D["repos"], "public repos"),
             (D["year_total"], "contributions / yr")]
    sx = x0
    for k, (v, lab) in enumerate(stats):
        col = [TAN, BUT, SAGE, BLUSH][k]
        c.add(f'<rect x="{sx}" y="372" width="3" height="46" rx="1.5" fill="{col}"/>'
              + c.text(sx + 14, 404, fmt_num(v), "b7", 34, TXT) + c.text(sx + 15, 422, lab, "m", 12, MUTED))
        sx += 172
    return c.save()

# ---------------------------------------------------------------- (2) about chat
def card_chat(D):
    pairs = CFG["chat"][:4]
    msgs = [m for qa in pairs for m in qa]
    top, pitch, bh = 112, 60, 44
    H = top + pitch * len(msgs) + 10
    c = Card("about", W, H, f"About {CFG['name']}")
    T = 22
    c.defs.append(f'<clipPath id="mini"><circle cx="54" cy="46" r="22"/></clipPath>')
    c.add(f'<rect x="2" y="2" width="{W - 4}" height="88" rx="16" fill="#141518"/>'
          f'<rect x="2" y="70" width="{W - 4}" height="20" fill="#141518"/>'
          f'<line x1="2" y1="90" x2="{W - 2}" y2="90" stroke="{BORDER}" stroke-width="1.5"/>'
          f'<image href="{img_uri(D["avatar"], 88)}" x="32" y="24" width="44" height="44" clip-path="url(#mini)"/>'
          f'<circle cx="71" cy="63" r="7" fill="#141518"/><circle class="dot" cx="71" cy="63" r="4.6" fill="#3FD07A"/>'
          + c.text(92, 44, CFG["name"], "b7", 21, TXT)
          + c.text(92, 67, "online · usually replies in a commit", "m", 13, MUTED))
    c.add(f'<g fill="none" stroke="{MUTED}" stroke-width="1.8" stroke-linecap="round">'
          f'<path d="M1168 38a10 10 0 0 1 10 10M1168 31a17 17 0 0 1 17 17"/></g>'
          + "".join(f'<circle cx="1222" cy="{37 + j * 8}" r="2.2" fill="{MUTED}"/>' for j in range(3)))
    css = [".td{animation:td 1s ease-in-out infinite}@keyframes td{0%,60%,100%{transform:translateY(0)}30%{transform:translateY(-5px)}}",
           ".dot{animation:dot 1.6s ease-in-out infinite}@keyframes dot{0%,100%{opacity:1}50%{opacity:.4}}"]
    for k, msg in enumerate(msgs):
        right = k % 2 == 1
        y = top + k * pitch
        wd = tw(msg, 18, "b5") + 40
        x = W - 40 - wd if right else 40
        t = .8 + k * 2.15
        p = t / T * 100
        fill, tc = (TAN, INK) if right else ("#24272C", TXT)
        # bubble with a small tail
        tail = (f'<path d="M{f(x + wd - 14)} {y + bh - 10}q14 10 22 10q-10-8-8-20z" fill="{fill}"/>' if right
                else f'<path d="M{f(x + 14)} {y + bh - 10}q-14 10-22 10q10-8 8-20z" fill="{fill}"/>')
        css.append(f".b{k}{{transform-box:fill-box;transform-origin:{'right' if right else 'left'} bottom;animation:b{k} {T}s cubic-bezier(.2,.9,.3,1.2) infinite both}}"
                   f"@keyframes b{k}{{0%,{f(p)}%{{opacity:0;transform:translateY(12px) scale(.92)}}"
                   f"{f(p + 2.2)}%,92%{{opacity:1;transform:none}}96%,100%{{opacity:0;transform:none}}}}"
                   f".y{k}{{animation:y{k} {T}s infinite both}}"
                   f"@keyframes y{k}{{0%,{f(p - 4.6)}%{{opacity:0}}{f(p - 4.4)}%,{f(p - .2)}%{{opacity:1}}{f(p)}%,100%{{opacity:0}}}}")
        tx = x + wd / 2
        c.add(f'<g class="b{k}">{tail}<rect x="{f(x)}" y="{y}" width="{f(wd)}" height="{bh}" rx="20" fill="{fill}"/>'
              + c.text(tx, y + 28.5, msg, "b5", 18, tc, "middle") + "</g>")
        # typing indicator
        iw = 74
        ix = W - 40 - iw if right else 40
        dots = "".join(f'<circle class="td" cx="{ix + 22 + j * 15}" cy="{y + bh / 2}" r="4.6" fill="{INK if right else MUTED}" '
                       f'style="animation-delay:{j * .15}s"/>' for j in range(3))
        c.add(f'<g class="y{k}" opacity="0"><rect x="{ix}" y="{y}" width="{iw}" height="{bh}" rx="20" fill="{fill}" opacity="{.75 if right else 1}"/>{dots}</g>')
    c.css.append("\n".join(css))
    return c.save()


# ---------------------------------------------------------------- (3) tech stack rings
def ball_def(c, key, rid, r=24):
    """Glossy cream 3D ball carrying a brand logo, stored once in <defs>."""
    return (f'<g id="{rid}">'
            f'<ellipse cx="0" cy="{r + 7}" rx="{r * .72}" ry="{r * .2}" fill="url(#shadow)"/>'
            f'<circle r="{r}" fill="url(#ball)"/>'
            f'<circle r="{r - .6}" fill="none" stroke="url(#rim)" stroke-width="2.2"/>'
            + c.icon(key, 0, 0, r * 1.08) +
            f'<ellipse cx="{-r * .34}" cy="{-r * .48}" rx="{r * .34}" ry="{r * .19}" transform="rotate(-28 {-r * .34} {-r * .48})" fill="#fff" opacity=".85"/>'
            f'<circle cx="{r * .42}" cy="{-r * .2}" r="{r * .06}" fill="#fff" opacity=".7"/></g>')


def card_tech(D):
    H = 424
    c = Card("tech", W, H, "Tech stack")
    c.defs.append('<radialGradient id="ball" cx=".36" cy=".3" r=".85"><stop offset="0" stop-color="#FFFFFF"/>'
                  '<stop offset=".5" stop-color="#EEE7DB"/><stop offset="1" stop-color="#B7AD9E"/></radialGradient>'
                  '<radialGradient id="rim" cx=".5" cy=".35" r=".65"><stop offset=".7" stop-color="#fff" stop-opacity="0"/>'
                  '<stop offset="1" stop-color="#6E6558" stop-opacity=".7"/></radialGradient>'
                  '<radialGradient id="shadow"><stop offset="0" stop-color="#000" stop-opacity=".55"/>'
                  '<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>')
    c.add(card_title(c, 36, 54, "Tech stack", TAN, f"{sum(len(r['items']) for r in CFG['rings'])} tools · 3 orbits"))
    rings = CFG["rings"][:3]
    centers = [213, 640, 1067]
    cy, rx, ry, R0 = 250, 168, 58, 25
    tilts = [-8, 7, -8]
    N, dur = 60, 36
    made = set()
    for ri, ring in enumerate(rings):
        cx = centers[ri]
        col = ring["color"]
        tilt = tilts[ri]
        items = ring["items"][:12]
        direction = 1 if ri % 2 == 0 else -1
        c.add(c.text(cx, 128, ring["title"], "m", 12, col, "middle", 2.2)
              + f'<rect x="{cx - 14}" y="138" width="28" height="2" rx="1" fill="{col}" opacity=".7"/>')
        for k in items:
            if k not in made:
                c.defs.append(ball_def(c, k, f"t-{k}", R0))
                made.add(k)
        # sampled path around the ellipse: translate / scale / opacity value lists
        tr, sc, op = [], [], []
        for s in range(N + 1):
            th = direction * 2 * math.pi * s / N + math.pi / 2  # start at front
            x, y = rx * math.cos(th), ry * math.sin(th)
            depth = (math.sin(th) + 1) / 2
            tr.append(f"{f(x, 1)} {f(y, 1)}")
            sc.append(f(.55 + .45 * depth, 3))
            op.append(f(.42 + .58 * depth, 2))
        cid_b, cid_f = f"rb{ri}", f"rf{ri}"
        c.defs.append(f'<clipPath id="{cid_b}"><rect x="-260" y="-200" width="520" height="200"/></clipPath>'
                      f'<clipPath id="{cid_f}"><rect x="-260" y="0" width="520" height="220"/></clipPath>')

        def layer(clip):
            out = [f'<g clip-path="url(#{clip})">']
            for j, k in enumerate(items):
                begin = -dur * j / len(items)
                th0 = direction * 2 * math.pi * (j / len(items)) + math.pi / 2
                d0 = (math.sin(th0) + 1) / 2
                base = f"translate({f(rx * math.cos(th0), 1)} {f(ry * math.sin(th0), 1)}) scale({f(.55 + .45 * d0, 3)})"
                anim = smil(f'<animateTransform attributeName="transform" type="translate" values="{";".join(tr)}" dur="{dur}s" begin="{f(begin)}s" repeatCount="indefinite"/>'
                            f'<animateTransform attributeName="transform" type="scale" additive="sum" values="{";".join(sc)}" dur="{dur}s" begin="{f(begin)}s" repeatCount="indefinite"/>'
                            f'<animate attributeName="opacity" values="{";".join(op)}" dur="{dur}s" begin="{f(begin)}s" repeatCount="indefinite"/>')
                out.append(f'<g transform="{base}" opacity="{f(.42 + .58 * d0)}">{anim}'
                           f'<use href="#t-{k}" transform="rotate({-tilt})"/></g>')
            out.append("</g>")
            return "".join(out)

        gid = f"rg{ri}"
        c.defs.append(f'<linearGradient id="{gid}" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="{col}" stop-opacity=".15"/>'
                      f'<stop offset=".5" stop-color="{col}" stop-opacity=".9"/><stop offset="1" stop-color="{col}" stop-opacity=".15"/></linearGradient>')
        back_arc = f'M{-rx} 0A{rx} {ry} 0 0 1 {rx} 0'
        front_arc = f'M{-rx} 0A{rx} {ry} 0 0 0 {rx} 0'
        c.add(f'<g transform="translate({cx} {cy}) rotate({tilt})">'
              f'<ellipse rx="{rx + 30}" ry="{ry + 18}" fill="{col}" opacity=".04"/>'
              f'<path d="{back_arc}" fill="none" stroke="{col}" stroke-opacity=".35" stroke-width="1.6" stroke-dasharray="2 6"/>'
              + layer(cid_b) +
              f'<ellipse rx="{rx * .3}" ry="{ry * .3}" fill="{col}" opacity=".08"/>'
              f'<path d="{front_arc}" fill="none" stroke="url(#{gid})" stroke-width="2.4"/>'
              + layer(cid_f) + "</g>")
        c.add(c.text(cx, cy + 6, f"{len(items)}", "b8", 22, col, "middle", extra=' opacity=".9"'))
    # legend of names (small, wraps per ring)
    for ri, ring in enumerate(rings):
        names = [ICONS.get(k, {}).get("title", k) for k in ring["items"][:12]]
        line, lines = "", []
        for nm in names:
            cand = (line + " · " + nm) if line else nm
            if tw(cand, 11, "m") > 360:
                lines.append(line)
                line = nm
            else:
                line = cand
        lines.append(line)
        for li, ln in enumerate(lines[:3]):
            c.add(c.text(centers[ri], 360 + li * 17, ln, "m", 11, MUTED, "middle"))
    return c.save()


# ---------------------------------------------------------------- (4a) stats bars + rank coin
def rank_of(D):
    score = (D["commits"] + D["prs"] * 3 + D["issues"] + D["stars"] * 4 + D["followers"] * 2 + D["contributed_to"] * 5)
    for lim, r in ((2500, "S"), (1500, "A+"), (800, "A"), (400, "A-"), (150, "B+")):
        if score >= lim:
            return r, score
    return "B", score


def card_stats(D):
    c = Card("stats", HALF, 400, "GitHub stats", D["sample"])
    c.add(card_title(c, 30, 52, "GitHub stats", BUT))
    mets = [("Commits", D["commits"], TAN), ("PRs", D["prs"], BUT), ("Issues", D["issues"], SAGE),
            ("Stars", D["stars"], BLUSH), ("Contrib.", D["contributed_to"], "#FFB27A")]
    floor, bw, ddx, ddy = 318, 40, 18, -11
    mx = max(math.log1p(v) for _, v, _ in mets) or 1
    # isometric floor
    c.add(f'<path d="M24 {floor}L388 {floor}L{388 + ddx * 2} {floor + ddy * 2}L{24 + ddx * 2} {floor + ddy * 2}Z" fill="#15171A" stroke="{BORDER}"/>')
    for gx in range(24, 389, 26):
        c.add(f'<line x1="{gx}" y1="{floor}" x2="{gx + ddx * 2}" y2="{floor + ddy * 2}" stroke="{BORDER}" stroke-width=".8"/>')
    css = []
    for i, (lab, v, col) in enumerate(mets):
        x = 42 + i * 70
        h = 26 + 178 * math.log1p(v) / mx
        top = floor - h
        side, lid = mix(col, "#000", .35), mix(col, "#fff", .35)
        css.append(f".g{i}{{transform-origin:{x + bw / 2}px {floor}px;animation:grow 9s cubic-bezier(.2,.9,.25,1) infinite both;animation-delay:{f(i * .14)}s}}"
                   f".v{i}{{transform-box:fill-box;transform-origin:center bottom;animation:pop 9s cubic-bezier(.3,1.6,.5,1) infinite both;animation-delay:{f(.5 + i * .14)}s}}")
        c.add(f'<g class="g{i}">'
              f'<path d="M{x + bw} {floor}l{ddx} {ddy}V{f(top + ddy)}l{-ddx} {-ddy}Z" fill="{side}"/>'
              f'<rect x="{x}" y="{f(top)}" width="{bw}" height="{f(h)}" fill="{col}"/>'
              f'<rect x="{x}" y="{f(top)}" width="{bw * .32}" height="{f(h)}" fill="#fff" opacity=".12"/>'
              f'<path d="M{x} {f(top)}l{ddx} {ddy}h{bw}l{-ddx} {-ddy}Z" fill="{lid}"/></g>'
              f'<g class="v{i}">' + c.text(x + bw / 2 + ddx / 2, top + ddy - 10, fmt_num(v), "b7", 17, TXT, "middle") + "</g>"
              + c.text(x + bw / 2 + 4, floor + 32, lab, "m", 11.5, MUTED, "middle"))
    css.append("@keyframes grow{0%{transform:scaleY(0)}14%,88%{transform:scaleY(1)}96%,100%{transform:scaleY(0)}}"
               "@keyframes pop{0%,10%{transform:scale(0);opacity:0}16%,86%{transform:scale(1);opacity:1}92%,100%{transform:scale(0);opacity:0}}")
    # rank coin
    rank, score = rank_of(D)
    ccx, ccy, cr = 505, 196, 70
    c.defs.append('<radialGradient id="gold" cx=".35" cy=".3" r=".85"><stop offset="0" stop-color="#FFF4C2"/>'
                  '<stop offset=".45" stop-color="#FFD45C"/><stop offset=".85" stop-color="#D99A1E"/><stop offset="1" stop-color="#A86B12"/></radialGradient>'
                  '<linearGradient id="edge" x1="0" x2="1"><stop offset="0" stop-color="#7A4A0C"/><stop offset=".5" stop-color="#C98A1A"/>'
                  '<stop offset="1" stop-color="#6A3F08"/></linearGradient>'
                  '<linearGradient id="shine" x1="0" y1="0" x2="1" y2="1"><stop offset=".35" stop-color="#fff" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#fff" stop-opacity=".75"/><stop offset=".65" stop-color="#fff" stop-opacity="0"/></linearGradient>'
                  f'<clipPath id="coinc"><circle cx="{ccx}" cy="{ccy}" r="{cr}"/></clipPath>')
    css.append(f".coin{{transform-origin:{ccx}px {ccy}px;animation:flip 6s cubic-bezier(.5,0,.3,1) infinite}}"
               "@keyframes flip{0%,78%{transform:scaleX(1)}86%{transform:scaleX(.04)}94%,100%{transform:scaleX(1)}}"
               ".csh{animation:csh 6s ease-in-out infinite}@keyframes csh{0%,30%{transform:translate(-160px,-160px)}50%,100%{transform:translate(160px,160px)}}")
    teeth = "".join(f'<circle cx="{f(ccx + math.cos(a) * (cr - 7))}" cy="{f(ccy + math.sin(a) * (cr - 7))}" r="1.6" fill="#B07818"/>'
                    for a in [i * 2 * math.pi / 36 for i in range(36)])
    c.add(f'<ellipse cx="{ccx}" cy="{ccy + cr + 34}" rx="58" ry="9" fill="#000" opacity=".45"/>'
          f'<g class="coin"><circle cx="{ccx + 5}" cy="{ccy + 7}" r="{cr}" fill="url(#edge)"/>'
          f'<circle cx="{ccx}" cy="{ccy}" r="{cr}" fill="url(#gold)"/>{teeth}'
          f'<circle cx="{ccx}" cy="{ccy}" r="{cr - 14}" fill="none" stroke="#B9801C" stroke-width="2"/>'
          + c.text(ccx + 1.5, ccy + 21.5, rank, "b8", 54 if len(rank) == 1 else 46, "#FFF1B8", "middle")
          + c.text(ccx, ccy + 20, rank, "b8", 54 if len(rank) == 1 else 46, "#7A4A0C", "middle")
          + f'<g clip-path="url(#coinc)"><rect class="csh" x="{ccx - cr}" y="{ccy - cr}" width="{2 * cr}" height="{2 * cr}" fill="url(#shine)"/></g></g>'
          + c.text(ccx, 334, "GITHUB RANK", "m", 12, MUTED, "middle", 2)
          + c.text(ccx, 356, f"score {score:,}", "m", 12, BUT, "middle"))
    c.css.append("\n".join(css))
    return c.save()


# ---------------------------------------------------------------- (4b) languages donut
def card_langs(D):
    c = Card("languages", HALF, 400, "Most used languages", D["sample"])
    c.add(card_title(c, 30, 52, "Most used languages", SAGE))
    langs = list(D["languages"])
    total = sum(p for _, p, _ in langs) or 1
    slices = [(n, p * 100 / total, col) for n, p, col in langs[:6]]
    rest = sum(p for _, p, _ in langs[6:]) * 100 / total
    if rest > .5:
        slices.append(("Other", rest, "#5A5650"))
    cx, cy, rx, ry, k, depth = 196, 214, 150, 88, .56, 26

    def pt(a, r=1.0, dy=0):
        return cx + rx * r * math.cos(a), cy + ry * r * math.sin(a) + dy

    css = [f".sl{{animation:drop 10s cubic-bezier(.3,1.4,.5,1) infinite both}}"
           "@keyframes drop{0%{transform:translateY(-70px);opacity:0}10%,90%{transform:none;opacity:1}97%,100%{transform:translateY(-70px);opacity:0}}"
           ".lift{animation:lift 10s ease-in-out infinite}@keyframes lift{0%,30%{transform:none}40%,62%{transform:translateY(-12px)}72%,100%{transform:none}}"]
    a = -math.pi / 2
    walls, tops = [], []
    for i, (name, pct, col) in enumerate(slices):
        a1 = a + 2 * math.pi * pct / 100
        large = 1 if a1 - a > math.pi else 0
        x0, y0 = pt(a)
        x1, y1 = pt(a1)
        xi1, yi1 = pt(a1, k)
        xi0, yi0 = pt(a, k)
        top = (f'M{f(x0)} {f(y0)}A{rx} {ry} 0 {large} 1 {f(x1)} {f(y1)}L{f(xi1)} {f(yi1)}'
               f'A{f(rx * k)} {f(ry * k)} 0 {large} 0 {f(xi0)} {f(yi0)}Z')
        # front (outer) wall: the part of [a, a1] with sin > 0
        wall = ""
        for lo, hi in ((0, math.pi), (2 * math.pi, 3 * math.pi)):
            s0, s1 = max(a, lo), min(a1, hi)
            if s1 > s0 + 1e-4:
                p0, p1 = pt(s0), pt(s1)
                lg = 1 if s1 - s0 > math.pi else 0
                wall += (f'M{f(p0[0])} {f(p0[1])}A{rx} {ry} 0 {lg} 1 {f(p1[0])} {f(p1[1])}'
                         f'L{f(p1[0])} {f(p1[1] + depth)}A{rx} {ry} 0 {lg} 0 {f(p0[0])} {f(p0[1] + depth)}Z')
        # inner far wall (visible through the hole): part with sin < 0
        iwall = ""
        for lo, hi in ((-math.pi, 0), (math.pi, 2 * math.pi)):
            s0, s1 = max(a, lo), min(a1, hi)
            if s1 > s0 + 1e-4:
                p0, p1 = pt(s0, k), pt(s1, k)
                lg = 1 if s1 - s0 > math.pi else 0
                iwall += (f'M{f(p0[0])} {f(p0[1])}A{f(rx * k)} {f(ry * k)} 0 {lg} 1 {f(p1[0])} {f(p1[1])}'
                          f'L{f(p1[0])} {f(p1[1] + depth)}A{f(rx * k)} {f(ry * k)} 0 {lg} 0 {f(p0[0])} {f(p0[1] + depth)}Z')
        cls = "sl lift" if i == 0 else "sl"
        delay = f' style="animation-delay:{f(i * .16)}s"' if i else ""
        inner = (f'<g class="{cls}"{delay}>' if i else f'<g class="sl"><g class="lift">')
        g = (inner + (f'<path d="{iwall}" fill="{mix(col, "#000", .55)}"/>' if iwall else "")
             + (f'<path d="{wall}" fill="{mix(col, "#000", .32)}"/>' if wall else "")
             + f'<path d="{top}" fill="{col}" stroke="{BG}" stroke-width="1.2"/>' + ("</g></g>" if i == 0 else "</g>"))
        tops.append((math.sin((a + a1) / 2), g))
        a = a1
    # draw back slices first so front walls overlap correctly
    c.add(f'<ellipse cx="{cx}" cy="{cy + depth + 18}" rx="{rx + 6}" ry="{ry * .5}" fill="#000" opacity=".35"/>')
    for _, g in sorted(tops, key=lambda t: t[0]):
        c.add(g)
    # legend
    lx, ly = 392, 112
    for i, (name, pct, col) in enumerate(slices):
        y = ly + i * 36
        nm = name if tw(name, 15, "b5") < 128 else name[:12] + "…"
        c.add(f'<rect x="{lx}" y="{y - 11}" width="12" height="12" rx="3" fill="{col}"/>'
              + c.text(lx + 22, y, nm, "b5", 15, TXT) + c.text(600, y, f"{pct:.1f}%", "m", 13, MUTED, "end")
              + f'<rect x="{lx + 22}" y="{y + 9}" width="186" height="3" rx="1.5" fill="#1C1E22"/>'
              + f'<rect x="{lx + 22}" y="{y + 9}" width="{f(max(3, 186 * pct / 100))}" height="3" rx="1.5" fill="{col}"/>')
    c.css.append("\n".join(css))
    return c.save()


# ---------------------------------------------------------------- (5) streak
def flame(x, y, s=1.0):
    return (f'<g transform="translate({x} {y}) scale({s})"><g class="fl">'
            f'<path d="M0 -34C10 -22 20 -14 17 2C15 13 8 18 0 18C-8 18-16 12-17 2C-18-8-10-12-8-22C-4-14 0-14 0-14C2-20 2-27 0-34Z" fill="url(#fg)"/>'
            f'<path d="M0 -8C5 -2 9 3 7 9C6 14 3 16 0 16C-4 16-7 13-7 9C-7 4-3 1 0 -8Z" fill="#FFF2B8"/></g></g>')


def card_streak(D):
    S = D["streak"]
    c = Card("streak", W, 262, "Contribution streak", D["sample"])
    c.defs.append(f'<linearGradient id="fg" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="{TAN}"/>'
                  f'<stop offset="1" stop-color="{BUT}"/></linearGradient>')
    cols = [213, 640, 1067]
    c.add(f'<line x1="426" y1="44" x2="426" y2="218" stroke="{BORDER}" stroke-width="1.5"/>'
          f'<line x1="853" y1="44" x2="853" y2="218" stroke="{BORDER}" stroke-width="1.5"/>')
    first = D.get("first_day")
    c.add(c.text(cols[0], 128, fmt_num(D["total_all"]), "b8", 56, TXT, "middle")
          + c.text(cols[0], 172, "Total Contributions", "b7", 19, TAN, "middle")
          + c.text(cols[0], 200, f"{fmt_date(first)} – Present", "m", 13, MUTED, "middle"))
    c.add(c.text(cols[2], 128, f"{S['longest']}", "b8", 56, TXT, "middle")
          + c.text(cols[2], 172, "Longest Streak", "b7", 19, SAGE, "middle")
          + c.text(cols[2], 200, f"{fmt_date(S['long_start'])} – {fmt_date(S['long_end'])}" if S["longest"] else "—",
                   "m", 13, MUTED, "middle"))
    # current streak ring
    cx, cy, r = cols[1], 112, 58
    frac = min(1, S["current"] / max(1, S["longest"]))
    circ = 2 * math.pi * r
    c.css.append(f".prog{{stroke-dasharray:{f(circ)};stroke-dashoffset:{f(circ * (1 - frac))};animation:prog 7s cubic-bezier(.3,.8,.3,1) infinite both}}"
                 f"@keyframes prog{{0%{{stroke-dashoffset:{f(circ)}}}22%,86%{{stroke-dashoffset:{f(circ * (1 - frac))}}}100%{{stroke-dashoffset:{f(circ)}}}}}"
                 ".fl{transform-box:fill-box;transform-origin:center bottom;animation:fl .9s ease-in-out infinite alternate}"
                 "@keyframes fl{0%{transform:scale(1,1) skewX(0)}50%{transform:scale(.94,1.06) skewX(3deg)}100%{transform:scale(1.04,.95) skewX(-3deg)}}")
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#1F2125" stroke-width="9"/>'
          f'<circle class="prog" cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{TAN}" stroke-width="9" stroke-linecap="round" '
          f'transform="rotate(-90 {cx} {cy})"/>'
          f'<circle cx="{cx}" cy="{cy - r}" r="22" fill="{BG}"/>' + flame(cx, cy - r + 6, .82)
          + c.text(cx, cy + 16, f"{S['current']}", "b8", 46, TXT, "middle")
          + c.text(cx, 204, "Current Streak", "b7", 19, BUT, "middle")
          + c.text(cx, 230, f"{fmt_date(S['cur_start'], False)} – {fmt_date(S['cur_end'], False)}" if S["current"] else "start one today",
                   "m", 13, MUTED, "middle"))
    return c.save()

# ---------------------------------------------------------------- (6) contribution tetris
def card_tetris(D):
    weeks = D["weeks"][-53:]
    H = 392
    c = Card("tetris", W, H, "Contribution Tetris", D["sample"])
    c.add(card_title(c, 36, 54, "Contribution Tetris", BUT, f"{D['year_total']:,} contributions in the last year"))
    pitch, cs = 20, 15
    gx0 = (W - len(weeks) * pitch) // 2 + 14
    gy0, rail = 168, 92
    T = 16
    mx = max((n for w in weeks for _, n in w), default=1) or 1
    busiest = max(((d, n, ci, d.weekday()) for ci, w in enumerate(weeks) for d, n in w), key=lambda t: t[1], default=None)
    css = [f".crane{{animation:crane {T}s linear infinite both}}",
           f".cblk{{animation:cblk {T}s linear infinite both}}",
           f".sweep{{animation:sweep {T}s ease-in-out infinite both}}",
           ".pulse{transform-box:fill-box;transform-origin:center;animation:pulse 1.6s ease-out infinite}"
           "@keyframes pulse{0%{transform:scale(1);opacity:.9}100%{transform:scale(2.3);opacity:0}}",
           f".tip{{animation:tip {T}s ease infinite both}}"
           "@keyframes tip{0%,44%{opacity:0;transform:translateY(6px)}48%,70%{opacity:1;transform:none}73%,100%{opacity:0}}"]
    span = 40.0
    p_of = lambda ci: 2 + ci * span / max(1, len(weeks) - 1)
    q_of = lambda ci: 74 + ci * 14 / max(1, len(weeks) - 1)
    x_of = lambda ci: gx0 + ci * pitch
    # crane path keyframes
    x_first, x_last = x_of(0) + cs / 2, x_of(len(weeks) - 1) + cs / 2
    park = gx0 - 46
    css.append(f"@keyframes crane{{0%{{transform:translateX({f(x_first - park)}px)}}2%{{transform:translateX({f(x_first - park)}px)}}"
               f"{f(2 + span)}%{{transform:translateX({f(x_last - park)}px)}}52%{{transform:translateX({f(x_last - park)}px)}}"
               f"66%{{transform:translateX(0)}}88%{{transform:translateX(0)}}100%{{transform:translateX({f(x_first - park)}px)}}}}"
               f"@keyframes cblk{{0%,1.5%{{opacity:1}}{f(2 + span + 1)}%,99%{{opacity:0}}100%{{opacity:1}}}}"
               f"@keyframes sweep{{0%,46%{{transform:translateX(-160px)}}64%,100%{{transform:translateX({len(weeks) * pitch + 60}px)}}}}")
    cells, mask_cells = [], []
    for ci, w in enumerate(weeks):
        p, q = p_of(ci), q_of(ci)
        drop = gy0 - rail - 44
        css.append(f".d{ci}{{animation:d{ci} {T}s infinite both}}"
                   f"@keyframes d{ci}{{0%,{f(p)}%{{transform:translateY(-{drop}px);opacity:0;animation-timing-function:cubic-bezier(.5,0,.9,.6)}}"
                   f"{f(p + .3)}%{{opacity:1}}{f(p + 2.1)}%{{transform:translateY(0);animation-timing-function:ease-out}}"
                   f"{f(p + 2.8)}%{{transform:translateY(-7px);animation-timing-function:ease-in}}{f(p + 3.5)}%,100%{{transform:translateY(0);opacity:1}}}}"
                   f".k{ci}{{transform-box:fill-box;transform-origin:center;animation:k{ci} {T}s infinite both}}"
                   f"@keyframes k{ci}{{0%,{f(q)}%{{transform:scale(1);opacity:1}}{f(q + 1.6)}%{{transform:scale(1.5);opacity:1}}"
                   f"{f(q + 3.4)}%,100%{{transform:scale(0);opacity:0}}}}")
        g = [f'<g class="d{ci}">']
        for d, n in w:
            r = (d.weekday() + 1) % 7  # Sunday first
            x, y = x_of(ci), gy0 + r * pitch
            g.append(f'<rect class="k{ci}" x="{x}" y="{y}" width="{cs}" height="{cs}" rx="3.5" fill="{heat(n, mx)}">'
                     f'<title>{n} on {d.isoformat()}</title></rect>')
            mask_cells.append(f'<rect x="{x}" y="{y}" width="{cs}" height="{cs}" rx="3.5" fill="#fff"/>')
        g.append("</g>")
        cells.append("".join(g))
    # rail + crane
    c.defs.append(f'<mask id="cells">{"".join(mask_cells)}</mask>'
                  '<linearGradient id="sw" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#FFF6E0" stop-opacity=".75"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>')
    rail_x1, rail_x2 = gx0 - 70, gx0 + len(weeks) * pitch + 20
    c.add(f'<line x1="{rail_x1}" y1="{rail}" x2="{rail_x2}" y2="{rail}" stroke="#3A3E45" stroke-width="4" stroke-linecap="round"/>'
          + "".join(f'<line x1="{x}" y1="{rail - 2}" x2="{x}" y2="{rail + 2}" stroke="#55595F" stroke-width="1"/>' for x in range(rail_x1 + 10, rail_x2, 24)))
    claw_y = rail + 30
    c.add(f'<g class="crane"><g transform="translate({park} 0)">'
          f'<rect x="-20" y="{rail - 12}" width="40" height="14" rx="3" fill="{BUT}"/>'
          f'<rect x="-20" y="{rail - 12}" width="40" height="4" rx="2" fill="#fff" opacity=".35"/>'
          f'<circle cx="-11" cy="{rail + 3}" r="3.4" fill="#2A2D33" stroke="{BUT}"/><circle cx="11" cy="{rail + 3}" r="3.4" fill="#2A2D33" stroke="{BUT}"/>'
          f'<path d="M-6 {rail - 12}l6-6 6 6" fill="none" stroke="#8A7330" stroke-width="2"/>'
          f'<line x1="0" y1="{rail + 2}" x2="0" y2="{claw_y}" stroke="#8A8F96" stroke-width="1.6"/>'
          f'<rect x="-9" y="{claw_y}" width="18" height="5" rx="1.5" fill="#B9BDC3"/>'
          f'<path d="M-9 {claw_y + 4}v8l3 4M9 {claw_y + 4}v8l-3 4" fill="none" stroke="#B9BDC3" stroke-width="2.2" stroke-linecap="round"/>'
          f'<rect class="cblk" x="{-cs / 2}" y="{claw_y + 5}" width="{cs}" height="{cs - 2}" rx="3" fill="{TAN}"/></g></g>')
    c.add("<g>" + "".join(cells) + "</g>")
    c.add(f'<g mask="url(#cells)"><rect class="sweep" x="{gx0 - 120}" y="{gy0 - 4}" width="120" height="{7 * pitch + 8}" fill="url(#sw)"/></g>')
    # weekday + month labels
    for r, lab in ((1, "Mon"), (3, "Wed"), (5, "Fri")):
        c.add(c.text(gx0 - 12, gy0 + r * pitch + 11.5, lab, "m", 11, MUTED, "end"))
    last_m = None
    for ci, w in enumerate(weeks):
        m = w[0][0].month
        if m != last_m and ci < len(weeks) - 1:
            if last_m is not None or w[0][0].day <= 7:
                c.add(c.text(x_of(ci), gy0 + 7 * pitch + 17, w[0][0].strftime("%b"), "m", 11, MUTED))
            last_m = m
    # today pulse
    if weeks and weeks[-1]:
        d, n = weeks[-1][-1]
        r = (d.weekday() + 1) % 7
        x, y = x_of(len(weeks) - 1), gy0 + r * pitch
        c.add(f'<rect class="pulse" x="{x}" y="{y}" width="{cs}" height="{cs}" rx="4" fill="none" stroke="{TAN}" stroke-width="2"/>')
    # busiest day tooltip
    if busiest and busiest[1] > 0:
        d, n, ci, wd = busiest
        r = (wd + 1) % 7
        x, y = x_of(ci) + cs / 2, gy0 + r * pitch
        lab = f"{n} contributions · {d.strftime('%b %-d')}"
        tw_ = tw(lab, 12, "m") + 22
        tx = min(max(x - tw_ / 2, 20), W - 20 - tw_)
        c.add(f'<g class="tip"><rect x="{f(tx)}" y="{y - 36}" width="{f(tw_)}" height="26" rx="8" fill="#F3EEE6"/>'
              f'<path d="M{f(x - 6)} {y - 11}l6 7 6-7z" fill="#F3EEE6"/>'
              + c.text(tx + tw_ / 2, y - 18.5, lab, "m", 12, INK, "middle") + "</g>")
    # legend
    lx = gx0 + len(weeks) * pitch - 5 * 18 - 42
    ly = H - 26
    c.add(c.text(lx - 10, ly + 11, "Less", "m", 11, MUTED, "end")
          + "".join(f'<rect x="{lx + i * 18}" y="{ly}" width="14" height="14" rx="3" fill="{col}"/>' for i, col in enumerate(HEAT))
          + c.text(lx + 6 * 18 + 4, ly + 11, "More", "m", 11, MUTED))
    c.add(c.text(gx0, ly + 11, "busiest day tagged · today pulses", "m", 11, MUTED))
    c.css.append("\n".join(css))
    return c.save()


# ---------------------------------------------------------------- (7) activity ribbon
def card_activity(D):
    days = D["days"][-60:]
    H = 420
    c = Card("activity", W, H, "Contribution activity, last 60 days", D["sample"])
    total = sum(n for _, n in days)
    c.add(card_title(c, 36, 54, "Contribution activity · last 60 days", SAGE, f"{total:,} contributions"))
    base, x0, step = 338, 96, 17.6
    ddx, ddy = 30, -20
    mx = max((n for _, n in days), default=1) or 1
    pts = [(x0 + i * step, base - (6 + 176 * n / mx)) for i, (_, n) in enumerate(days)]
    T = 10
    # isometric floor grid
    fl = []
    for k in range(4):
        ox, oy = ddx * k * .9, ddy * k * .9
        fl.append(f'<line x1="{f(x0 - 20 + ox)}" y1="{f(base + 18 + oy)}" x2="{f(pts[-1][0] + 20 + ox)}" y2="{f(base + 18 + oy)}" stroke="{BORDER}" stroke-width="1"/>')
    for i in range(0, len(days) + 1, 5):
        x = x0 - 20 + i * (pts[-1][0] + 40 - x0) / len(days)
        fl.append(f'<line x1="{f(x)}" y1="{base + 18}" x2="{f(x + ddx * 2.7)}" y2="{f(base + 18 + ddy * 2.7)}" stroke="{BORDER}" stroke-width="1"/>')
    c.add('<g opacity=".9">' + "".join(fl) + "</g>")
    c.defs.append(f'<linearGradient id="front" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{TAN}"/>'
                  f'<stop offset="1" stop-color="#5A2E14"/></linearGradient>'
                  f'<radialGradient id="dotg"><stop offset="0" stop-color="#fff"/><stop offset=".45" stop-color="{BUT}"/>'
                  f'<stop offset="1" stop-color="{BUT}" stop-opacity="0"/></radialGradient>')
    roofs = []
    for i in range(len(pts) - 1):
        (xa, ya), (xb, yb) = pts[i], pts[i + 1]
        t = ((base - ya) + (base - yb)) / 2 / 182
        col = mix(BUT, TAN, max(0, min(1, t)))
        if yb > ya:  # downhill faces get slightly darker
            col = mix(col, "#000", .12)
        roofs.append(f'<path d="M{f(xa)} {f(ya)}L{f(xb)} {f(yb)}l{ddx} {ddy}L{f(xa + ddx)} {f(ya + ddy)}Z" fill="{col}" stroke="{col}" stroke-width=".6"/>')
    prof = " ".join(f"L{f(x)} {f(y)}" for x, y in pts)
    front = f'M{f(pts[0][0])} {base}{prof}L{f(pts[-1][0])} {base}Z'
    endcap = (f'<path d="M{f(pts[-1][0])} {f(pts[-1][1])}l{ddx} {ddy}V{base + ddy}l{-ddx} {-ddy}Z" fill="#7A3A16"/>')
    c.css.append(f".rise{{transform-origin:0 {base}px;animation:rise {T}s cubic-bezier(.2,.9,.25,1) infinite both}}"
                 "@keyframes rise{0%{transform:scaleY(0)}16%,90%{transform:scaleY(1)}98%,100%{transform:scaleY(0)}}"
                 f".tag{{animation:tag {T}s ease infinite both}}@keyframes tag{{0%,16%{{opacity:0}}22%,88%{{opacity:1}}92%,100%{{opacity:0}}}}")
    c.add(f'<ellipse cx="{f((x0 + pts[-1][0]) / 2 + 15)}" cy="{base + 6}" rx="{f((pts[-1][0] - x0) / 2 + 30)}" ry="10" fill="#000" opacity=".4"/>')
    c.add(f'<g class="rise">{"".join(roofs)}{endcap}<path d="{front}" fill="url(#front)"/>'
          f'<path d="M{f(pts[0][0])} {f(pts[0][1])}{prof}" fill="none" stroke="#FFE6A8" stroke-width="1.4" opacity=".8"/></g>')
    # rider dot along the ridge (centre of the roof)
    ridge = "M" + " L".join(f"{f(x + ddx / 2)} {f(y + ddy / 2)}" for x, y in pts)
    ip = max(range(len(days)), key=lambda i: days[i][1])
    px, py = pts[ip]
    if STATIC:
        c.add(f'<g transform="translate({f(px + ddx / 2)} {f(py + ddy / 2)})"><circle r="13" fill="url(#dotg)"/><circle r="5" fill="#fff"/></g>')
    else:
        c.add(f'<g><circle r="13" fill="url(#dotg)"/><circle r="5" fill="#fff"/>'
              f'<animateMotion dur="{T}s" repeatCount="indefinite" keyPoints="0;0;1;1" keyTimes="0;.18;.86;1" '
              f'calcMode="linear" path="{ridge}"/></g>')
    # peak tag
    lab = f"peak · {days[ip][1]} on {days[ip][0].strftime('%b %-d')}"
    tw_ = tw(lab, 12, "m") + 22
    tx = min(max(px + ddx / 2 - tw_ / 2, 24), W - 24 - tw_)
    ty = py + ddy - 44
    c.add(f'<g class="tag"><rect x="{f(tx)}" y="{f(ty)}" width="{f(tw_)}" height="26" rx="8" fill="{TXT}"/>'
          f'<line x1="{f(px + ddx / 2)}" y1="{f(ty + 26)}" x2="{f(px + ddx / 2)}" y2="{f(py + ddy / 2 - 8)}" stroke="{TXT}" stroke-width="1.5" stroke-dasharray="2 3"/>'
          + c.text(tx + tw_ / 2, ty + 17.5, lab, "m", 12, INK, "middle") + "</g>")
    for i in range(0, len(days), 10):
        c.add(c.text(pts[i][0], base + 40, days[i][0].strftime("%b %-d"), "m", 11, MUTED, "middle"))
    c.add(c.text(pts[-1][0], base + 40, "today", "m", 11, TAN, "middle"))
    avg = total / max(1, len(days))
    active = sum(1 for _, n in days if n)
    c.add(c.text(36, 100, f"{avg:.1f}", "b8", 34, TXT) + c.text(36, 120, "avg / day", "m", 12, MUTED)
          + c.text(160, 100, f"{active}", "b8", 34, TXT) + c.text(160, 120, "active days", "m", 12, MUTED))
    return c.save()


# ---------------------------------------------------------------- (8) trophy cabinet
METALS = {
    "gold": ["#7A5A12", "#FFE7A0", "#E0A526", "#FFF6D0", "#A97A1C"],
    "silver": ["#62676C", "#F4F6F8", "#AEB5BC", "#FFFFFF", "#7A8086"],
    "bronze": ["#5E361A", "#F2B987", "#C2763A", "#FFD7B4", "#83491F"],
    "none": ["#2A2C30", "#55595F", "#3A3D42", "#66696E", "#2E3034"],
}
TROPHIES = [("Commits", "commits", (50, 300, 1000)), ("Stars", "stars", (5, 25, 100)),
            ("Pull Requests", "prs", (5, 25, 100)), ("Repositories", "repos", (5, 15, 40)),
            ("Followers", "followers", (5, 25, 100)), ("Issues", "issues", (3, 15, 50)),
            ("Years on GitHub", "years", (1, 3, 5))]


def card_trophies(D):
    H = 440
    c = Card("trophies", W, H, "Trophy cabinet", D["sample"])
    c.add(card_title(c, 36, 54, "Trophy cabinet", TAN, "auto-ranked · gold / silver / bronze"))
    D = dict(D, years=max(0, (TODAY - D["created"]).days // 365))
    rows = []
    for label, key, th in TROPHIES:
        v = D[key]
        tier = 3 if v >= th[2] else 2 if v >= th[1] else 1 if v >= th[0] else 0
        nxt = th[min(tier, 2)] if tier < 3 else th[2]
        prev = th[tier - 1] if tier else 0
        prog = 1.0 if tier == 3 else max(0, (v - prev) / max(1, nxt - prev))
        rows.append((tier, prog, label, v, nxt))
    rows.sort(key=lambda r: (-r[0], -r[1]))
    for m, s in METALS.items():
        c.defs.append(f'<linearGradient id="m{m}" x1="0" x2="1" spreadMethod="reflect">'
                      + "".join(f'<stop offset="{f(i / 4)}" stop-color="{col}"/>' for i, col in enumerate(s))
                      + smil('<animateTransform attributeName="gradientTransform" type="translate" values="0 0;1 0;0 0" dur="5s" repeatCount="indefinite"/>')
                      + "</linearGradient>")
    c.defs.append('<linearGradient id="spot" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFF4DE" stop-opacity=".22"/>'
                  '<stop offset="1" stop-color="#FFF4DE" stop-opacity="0"/></linearGradient>')
    c.css.append(".fl{animation:flt 4s ease-in-out infinite}@keyframes flt{0%,100%{transform:translateY(0)}50%{transform:translateY(-8px)}}"
                 ".sp{animation:sp 5s ease-in-out infinite}@keyframes sp{0%,100%{opacity:.75}50%{opacity:1}}")
    spacing = 172
    for i, (tier, prog, label, v, nxt) in enumerate(rows):
        x = W / 2 + (i - 3) * spacing
        metal = ["none", "bronze", "silver", "gold"][tier]
        letter = ["—", "B", "A", "S"][tier]
        g = f"url(#m{metal})"
        dark = METALS[metal][0]
        # spotlight
        c.add(f'<path class="sp" d="M{f(x - 10)} 72L{f(x + 10)} 72L{f(x + 66)} 300L{f(x - 66)} 300Z" fill="url(#spot)" style="animation-delay:{f(i * .4)}s"/>'
              f'<circle cx="{f(x)}" cy="72" r="4" fill="#FFF4DE" opacity=".7"/>')
        # trophy (floating)
        cup = (f'<path d="M{f(x - 34)} 122h68c0 34-12 58-34 64c-22-6-34-30-34-64z" fill="{g}"/>'
               f'<path d="M{f(x - 34)} 130c-20 0-22 28 4 34" fill="none" stroke="{g}" stroke-width="6" stroke-linecap="round"/>'
               f'<path d="M{f(x + 34)} 130c20 0 22 28-4 34" fill="none" stroke="{g}" stroke-width="6" stroke-linecap="round"/>'
               f'<rect x="{f(x - 6)}" y="185" width="12" height="22" fill="{g}"/>'
               f'<path d="M{f(x - 26)} 216h52l-6-10h-40z" fill="{g}"/><rect x="{f(x - 30)}" y="216" width="60" height="10" rx="2" fill="{g}"/>'
               f'<ellipse cx="{f(x)}" cy="122" rx="34" ry="5" fill="{dark}" opacity=".55"/>'
               + c.text(x + .8, 162.8, letter, "b8", 26, METALS[metal][3], "middle", extra=' opacity=".55"')
               + c.text(x, 162, letter, "b8", 26, dark, "middle"))
        c.add(f'<g class="fl" style="animation-delay:{f(i * .35)}s">{cup}</g>'
              f'<ellipse cx="{f(x)}" cy="262" rx="30" ry="5" fill="#000" opacity=".45"/>')
        # pedestal (3D box)
        pw, ph, pd = 116, 44, 12
        px0 = x - pw / 2
        c.add(f'<path d="M{f(px0)} 276l{pd} -{pd}h{pw - 2 * pd}l{pd} {pd}z" fill="#2A2D33"/>'
              f'<rect x="{f(px0)}" y="276" width="{pw}" height="{ph}" rx="3" fill="#1A1C20" stroke="{BORDER}"/>'
              f'<rect x="{f(px0)}" y="276" width="{pw}" height="3" fill="{["#55595F", "#C2763A", "#AEB5BC", "#E0A526"][tier]}"/>'
              + c.text(x, 303, label, "b7", 13.5 if tw(label, 13.5, "b7") < pw - 10 else 11.5, TXT, "middle"))
        # progress
        bw = 116
        c.add(f'<rect x="{f(px0)}" y="342" width="{bw}" height="6" rx="3" fill="#1F2125"/>'
              f'<rect x="{f(px0)}" y="342" width="{f(max(6, bw * prog))}" height="6" rx="3" fill="{["#55595F", "#C2763A", "#C9CFD6", BUT][tier]}"/>'
              + c.text(x, 368, f"{fmt_num(v)}" + ("" if tier == 3 else f" / {fmt_num(nxt)}"), "m", 12, TXT, "middle")
              + c.text(x, 386, ["locked", "bronze", "silver", "gold · maxed"][tier], "m", 11, MUTED, "middle"))
    return c.save()


# ---------------------------------------------------------------- (9) achievements
def ach_glyph(name, cx, cy, col):
    n = name.lower()
    s = f'fill="none" stroke="{col}" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"'
    t = f"translate({cx} {cy})"
    if "shark" in n:
        return f'<g transform="{t}"><path d="M-16 6c6-2 10-14 14-22c2 9 6 17 16 22" {s}/><path d="M-20 14c5-4 9-4 13 0s9 4 13 0 9-4 13 0" {s}/></g>'
    if "quick" in n:
        return f'<g transform="{t}"><path d="M4 -20L-10 3h10l-4 17L12 -4H2z" fill="{col}"/></g>'
    if "yolo" in n:
        return f'<g transform="{t}"><path d="M-18 2L18 -14L6 18L0 6z" {s}/><path d="M0 6L18 -14" {s}/></g>'
    if "pair" in n:
        return f'<g transform="{t}"><circle cx="-7" cy="0" r="11" {s}/><circle cx="7" cy="0" r="11" {s}/></g>'
    if "star" in n:
        pts = " ".join(f"{f(math.cos(math.radians(-90 + k * 36)) * (18 if k % 2 == 0 else 8))},{f(math.sin(math.radians(-90 + k * 36)) * (18 if k % 2 == 0 else 8))}" for k in range(10))
        return f'<g transform="{t}"><polygon points="{pts}" fill="{col}"/></g>'
    if "galaxy" in n or "brain" in n:
        return f'<g transform="{t}"><path d="M0 0c4 0 6 4 4 7c-3 5-11 4-13-2c-3-8 4-15 12-15c11 0 17 10 14 19" {s}/><circle cx="0" cy="0" r="2.5" fill="{col}"/></g>'
    if "arctic" in n or "vault" in n:
        return f'<g transform="{t}">' + "".join(f'<path d="M0 0L{f(18 * math.cos(math.radians(a)))} {f(18 * math.sin(math.radians(a)))}" {s}/>' for a in range(0, 360, 60)) + "</g>"
    if "sponsor" in n or "heart" in n:
        return f'<g transform="{t}"><path d="M0 16C-24 0-14-20 0-8C14-20 24 0 0 16z" fill="{col}"/></g>'
    if "sourcer" in n or "open" in n:
        return f'<g transform="{t}"><path d="M-18 12h36M-12 12L0 -18L12 12" {s}/><circle cx="0" cy="-4" r="2.5" fill="{col}"/></g>'
    return f'<g transform="{t}"><circle r="14" {s}/><path d="M-6 0l4 5 8-10" {s}/></g>'


def card_achievements(D):
    achs = D["achievements"][:8]
    H = 300
    c = Card("achievements", W, H, "GitHub achievements", D["sample"] or D.get("ach_sample"))
    c.add(card_title(c, 36, 54, "GitHub achievements", BLUSH, f"{len(achs)} unlocked"))
    n = len(achs)
    sp = min(150, (W - 120) / max(1, n))
    T = 12
    c.css.append(".hx{transform-box:fill-box;transform-origin:center;animation:hx 12s cubic-bezier(.3,1.3,.5,1) infinite both}"
                 "@keyframes hx{0%{transform:rotate(-200deg) scale(0);opacity:0}10%,58%{transform:none;opacity:1}"
                 "62%{transform:scaleX(.05)}66%,94%{transform:none;opacity:1}100%{transform:scale(.9);opacity:0}}")
    for i, (name, tier) in enumerate(achs):
        cx = W / 2 + (i - (n - 1) / 2) * sp
        cy = 150
        col = [TAN, BUT, SAGE, BLUSH][i % 4]
        r = 52
        hexp = " ".join(f"{f(cx + r * math.cos(math.radians(60 * k - 90)))},{f(cy + r * math.sin(math.radians(60 * k - 90)))}" for k in range(6))
        hexi = " ".join(f"{f(cx + (r - 9) * math.cos(math.radians(60 * k - 90)))},{f(cy + (r - 9) * math.sin(math.radians(60 * k - 90)))}" for k in range(6))
        gid = f"hg{i}"
        c.defs.append(f'<linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{mix(col, "#fff", .25)}"/>'
                      f'<stop offset="1" stop-color="{mix(col, "#000", .3)}"/></linearGradient>')
        chip = ""
        if tier > 1:
            chip = (f'<rect x="{f(cx + 20)}" y="{cy + 26}" width="34" height="22" rx="11" fill="{TXT}" stroke="{BG}" stroke-width="3"/>'
                    + c.text(cx + 37, cy + 41.5, f"x{tier}", "b8", 13, INK, "middle"))
        c.add(f'<g class="hx" style="animation-delay:{f(i * .18)}s">'
              f'<polygon points="{hexp}" fill="url(#{gid})" transform="translate(3 5)" opacity=".35"/>'
              f'<polygon points="{hexp}" fill="url(#{gid})"/>'
              f'<polygon points="{hexi}" fill="none" stroke="{INK}" stroke-opacity=".35" stroke-width="2"/>'
              + ach_glyph(name, cx, cy, INK) + chip + "</g>")
        nm = name if tw(name, 14, "b7") < sp - 8 else name.split()[0]
        c.add(c.text(cx, cy + 86, nm, "b7", 14, TXT, "middle")
              + c.text(cx, cy + 104, f"tier {tier}" if tier > 1 else "unlocked", "m", 11, MUTED, "middle"))
    return c.save()


# ---------------------------------------------------------------- (10) competitive programming
def card_cp(D):
    plats = [p for p in CFG["platforms"] if p.get("solved") is not None][:4]
    if not plats:
        return None
    H = 270
    c = Card("coding", W, H, "Competitive programming", frame=False)
    cols = [TAN, BLUSH, SAGE, BUT]
    n = len(plats)
    gap = 20
    cw = (W - gap * (n - 1)) / n
    c.css.append(".fl2{animation:fl2 5s ease-in-out infinite}@keyframes fl2{0%,100%{transform:translateY(0)}50%{transform:translateY(-5px)}}"
                 ".shn{opacity:0;animation:shn 6s ease-in-out infinite}@keyframes shn{0%,55%{transform:translateX(-200px) skewX(-20deg);opacity:0}56%,79%{opacity:1}80%,100%{transform:translateX(420px) skewX(-20deg);opacity:0}}")
    for i, p in enumerate(plats):
        x = i * (cw + gap)
        col = cols[i % 4]
        cid = f"cp{i}"
        c.defs.append(f'<clipPath id="{cid}"><rect x="{f(x)}" y="10" width="{f(cw)}" height="{H - 20}" rx="18"/></clipPath>')
        prog = min(1, p["solved"] / max(1, p.get("goal") or 1))
        body = (f'<rect x="{f(x)}" y="10" width="{f(cw)}" height="{H - 20}" rx="18" fill="{col}"/>'
                f'<g clip-path="url(#{cid})" opacity=".13">' + c.icon(p["icon"], x + cw - 50, 70, 150, INK) + "</g>"
                f'<g clip-path="url(#{cid})"><rect class="shn" x="{f(x)}" y="0" width="70" height="{H}" fill="#fff" fill-opacity=".22"/></g>'
                + c.icon(p["icon"], x + 40, 52, 30, INK)
                + c.text(x + 64, 60, p["name"], "b8", 21, INK)
                + c.text(x + 26, 92, "@" + (p.get("handle") or ""), "m", 13, INK, extra=' opacity=".7"')
                + c.text(x + 24, 166, fmt_num(p["solved"]), "b8", 58, INK)
                + c.text(x + 26, 190, "problems solved", "m", 13, INK, extra=' opacity=".75"')
                + (c.text(x + cw - 24, 190, p["extra"], "b7", 14, INK, "end") if p.get("extra") else "")
                + f'<rect x="{f(x + 26)}" y="210" width="{f(cw - 52)}" height="8" rx="4" fill="{INK}" opacity=".15"/>'
                + f'<rect x="{f(x + 26)}" y="210" width="{f(max(8, (cw - 52) * prog))}" height="8" rx="4" fill="{INK}"/>'
                + c.text(x + cw - 26, 240, f"goal {p.get('goal')}", "m", 11, INK, "end", extra=' opacity=".7"'))
        c.add(f'<g class="fl2" style="animation-delay:{f(i * .6)}s">{body}</g>')
    return c.save()


# ---------------------------------------------------------------- (11) projects
def card_projects(D):
    out = []
    cols = [TAN, BLUSH, SAGE, BUT]
    for i, p in enumerate(CFG["projects"][:4]):
        H = 236
        c = Card(f"project-{i + 1}", HALF, H, f"{p['repo']} — {p['title']}", frame=False)
        col = cols[i]
        c.defs.append(f'<clipPath id="pc"><rect x="0" y="0" width="{HALF}" height="{H}" rx="18"/></clipPath>')
        c.css.append(".shn{opacity:0;animation:shn 7s ease-in-out infinite}@keyframes shn{0%,60%{transform:translateX(-160px) skewX(-20deg);opacity:0}61%,84%{opacity:1}85%,100%{transform:translateX(820px) skewX(-20deg);opacity:0}}"
                     ".arr{animation:arr 2.4s ease-in-out infinite}@keyframes arr{0%,100%{transform:none}50%{transform:translate(3px,-3px)}}")
        c.add(f'<rect x="0" y="0" width="{HALF}" height="{H}" rx="18" fill="{col}"/>'
              f'<g clip-path="url(#pc)"><rect class="shn" x="0" y="-20" width="90" height="{H + 40}" fill="#fff" fill-opacity=".22"/>'
              f'<g opacity=".1">' + c.icon(p["tech"][0], HALF - 70, 70, 170, INK) + "</g></g>")
        # repo glyph + name + chip
        c.add(f'<g transform="translate(30 34)" fill="none" stroke="{INK}" stroke-width="2" stroke-linejoin="round">'
              f'<path d="M3 2h14v18H5a2 2 0 0 1-2-2z"/><path d="M3 16a2 2 0 0 1 2-2h12"/></g>')
        name = p["repo"]
        c.add(c.text(62, 53, name, "b8", 26, INK))
        nx = 62 + tw(name, 26, "b8") + 12
        c.add(f'<rect x="{f(nx)}" y="34" width="56" height="24" rx="12" fill="none" stroke="{INK}" stroke-opacity=".55" stroke-width="1.4"/>'
              + c.text(nx + 28, 50.5, "Public", "m", 12, INK, "middle"))
        c.add(f'<g class="arr"><path d="M{HALF - 50} 52l14-14M{HALF - 46} 38h10v10" fill="none" stroke="{INK}" stroke-width="2.4" stroke-linecap="round"/></g>')
        c.add(c.text(31, 82, p["title"], "m", 13, INK, extra=' opacity=".7"'))
        for k, line in enumerate(p["desc"][:2]):
            c.add(c.text(30, 120 + k * 25, line, "b5", 17, INK))
        # language pill
        lab = p["lang"]
        lw = tw(lab, 13, "m") + 38
        c.add(f'<rect x="30" y="178" width="{f(lw)}" height="30" rx="15" fill="{INK}" opacity=".1"/>'
              f'<circle cx="47" cy="193" r="6" fill="{p.get("lang_color", INK)}" stroke="{INK}" stroke-opacity=".4"/>'
              + c.text(60, 197.5, lab, "m", 13, INK))
        # tech chips
        tx = HALF - 30
        for key in reversed(p["tech"][:5]):
            tx -= 36
            c.add(f'<rect x="{tx}" y="176" width="34" height="34" rx="10" fill="{BG}"/>'
                  + c.icon(key, tx + 17, 193, 19, on="dark"))
            tx -= 6
        out.append(c.save())
    return out


# ---------------------------------------------------------------- (12) links + footer
def card_links(D):
    out = []
    for i, l in enumerate(CFG["links"][:7]):
        Wb, Hb = 240, 76
        c = Card(f"link-{l['label'].lower().replace(' ', '-')}", Wb, Hb, l["label"])
        col = [TAN, BUT, SAGE, BLUSH][i % 4]
        c.defs.append(f'<filter id="gl" x="-20%" y="-200%" width="140%" height="500%"><feGaussianBlur stdDeviation="3"/></filter>'
                      f'<linearGradient id="ul" x1="0" x2="1"><stop offset="0" stop-color="{col}" stop-opacity="0"/>'
                      f'<stop offset=".5" stop-color="{col}"/><stop offset="1" stop-color="{col}" stop-opacity="0"/></linearGradient>')
        c.css.append(".ul{transform-box:fill-box;transform-origin:center;animation:ul 3s ease-in-out infinite}"
                     "@keyframes ul{0%,100%{transform:scaleX(.55);opacity:.6}50%{transform:scaleX(1);opacity:1}}")
        lab = l["label"]
        fs = 21
        total = 34 + 12 + tw(lab, fs, "b7")
        x0 = (Wb - total) / 2
        c.add(c.icon(l["icon"], x0 + 15, 36, 28, on="dark") + c.text(x0 + 46, 44, lab, "b7", fs, TXT))
        c.add(f'<g style="animation-delay:{f(i * .4)}s" class="ul"><rect x="40" y="58" width="{Wb - 80}" height="4" rx="2" fill="url(#ul)" filter="url(#gl)"/>'
              f'<rect x="40" y="59" width="{Wb - 80}" height="2" rx="1" fill="url(#ul)"/></g>')
        out.append((l, c.save()))
    return out


def card_footer(D):
    txt = CFG["footer"]
    H = 110
    c = Card("footer", W, H, txt)
    fs = 22
    pre = "$ echo "
    wpre = tw(pre, fs, "m")
    wt = tw(txt, fs, "m")
    x0 = (W - wpre - wt) / 2
    n = len(txt)
    T = 12
    c.defs.append(f'<clipPath id="ft"><rect class="ty" x="{f(x0 + wpre)}" y="20" width="{f(wt + 2)}" height="60"/></clipPath>')
    c.css.append(f".ty{{animation:ty {T}s infinite both}}@keyframes ty{{0%,4%{{transform:translateX(-{f(wt)}px);animation-timing-function:steps({n},end)}}"
                 f"48%,92%{{transform:translateX(0)}}96%,100%{{transform:translateX(-{f(wt)}px)}}}}"
                 ".blink{animation:blink 1s steps(1) infinite}@keyframes blink{50%{opacity:0}}")
    c.add(c.text(x0, 58, pre, "m", fs, TAN)
          + f'<g clip-path="url(#ft)">' + c.text(x0 + wpre, 58, txt, "m", fs, TXT) + "</g>"
          + f'<g class="ty"><rect class="blink" x="{f(x0 + wpre + wt + 4)}" y="38" width="12" height="26" rx="2" fill="{TAN}"/></g>')
    c.add(f'<line x1="{W / 2 - 60}" y1="86" x2="{W / 2 + 60}" y2="86" stroke="{BORDER}" stroke-width="2" stroke-linecap="round"/>')
    return c.save()

# ---------------------------------------------------------------- Mittu, the profile pet
def pet_state(days, total, today):
    """Runs early in the day, so commits from yesterday still count as a meal."""
    by = dict(days)
    counts = [by.get(today - dt.timedelta(days=k), 0) for k in range(13, -1, -1)]
    last = max((d for d, n in days if n), default=None)
    missed = max(0, (today - last).days - 1) if last else 14  # full days without a contribution
    return {"name": "Mittu", "user": LOGIN, "visitor": "Bujji",
            "stage": "egg" if total < 10 else "pup" if total < 1000 else "grown",
            "days": counts[:-1], "today": counts[-1], "fed": counts[-1] or counts[-2], "away": min(missed, 14)}


def card_pet(D):
    if D["sample"]:
        return log("pet: no live data, keeping the last picture")
    try:
        state = pet_state(D["days"], D["total_all"], TODAY)
        out = subprocess.run(["node", str(ROOT / "pet.js")], input=json.dumps(state), capture_output=True,
                             text=True, encoding="utf-8", timeout=30, check=True).stdout
        if not out.startswith("<svg"):
            raise ValueError("pet.js did not return an SVG")
        (CARDS / "mittu.svg").write_text(out, encoding="utf-8")
        log("pet:", state)
    except Exception as e:  # the pet must never stop the other cards
        log("pet skipped, keeping the last picture:", e)


# ---------------------------------------------------------------- README + main
def write_readme(D, cp, links):
    L = LOGIN
    url = f"https://github.com/{L}"

    def img(name, alt, width="100%"):
        return f'<img src="./profile/cards/{name}.svg" alt="{esc(alt)}" width="{width}"/>'

    parts = ['<!-- Generated by profile/render.py. Edit profile/config.json, not this file. -->',
             '<div align="center">', "",
             f'<a href="{url}">{img("header", CFG["name"] + " — " + " · ".join(CFG["roles"]))}</a>', "",
             img("mittu", "Mittu, my python pet that eats commits"), "",
             f'<img src="https://komarev.com/ghpvc/?username={L}&label=profile%20views&color=FF8A3D&style=flat-square" alt="profile views"/>',
             "", img("about", "About me — chat"), "", img("tech", "Tech stack"), "",
             img("stats", "GitHub stats", "49%") + "&nbsp;" + img("languages", "Most used languages", "49%"), "",
             img("streak", "Contribution streak"), "", img("tetris", "Contribution Tetris"), "",
             img("activity", "Contribution activity, last 60 days"), "", img("trophies", "Trophy cabinet"), "",
             img("achievements", "GitHub achievements"), ""]
    if cp:
        parts += [img("coding", "Competitive programming"), ""]
    projs = CFG["projects"][:4]
    for i in range(0, len(projs), 2):
        row = []
        for k, p in enumerate(projs[i:i + 2]):
            row.append(f'<a href="{url}/{p["repo"]}">{img(f"project-{i + k + 1}", p["repo"] + " — " + p["title"], "49%")}</a>')
        parts += ["&nbsp;".join(row), ""]
    parts.append("&nbsp;".join(f'<a href="{esc(l["url"])}">{img(Path(p).stem, l["label"], "13.4%")}</a>' for l, p in links))
    parts += ["", img("footer", CFG["footer"]), "", "</div>", ""]
    (REPO / "README.md").write_text("\n".join(parts), encoding="utf-8")
    log("wrote README.md")


def main():
    ensure_icons()
    D = get_data()
    card_header(D)
    card_chat(D)
    card_tech(D)
    card_stats(D)
    card_langs(D)
    card_streak(D)
    card_tetris(D)
    card_activity(D)
    card_trophies(D)
    card_achievements(D)
    cp = card_cp(D)
    if not cp and (CARDS / "coding.svg").exists():
        (CARDS / "coding.svg").unlink()
    card_projects(D)
    links = card_links(D)
    card_footer(D)
    card_pet(D)
    write_readme(D, cp, links)
    log("done", "(sample data)" if D["sample"] else "(live data)")


if __name__ == "__main__":
    main()
