#!/usr/bin/env python3
"""Generate github-stats.svg from real GitHub data (stdlib only).

Usage:
  GH_TOKEN=... GH_USERNAME=WangilaWakhongola python generate_stats.py
  python generate_stats.py --demo      # render with sample data, no network
Optional env: DISPLAY_NAME, TZ_OFFSET_HOURS (e.g. 3 or 5.5), OUTPUT_PATH
"""
import json, math, os, sys, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone, date
from html import escape

API = "https://api.github.com/graphql"
LANG_COLORS = {
    "Python": "#4f8ef7", "JavaScript": "#f5e050", "TypeScript": "#2dd4bf",
    "C++": "#f0457a", "C": "#94a3b8", "Jupyter Notebook": "#f97316",
    "HTML": "#ef4444", "CSS": "#a78bfa", "Java": "#fb923c", "Go": "#22d3ee",
    "Rust": "#d6a67a", "R": "#60a5fa", "Shell": "#86efac", "PHP": "#818cf8",
    "Dart": "#38bdf8", "Kotlin": "#c084fc", "Swift": "#fb7185", "C#": "#34d399",
}
FALLBACK = ["#f472b6", "#facc15", "#34d399", "#60a5fa", "#c084fc", "#fb923c"]


# ---------------------------------------------------------------- fetching
def gql(token, query, variables):
    req = urllib.request.Request(
        API,
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token}", "Content-Type": "application/json",
                 "User-Agent": "github-stats-svg"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            out = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"GitHub API error {e.code}: {e.read().decode()[:300]}")
    if out.get("errors"):
        sys.exit(f"GraphQL error: {json.dumps(out['errors'])[:400]}")
    return out["data"]


Q_PROFILE = """
query($login:String!, $after:String){
  user(login:$login){
    id name createdAt
    followers{totalCount}
    pullRequests{totalCount}
    issues{totalCount}
    repositoriesContributedTo(first:1, contributionTypes:[COMMIT,ISSUE,PULL_REQUEST,REPOSITORY]){totalCount}
    contributionsCollection{totalCommitContributions totalPullRequestReviewContributions}
    repositories(first:100, after:$after, ownerAffiliations:OWNER, isFork:false,
                 orderBy:{field:PUSHED_AT, direction:DESC}){
      pageInfo{hasNextPage endCursor}
      nodes{name stargazerCount primaryLanguage{name}}
    }
  }
}"""

Q_CAL = """
query($login:String!, $from:DateTime!, $to:DateTime!){
  user(login:$login){
    contributionsCollection(from:$from, to:$to){
      contributionCalendar{totalContributions weeks{contributionDays{date contributionCount}}}
    }
  }
}"""

Q_HIST = """
query($owner:String!, $name:String!, $uid:ID!, $after:String){
  repository(owner:$owner, name:$name){
    defaultBranchRef{target{... on Commit{
      history(first:100, after:$after, author:{id:$uid}){
        totalCount pageInfo{hasNextPage endCursor} nodes{committedDate}
      }}}}
  }
}"""


def parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def fetch(login, token, tz_offset):
    p = gql(token, Q_PROFILE, {"login": login, "after": None})["user"]
    uid, created = p["id"], parse_iso(p["createdAt"])

    repos, page = list(p["repositories"]["nodes"]), p["repositories"]["pageInfo"]
    while page["hasNextPage"]:
        nxt = gql(token, Q_PROFILE, {"login": login, "after": page["endCursor"]})["user"]["repositories"]
        repos += nxt["nodes"]; page = nxt["pageInfo"]

    # contribution calendar, year by year since the account was created
    now = datetime.now(timezone.utc)
    days = {}
    for year in range(created.year, now.year + 1):
        start = max(created, datetime(year, 1, 1, tzinfo=timezone.utc))
        end = min(now, datetime(year, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
        cal = gql(token, Q_CAL, {"login": login, "from": start.isoformat(), "to": end.isoformat()})
        cal = cal["user"]["contributionsCollection"]["contributionCalendar"]
        for w in cal["weeks"]:
            for d in w["contributionDays"]:
                days[d["date"]] = d["contributionCount"]
    today = now.date()
    days = {date.fromisoformat(k): v for k, v in days.items() if date.fromisoformat(k) <= today}

    # commit timestamps + per-repo commit counts (recent commits of your own repos)
    hours = [0] * 24
    repo_commits = {}
    tz = timezone(timedelta(hours=tz_offset))
    for r in repos[:80]:
        after, pages, total = None, 0, 0
        while pages < 3:
            d = gql(token, Q_HIST, {"owner": login, "name": r["name"], "uid": uid, "after": after})
            ref = (d.get("repository") or {}).get("defaultBranchRef")
            if not ref or not ref.get("target"):
                break
            h = ref["target"]["history"]
            total = h["totalCount"]
            for n in h["nodes"]:
                hours[parse_iso(n["committedDate"]).astimezone(tz).hour] += 1
            pages += 1
            if not h["pageInfo"]["hasNextPage"]:
                break
            after = h["pageInfo"]["endCursor"]
        repo_commits[r["name"]] = total

    by_repo, by_commit = {}, {}
    for r in repos:
        lang = (r["primaryLanguage"] or {}).get("name")
        if lang:
            by_repo[lang] = by_repo.get(lang, 0) + 1
            by_commit[lang] = by_commit.get(lang, 0) + repo_commits.get(r["name"], 0)

    return {
        "name": p["name"] or login,
        "created": created,
        "total_contribs": sum(days.values()),
        "days": days,
        "stars": sum(r["stargazerCount"] for r in repos),
        "commits_year": p["contributionsCollection"]["totalCommitContributions"],
        "reviews": p["contributionsCollection"]["totalPullRequestReviewContributions"],
        "prs": p["pullRequests"]["totalCount"],
        "issues": p["issues"]["totalCount"],
        "contributed_to": p["repositoriesContributedTo"]["totalCount"],
        "followers": p["followers"]["totalCount"],
        "hours": hours,
        "lang_repo": by_repo,
        "lang_commit": by_commit,
    }


# ---------------------------------------------------------------- calculations
def streaks(days):
    today = max(days) if days else date.today()
    best, best_range, run, run_start, prev = 0, None, 0, None, None
    for d in sorted(days):
        if days[d] > 0:
            if prev is not None and (d - prev).days == 1 and run > 0:
                run += 1
            else:
                run, run_start = 1, d
            if run > best:
                best, best_range = run, (run_start, d)
            prev = d
        else:
            run, prev = 0, d
    # current streak: counts back from today (or yesterday if today has none yet)
    cur, d = 0, today
    if days.get(d, 0) == 0:
        d -= timedelta(days=1)
    end = d
    while days.get(d, 0) > 0:
        cur += 1; d -= timedelta(days=1)
    cur_range = (d + timedelta(days=1), end) if cur else None
    return cur, cur_range, best, best_range


def grade(s):
    """Letter grade from a weighted score (same idea as github-readme-stats)."""
    exp = lambda x: 1 - 2 ** -x
    logn = lambda x: x / (1 + x)
    score = (2 * exp(s["commits_year"] / 250) + 3 * exp(s["prs"] / 50) + 1 * exp(s["issues"] / 25)
             + 1 * exp(s["reviews"] / 2) + 4 * logn(s["stars"] / 50) + 1 * logn(s["followers"] / 10)) / 12
    pct = (1 - score) * 100
    levels = ["S", "A+", "A", "A-", "B+", "B", "B-", "C+", "C"]
    cuts = [1, 12.5, 25, 37.5, 50, 62.5, 75, 87.5, 100]
    for lvl, c in zip(levels, cuts):
        if pct <= c:
            return lvl, max(1, round(pct)), score
    return "C", 100, score


def top_langs(counts, n=5):
    total = sum(counts.values()) or 1
    items = sorted(counts.items(), key=lambda kv: -kv[1])[:n]
    out = []
    for i, (name, v) in enumerate(items):
        out.append((name, round(v * 100 / total), LANG_COLORS.get(name, FALLBACK[i % len(FALLBACK)]), v * 100 / total))
    return out


def md(d): return f"{d.strftime('%b')} {d.day}"
def md_range(r): return f"{md(r[0])} to {md(r[1])}" if r else "No active streak"
def tz_label(h):
    sign = "+" if h >= 0 else "-"; a = abs(h); m = int(round((a - int(a)) * 60))
    return f"UTC{sign}{int(a)}" + (f":{m:02d}" if m else "")


# ---------------------------------------------------------------- rendering
def render(s, login, tz_offset, display_name=None):
    cur, cur_r, best, best_r = streaks(s["days"])
    lvl, top_pct, _ = grade(s)
    o, a = [], None
    a = o.append
    W, H = 1170, 970
    a(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
      'font-family="Segoe UI, system-ui, -apple-system, Helvetica, Arial, sans-serif">')
    a('''<defs>
<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2a2160"/><stop offset=".35" stop-color="#14162f"/><stop offset=".75" stop-color="#0c1228"/><stop offset="1" stop-color="#0f2a44"/></linearGradient>
<linearGradient id="ring" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="#4fd1c5"/><stop offset=".5" stop-color="#60a5fa"/><stop offset="1" stop-color="#a78bfa"/></linearGradient>
<linearGradient id="bar" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#7c83f5"/><stop offset="1" stop-color="#4a41b8"/></linearGradient>
<linearGradient id="peak" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#5eead4"/><stop offset="1" stop-color="#6d8cf5"/></linearGradient>
<linearGradient id="num" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#c7c9ee"/></linearGradient>
<filter id="glow" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="5"/></filter>
</defs>''')
    a(f'<rect width="{W}" height="{H}" rx="28" fill="url(#bg)"/>')
    a(f'<rect x=".5" y=".5" width="{W-1}" height="{H-1}" rx="28" fill="none" stroke="#fff" stroke-opacity=".12"/>')
    a('<text x="41" y="52" font-size="25" font-weight="700" fill="#fff">GitHub stats</text>')
    a(f'<text x="41" y="76" font-size="13" fill="#9aa0c3">{escape(display_name or s["name"] or login)}</text>')

    def card(x, y, w, h, hl=False):
        a(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="24" fill="#fff" fill-opacity=".045" '
          f'stroke="{"#5fd6c8" if hl else "#fff"}" stroke-opacity="{".45" if hl else ".09"}"/>')

    # row 1: contributions / streaks
    card(41, 94, 300, 186)
    a('<text x="68" y="135" font-size="15" fill="#9aa0c3">Total contributions</text>')
    a(f'<text x="70" y="215" font-size="72" font-weight="700" letter-spacing="2" fill="url(#num)">{s["total_contribs"]:,}</text>')
    a(f'<text x="68" y="254" font-size="13" font-weight="600" fill="#5eead4">{md(s["created"])}, {s["created"].year} to present</text>')

    card(354, 94, 470, 186, True)
    cx, cy, r = 463, 188, 60
    frac = min(cur / best, 1) if best else 0
    ring = f'cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke-width="12"'
    a(f'<circle {ring} stroke="#fff" stroke-opacity=".08"/>')
    if frac > 0:
        dash = f'pathLength="100" stroke-dasharray="{frac*100:.2f} 100" transform="rotate(-90 {cx} {cy})" stroke-linecap="round"'
        a(f'<circle {ring} stroke="url(#ring)" opacity=".5" filter="url(#glow)" {dash}/>')
        a(f'<circle {ring} stroke="url(#ring)" {dash}/>')
        ang = math.radians(-90 + 360 * frac)
        a(f'<circle cx="{cx + r*math.cos(ang):.1f}" cy="{cy + r*math.sin(ang):.1f}" r="4" fill="#fff"/>')
    a(f'<text x="{cx}" y="{cy+14}" text-anchor="middle" font-size="40" font-weight="700" fill="url(#num)">{cur}</text>')
    a(f'<text x="{cx}" y="{cy+34}" text-anchor="middle" font-size="12" fill="#9aa0c3">days</text>')
    a('<text x="563" y="170" font-size="18" font-weight="700" fill="#fff">Current streak</text>')
    a(f'<text x="563" y="197" font-size="13" font-weight="600" fill="#5eead4">{md_range(cur_r)}</text>')
    note = "Matches the longest streak" if cur and cur == best else f"Longest streak: {best} days"
    a(f'<text x="563" y="222" font-size="13" fill="#9aa0c3">{note}</text>')

    card(843, 94, 295, 186)
    a('<text x="871" y="135" font-size="15" fill="#9aa0c3">Longest streak</text>')
    a(f'<text x="873" y="215" font-size="72" font-weight="700" fill="url(#num)">{best}</text>')
    a(f'<text x="{873 + 44*len(str(best)) + 12}" y="215" font-size="20" fill="#9aa0c3">days</text>')
    a(f'<text x="871" y="254" font-size="13" font-weight="600" fill="#5eead4">{md_range(best_r)}</text>')

    # row 2: developer stats (full width)
    card(41, 299, 1097, 170)
    a('<text x="68" y="337" font-size="16" font-weight="700" fill="#fff">Developer stats</text>')
    icons = {
        "star": '<path d="M9 1.5l2.4 5 5.4.7-4 3.8 1 5.4L9 13.8 4.2 16.4l1-5.4-4-3.8 5.4-.7z"/>',
        "clock": '<circle cx="9" cy="9" r="7.5"/><path d="M9 4.5V9l3 2"/>',
        "pr": '<circle cx="4" cy="3.5" r="2"/><circle cx="4" cy="14.5" r="2"/><circle cx="14" cy="14.5" r="2"/><path d="M4 5.5v7M14 12.5V7.5a2 2 0 0 0-2-2H9"/>',
        "issue": '<circle cx="9" cy="9" r="7.5"/><path d="M9 5v5"/><circle cx="9" cy="12.7" r=".6"/>',
        "repo": '<path d="M4 2.5h10v13H4zM4 12.5h10"/>',
    }
    rows = [("star", "Total Stars Earned:", s["stars"]),
            ("clock", "Total Commits (last year):", s["commits_year"]),
            ("pr", "Total PRs:", s["prs"]),
            ("issue", "Total Issues:", s["issues"]),
            ("repo", "Contributed to:", s["contributed_to"])]
    for i, (ic, label, val) in enumerate(rows):
        x0 = 68 + (0 if i < 3 else 531)
        y = 382 + (i if i < 3 else i - 3) * 30
        a(f'<g transform="translate({x0},{y-14})" fill="none" stroke="#a78bfa" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">{icons[ic]}</g>')
        a(f'<text x="{x0+36}" y="{y}" font-size="14" font-weight="700" fill="#4fd1b5">{label}</text>')
        a(f'<text x="{x0+352}" y="{y}" font-size="14" font-weight="700" fill="#4fd1b5">{val:,}</text>')

    # row 3: commits by hour
    off = 190
    hours = s["hours"]
    card(41, 299 + off, 1097, 196)
    a(f'<text x="68" y="{337+off}" font-size="16" font-weight="700" fill="#fff">Commits by hour</text>')
    a(f'<text x="1110" y="{337+off}" text-anchor="end" font-size="12" fill="#9aa0c3">{tz_label(tz_offset)}</text>')
    base = 462 + off
    mx = max(max(hours), 1)
    top = max(30, math.ceil(mx / 20) * 20)
    unit = 76 / top
    for v in (0, top // 2, top):
        y = base - v * unit
        a(f'<line x1="98" x2="1110" y1="{y:.1f}" y2="{y:.1f}" stroke="#fff" stroke-opacity=".07"/>')
        a(f'<text x="90" y="{y+4:.1f}" text-anchor="end" font-size="11" fill="#8a90b5">{v}</text>')
    bx = lambda i: 125 + i * 41.87
    best_i = max(range(22), key=lambda i: sum(hours[i:i+3]))
    if sum(hours) > 0:
        x1, x2 = bx(best_i) - 24, bx(best_i + 2) + 24
        a(f'<rect x="{x1:.1f}" y="{350+off}" width="{x2-x1:.1f}" height="116" rx="10" fill="#5eead4" fill-opacity=".1"/>')
        a(f'<text x="{(x1+x2)/2:.1f}" y="{366+off}" text-anchor="middle" font-size="11" font-weight="600" fill="#5eead4">Peak hours</text>')
    for i, v in enumerate(hours):
        h = max(v * unit, 3); y = base - h
        fill = "url(#peak)" if sum(hours) > 0 and best_i <= i < best_i + 3 else "url(#bar)"
        a(f'<rect x="{bx(i)-13:.1f}" y="{y:.1f}" width="26" height="{h:.1f}" rx="6" fill="{fill}"/>')
    for i in (0, 3, 6, 9, 12, 15, 18, 21, 23):
        a(f'<text x="{bx(i):.1f}" y="{482+off}" text-anchor="middle" font-size="11" fill="#8a90b5">{i:02d}</text>')

    # row 4: languages
    def lang_panel(x, title, langs, dot_x, label_x, pct_x, dcx):
        card(x, 515 + off, 540, 244)
        a(f'<text x="{x+27}" y="{554+off}" font-size="16" font-weight="700" fill="#fff">{title}</text>')
        for k, (n, p, c, _) in enumerate(langs):
            y = 598 + off + k * 30.3
            a(f'<circle cx="{dot_x}" cy="{y-4:.1f}" r="5" fill="{c}"/>')
            a(f'<text x="{label_x}" y="{y:.1f}" font-size="13" fill="#e6e8ff">{escape(n)}</text>')
            a(f'<text x="{pct_x}" y="{y:.1f}" text-anchor="end" font-size="13" fill="#9aa0c3">{p}%</text>')
        if not langs:
            a(f'<text x="{x+27}" y="{600+off}" font-size="13" fill="#9aa0c3">No data yet</text>'); return
        cy2, cum = 674 + off, 0
        for n, p, c, raw in langs + ([("Other", 0, "#475569", 100 - sum(l[3] for l in langs))] if sum(l[3] for l in langs) < 99.5 else []):
            seg = max(raw - 0.6, 0.1)
            a(f'<circle cx="{dcx}" cy="{cy2}" r="65" fill="none" stroke="{c}" stroke-width="27" pathLength="100" '
              f'stroke-dasharray="{seg:.2f} {100-seg:.2f}" stroke-dashoffset="{-cum:.2f}" transform="rotate(-90 {dcx} {cy2})"/>')
            cum += raw
        a(f'<text x="{dcx}" y="{cy2-8}" text-anchor="middle" font-size="24" font-weight="700" fill="#fff">{langs[0][1]}%</text>')
        a(f'<text x="{dcx}" y="{cy2+12}" text-anchor="middle" font-size="12" fill="#9aa0c3">{escape(langs[0][0])}</text>')

    def grade_panel(x):
        card(x, 515 + off, 540, 244)
        a(f'<text x="{x+27}" y="{554+off}" font-size="16" font-weight="700" fill="#fff">Grade</text>')
        gx, gy, gr = 443, 674 + off, 65
        gring = f'cx="{gx}" cy="{gy}" r="{gr}" fill="none" stroke-width="20"'
        gfrac = max(0.03, min(1, (100 - top_pct) / 100))
        a(f'<circle {gring} stroke="#fff" stroke-opacity=".1"/>')
        a(f'<circle {gring} stroke="url(#ring)" stroke-linecap="round" pathLength="100" stroke-dasharray="{gfrac*100:.2f} 100" transform="rotate(-90 {gx} {gy})"/>')
        a(f'<text x="{gx}" y="{gy+17}" text-anchor="middle" font-size="48" font-weight="700" fill="#4fd1b5">{lvl}</text>')
        a(f'<text x="{x+27}" y="{660+off}" font-size="36" font-weight="700" fill="#fff">Top {top_pct}%</text>')
        a(f'<text x="{x+27}" y="{690+off}" font-size="13" fill="#9aa0c3">Based on commits, PRs, issues,</text>')
        a(f'<text x="{x+27}" y="{708+off}" font-size="13" fill="#9aa0c3">reviews, stars and followers</text>')

    grade_panel(41)
    lang_panel(598, "Top languages by commit", top_langs(s["lang_commit"]), 631, 650, 855, 1000)
    a("</svg>")
    return "\n".join(o)


# ---------------------------------------------------------------- demo data
def demo():
    today = date.today(); days = {}
    for i in range(400):
        d = today - timedelta(days=i)
        days[d] = 0 if (i % 17 == 5 and i > 30) else (i * 7 % 5)
    for i in range(14): days[today - timedelta(days=i)] = 1 + i % 3
    return {"name": "Demo", "created": datetime(2024, 1, 3, tzinfo=timezone.utc), "total_contribs": sum(days.values()),
            "days": days, "stars": 210, "commits_year": 940, "reviews": 12, "prs": 249, "issues": 21,
            "contributed_to": 6, "followers": 18,
            "hours": [6,35,32,32,17,20,18,11,9,14,2,3,2,5,3,9,7,7,18,1,17,24,22,13],
            "lang_repo": {"Python": 21, "JavaScript": 11, "Jupyter Notebook": 7, "C++": 6, "HTML": 4, "CSS": 2},
            "lang_commit": {"Python": 520, "C++": 300, "JavaScript": 100, "TypeScript": 50, "Jupyter Notebook": 30}}


if __name__ == "__main__":
    tz_offset = float(os.environ.get("TZ_OFFSET_HOURS", "3"))
    out_path = os.environ.get("OUTPUT_PATH", "github-stats.svg")
    login = os.environ.get("GH_USERNAME", "WangilaWakhongola")
    if "--demo" in sys.argv:
        data = demo()
    else:
        token = os.environ.get("GH_TOKEN")
        if not token:
            sys.exit("Set GH_TOKEN (a personal access token) in the environment.")
        data = fetch(login, token, tz_offset)
    svg = render(data, login, tz_offset, os.environ.get("DISPLAY_NAME") or (login if "--demo" in sys.argv else None))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(svg)
    print(f"Wrote {out_path}")
