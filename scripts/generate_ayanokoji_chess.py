"""Generate Ayanokoji Chess Contribution Animation SVGs and Tsundere Stats SVGs.

Uses only Python standard library so it runs cleanly in GitHub Actions without
extra dependencies. Fetches live contributions (via GitHub GraphQL API when
GITHUB_TOKEN is present, or public contributions HTML fallback locally), plans
real chess piece moves (Queen, Rook, Bishop, Knight) to capture and delete
every active square, and writes dark + light animated SVGs plus live stats cards.
"""

from __future__ import annotations

import base64
import datetime as dt
import html
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

USERNAME = os.environ.get("GITHUB_USER", "dankakshat")
REPO_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = REPO_ROOT / "assets"

TOTAL_DURATION_S = 44.0

# Grid geometry inside 1120x340 canvas
GRID_X = 296
GRID_Y = 82
CELL_SIZE = 12.6
CELL_STEP = 15.0  # 53 * 15 = 795 -> ends at 1091 inside 1120

FILES = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0"
RANKS = "7654321"  # Row 0 (Sun) = 7 .. Row 6 (Sat) = 1

LEVEL_MAP = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}


@dataclass
class DayCell:
    col: int
    row: int
    date: str
    count: int
    level: int


@dataclass
class ChessMove:
    piece: str  # "Q", "R", "B", "N"
    src: tuple[int, int]
    dst: tuple[int, int]
    captured: list[tuple[int, int]]
    notation: str


def square_name(c: int, r: int) -> str:
    """Chess-style coordinate label for a 53x7 board square."""
    col_lbl = f"w{c + 1}"
    rank_lbl = RANKS[r] if 0 <= r < len(RANKS) else str(r + 1)
    return f"{col_lbl}{rank_lbl}"


def fetch_github_data(username: str, token: str | None) -> dict:
    """Fetch contributions and profile stats via GraphQL or public HTML fallback."""
    if token:
        query = """
        query($login: String!) {
          user(login: $login) {
            contributionsCollection {
              totalCommitContributions
              restrictedContributionsCount
              totalPullRequestContributions
              totalIssueContributions
              contributionCalendar {
                totalContributions
                weeks {
                  contributionDays {
                    date
                    contributionCount
                    contributionLevel
                  }
                }
              }
            }
            followers { totalCount }
            repositories(first: 100, ownerAffiliations: OWNER, isFork: false) {
              totalCount
              nodes {
                stargazerCount
                forkCount
                languages(first: 6, orderBy: {field: SIZE, direction: DESC}) {
                  edges {
                    size
                    node { name color }
                  }
                }
              }
            }
          }
        }
        """
        payload = json.dumps({"query": query, "variables": {"login": username}}).encode(
            "utf-8"
        )
        req = urllib.request.Request(
            "https://api.github.com/graphql",
            data=payload,
            headers={
                "Authorization": f"bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "ayanokoji-chess-contrib",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if "data" in data and data["data"].get("user"):
                return parse_graphql_user(data["data"]["user"])
        except Exception as exc:
            print(f"GraphQL fallback triggered: {exc}", file=sys.stderr)

    return fetch_public_fallback(username)


def parse_graphql_user(user: dict) -> dict:
    cc = user["contributionsCollection"]
    cal = cc["contributionCalendar"]
    cells: list[DayCell] = []
    for col_idx, week in enumerate(cal["weeks"]):
        for row_idx, day in enumerate(week["contributionDays"]):
            cells.append(
                DayCell(
                    col=col_idx,
                    row=row_idx,
                    date=day["date"],
                    count=int(day["contributionCount"]),
                    level=LEVEL_MAP.get(day["contributionLevel"], 0),
                )
            )

    lang_totals: dict[str, tuple[int, str]] = {}
    stars = 0
    forks = 0
    repos = user["repositories"]["nodes"]
    for repo in repos:
        stars += int(repo.get("stargazerCount", 0))
        forks += int(repo.get("forkCount", 0))
        for edge in repo.get("languages", {}).get("edges", []):
            name = edge["node"]["name"]
            color = edge["node"].get("color") or "#ff7eb6"
            size = int(edge["size"])
            prev_sz, _ = lang_totals.get(name, (0, color))
            lang_totals[name] = (prev_sz + size, color)

    top_langs = sorted(
        [(name, sz, col) for name, (sz, col) in lang_totals.items()],
        key=lambda x: x[1],
        reverse=True,
    )[:6]

    return {
        "total_contributions": int(cal["totalContributions"]),
        "commits": int(cc["totalCommitContributions"])
        + int(cc["restrictedContributionsCount"]),
        "prs": int(cc["totalPullRequestContributions"]),
        "issues": int(cc["totalIssueContributions"]),
        "stars": stars,
        "forks": forks,
        "repo_count": int(user["repositories"]["totalCount"]),
        "followers": int(user["followers"]["totalCount"]),
        "weeks": len(cal["weeks"]),
        "cells": cells,
        "top_langs": top_langs,
    }


def fetch_public_fallback(username: str) -> dict:
    """Parse GitHub's public contributions HTML calendar when no API token is set."""
    req = urllib.request.Request(
        f"https://github.com/users/{username}/contributions",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        page = resp.read().decode("utf-8", errors="replace")

    matches = re.findall(
        r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*data-level="(\d)"', page
    )
    parsed = sorted(
        [(dt.date.fromisoformat(d), int(lvl)) for d, lvl in matches],
        key=lambda x: x[0],
    )
    if not parsed:
        raise RuntimeError("Could not parse any contribution cells from GitHub HTML.")

    first_date = parsed[0][0]
    # GitHub contribution rows: Sunday=0 .. Saturday=6
    cells: list[DayCell] = []
    max_col = 0
    for d, lvl in parsed:
        row = (d.weekday() + 1) % 7
        col = (d - first_date).days // 7
        max_col = max(max_col, col)
        cells.append(
            DayCell(col=col, row=row, date=d.isoformat(), count=lvl * 3, level=lvl)
        )

    total_match = re.search(r"([\d,]+)\s+contributions?\s+in\s+the\s+last\s+year", page)
    total_contrib = (
        int(total_match.group(1).replace(",", ""))
        if total_match
        else sum(c.count for c in cells)
    )

    followers = 0
    repo_count = 0
    stars = 0
    lang_counts: dict[str, int] = {}
    try:
        prof_req = urllib.request.Request(
            f"https://github.com/{username}", headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(prof_req, timeout=12) as resp:
            prof_html = resp.read().decode("utf-8", errors="replace")
        fm = re.search(r"(\d+)\s*</span>\s*followers", prof_html)
        if fm:
            followers = int(fm.group(1))
        rm = re.search(r"Repositories.*?Counter[^>]*>(\d+)<", prof_html, re.DOTALL)
        if rm:
            repo_count = int(rm.group(1))

        repos_req = urllib.request.Request(
            f"https://github.com/{username}?tab=repositories",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(repos_req, timeout=12) as resp:
            repos_html = resp.read().decode("utf-8", errors="replace")
        for lang in re.findall(
            r'itemprop="programmingLanguage">([^<]+)<', repos_html
        ):
            lang_counts[lang.strip()] = lang_counts.get(lang.strip(), 0) + 1
        for st in re.findall(r'aria-label="(\d+)\s+stars?"', repos_html):
            stars += int(st)
    except Exception:
        pass

    top_langs = (
        sorted(
            [(name, cnt, "#ff7eb6") for name, cnt in lang_counts.items()],
            key=lambda x: x[1],
            reverse=True,
        )[:6]
        if lang_counts
        else [
            ("Python", 58, "#ff7eb6"),
            ("JavaScript", 18, "#ff4d6d"),
            ("HTML", 14, "#ffb3d9"),
            ("TypeScript", 10, "#f5b841"),
        ]
    )
    return {
        "total_contributions": total_contrib,
        "commits": total_contrib,
        "prs": 0,
        "issues": 0,
        "stars": stars,
        "forks": 0,
        "repo_count": repo_count or len(lang_counts),
        "followers": followers,
        "weeks": max_col + 1,
        "cells": cells,
        "top_langs": top_langs,
    }


def plan_chess_moves(cells: list[DayCell], num_weeks: int) -> list[ChessMove]:
    """Generate a sequence of legal chess moves that clears every active dot."""
    active: set[tuple[int, int]] = {(c.col, c.row) for c in cells if c.level > 0}
    if not active:
        return []

    # Start on the leftmost-highest active cell
    start = min(active, key=lambda sq: (sq[0], sq[1]))
    active.remove(start)
    cur = start
    moves: list[ChessMove] = []

    queen_dirs = [
        (1, 0),
        (-1, 0),
        (0, 1),
        (0, -1),
        (1, 1),
        (1, -1),
        (-1, 1),
        (-1, -1),
    ]
    knight_deltas = [
        (2, 1),
        (2, -1),
        (-2, 1),
        (-2, -1),
        (1, 2),
        (1, -2),
        (-1, 2),
        (-1, -2),
    ]

    def in_bounds(c: int, r: int) -> bool:
        return 0 <= c < num_weeks and 0 <= r < 7

    def ray_captures(
        src: tuple[int, int], dc: int, dr: int
    ) -> tuple[tuple[int, int] | None, list[tuple[int, int]]]:
        """Collect consecutive/reachable captures along a ray, stopping at furthest dot within 16 steps."""
        c, r = src
        hits: list[tuple[int, int]] = []
        last_hit: tuple[int, int] | None = None
        for step in range(1, max(num_weeks, 7)):
            nc, nr = c + dc * step, r + dr * step
            if not in_bounds(nc, nr):
                break
            if (nc, nr) in active:
                if step > 9 and len(hits) >= 2:
                    break
                if step > 12 and len(hits) >= 1:
                    break
                hits.append((nc, nr))
                last_hit = (nc, nr)
        return last_hit, hits

    step_num = 0
    while active:
        step_num += 1
        # Collect candidate Knight captures
        knight_hits: list[tuple[int, int]] = []
        for dc, dr in knight_deltas:
            nc, nr = cur[0] + dc, cur[1] + dr
            if in_bounds(nc, nr) and (nc, nr) in active:
                knight_hits.append((nc, nr))

        # Collect candidate Queen/Rook/Bishop line sweeps
        best_ray: tuple[float, tuple[int, int], list[tuple[int, int]], tuple[int, int]] | None = None
        for dc, dr in queen_dirs:
            end_sq, hits = ray_captures(cur, dc, dr)
            if not hits or end_sq is None:
                continue
            dist = max(abs(end_sq[0] - cur[0]), abs(end_sq[1] - cur[1]))
            # Prefer high capture-to-distance efficiency (dense local lines)
            score = len(hits) * 3.0 - dist * 0.28
            if best_ray is None or score > best_ray[0]:
                best_ray = (score, end_sq, hits, (dc, dr))

        # Periodically prefer a Knight L-leap so Knight forks stay visually prominent!
        use_knight = bool(knight_hits) and (
            best_ray is None
            or len(best_ray[2]) <= 1
            or (step_num % 4 == 0 and len(best_ray[2]) <= 3)
        )

        if use_knight:
            # Prefer knight square with most follow-up neighbors
            dst = max(
                knight_hits,
                key=lambda sq: sum(
                    1
                    for dc, dr in queen_dirs
                    if in_bounds(sq[0] + dc, sq[1] + dr)
                    and (sq[0] + dc, sq[1] + dr) in active
                ),
            )
            active.remove(dst)
            moves.append(
                ChessMove(
                    piece="N",
                    src=cur,
                    dst=dst,
                    captured=[dst],
                    notation=f"{step_num}. ♘x{square_name(*dst)}",
                )
            )
            cur = dst
            continue

        if best_ray is not None:
            _score, dst, hits, (dc, dr) = best_ray
            for h in hits:
                active.discard(h)
            if dc == 0 or dr == 0:
                piece = "Q" if len(hits) >= 4 else "R"
            else:
                piece = "Q" if len(hits) >= 4 else "B"
            sym = {"Q": "♕", "R": "♖", "B": "♗"}[piece]
            moves.append(
                ChessMove(
                    piece=piece,
                    src=cur,
                    dst=dst,
                    captured=hits,
                    notation=f"{step_num}. {sym}x{square_name(*dst)}",
                )
            )
            cur = dst
            continue

        # Fallback: no single 1-move capture from cur; reposition via at most 2 Queen moves
        target = min(
            active,
            key=lambda sq: abs(sq[0] - cur[0]) + abs(sq[1] - cur[1]) * 1.4,
        )
        mid_candidates = [(target[0], cur[1]), (cur[0], target[1])]
        mid = next(
            (m for m in mid_candidates if m != cur and m != target and in_bounds(*m)),
            (target[0], cur[1]),
        )
        # Reposition move
        re_piece = "R" if (mid[0] == cur[0] or mid[1] == cur[1]) else "Q"
        re_sym = "♖" if re_piece == "R" else "♕"
        moves.append(
            ChessMove(
                piece=re_piece,
                src=cur,
                dst=mid,
                captured=[],
                notation=f"{step_num}. {re_sym}{square_name(*mid)}",
            )
        )
        cur = mid

        # Immediate capture move from mid -> target (collect any along that ray!)
        step_num += 1
        dc = 0 if target[0] == cur[0] else (1 if target[0] > cur[0] else -1)
        dr = 0 if target[1] == cur[1] else (1 if target[1] > cur[1] else -1)
        ray_hits: list[tuple[int, int]] = []
        cc, cr = cur
        while (cc, cr) != target:
            cc += dc
            cr += dr
            if (cc, cr) in active:
                ray_hits.append((cc, cr))
                active.discard((cc, cr))
        cap_piece = "Q" if len(ray_hits) >= 3 else "R"
        cap_sym = "♕" if cap_piece == "Q" else "♖"
        moves.append(
            ChessMove(
                piece=cap_piece,
                src=cur,
                dst=target,
                captured=ray_hits,
                notation=f"{step_num}. {cap_sym}x{square_name(*target)}",
            )
        )
        cur = target

    return moves


def cell_xy(c: int, r: int) -> tuple[float, float]:
    """Top-left pixel coordinates for cell (c, r)."""
    return GRID_X + c * CELL_STEP, GRID_Y + r * CELL_STEP


def cell_center(c: int, r: int) -> tuple[float, float]:
    x, y = cell_xy(c, r)
    return x + CELL_SIZE / 2.0, y + CELL_SIZE / 2.0


def chess_piece_defs() -> str:
    """Crisp vector chess piece silhouettes centered at (0, 0) in a ~22x22 box."""
    return """
    <g id="piece-Q">
      <circle cx="0" cy="-9.5" r="2.1" class="piece-fill piece-stroke"/>
      <circle cx="-7.5" cy="-7" r="1.7" class="piece-fill piece-stroke"/>
      <circle cx="7.5" cy="-7" r="1.7" class="piece-fill piece-stroke"/>
      <path d="M-7,6 L-8.5,-5.5 L-3.2,-1.2 L0,-7.5 L3.2,-1.2 L8.5,-5.5 L7,6 Z" class="piece-fill piece-stroke"/>
      <rect x="-8" y="6" width="16" height="3.4" rx="1.2" class="piece-fill piece-stroke"/>
    </g>
    <g id="piece-R">
      <path d="M-7.5,-8.5 L-4.5,-8.5 L-4.5,-5.5 L-1.8,-5.5 L-1.8,-8.5 L1.8,-8.5 L1.8,-5.5 L4.5,-5.5 L4.5,-8.5 L7.5,-8.5 L7.5,-2.5 L5.5,-1 L5.5,5.8 L-5.5,5.8 L-5.5,-1 L-7.5,-2.5 Z" class="piece-fill piece-stroke"/>
      <rect x="-8" y="6" width="16" height="3.4" rx="1.2" class="piece-fill piece-stroke"/>
    </g>
    <g id="piece-B">
      <circle cx="0" cy="-9.5" r="2.0" class="piece-fill piece-stroke"/>
      <path d="M0,-7.2 C4.8,-4 6.2,1.2 4.4,5.8 L-4.4,5.8 C-6.2,1.2 -4.8,-4 0,-7.2 Z" class="piece-fill piece-stroke"/>
      <line x1="-2.2" y1="-2.2" x2="2.4" y2="2.2" stroke="#1a1218" stroke-width="1.5" stroke-linecap="round"/>
      <rect x="-7.5" y="6" width="15" height="3.3" rx="1.2" class="piece-fill piece-stroke"/>
    </g>
    <g id="piece-N">
      <path d="M-6.2,6 C-6.5,1.5 -4.2,-2 -1.6,-3.6 C-3.2,-3.2 -5.8,-2.5 -7.2,-3.6 C-7.8,-4.5 -6.2,-6.8 -3.5,-8.2 L-3.2,-10.4 L-0.4,-8.6 C4.4,-8.4 7.4,-4.2 6.6,2.2 L6.6,6 Z" class="piece-fill piece-stroke"/>
      <circle cx="-2.4" cy="-5.4" r="1.0" fill="#1a1218"/>
      <rect x="-8" y="6" width="16" height="3.4" rx="1.2" class="piece-fill piece-stroke"/>
    </g>
    """


def build_chess_svg(
    data: dict,
    moves: list[ChessMove],
    mode: str,
    portrait_b64: str,
) -> str:
    """Build complete animated SVG with Ayanokoji portrait and chess dot-clearing."""
    is_dark = mode == "dark"
    bg_card = "#0d1117" if is_dark else "#fff7fa"
    panel_bg = "#130d18" if is_dark else "#22121f"
    board_a = "#141824" if is_dark else "#f5e3ec"
    board_b = "#191f2e" if is_dark else "#ecd4e1"
    border_col = "#ff4d6d" if is_dark else "#e6396b"
    gold_col = "#f5b841"
    ticker_col = "#f5b841" if is_dark else "#a85d00"
    text_main = "#ffeef5" if is_dark else "#2b1222"
    text_muted = "#c89bb4" if is_dark else "#7a4460"
    hud_bg = "#17111e" if is_dark else "#fff0f6"

    dot_palette = (
        {
            0: "none",
            1: "#6b2140",
            2: "#a82c5c",
            3: "#e34682",
            4: "#ff7eb6",
        }
        if is_dark
        else {
            0: "none",
            1: "#f9b4d0",
            2: "#f072a6",
            3: "#e03e7d",
            4: "#b81d58",
        }
    )

    cells: list[DayCell] = data["cells"]
    num_weeks = max(53, int(data["weeks"]))
    total_active = sum(1 for c in cells if c.level > 0)

    # Map each captured square to exact hit percentage in [4.0%, 90.0%]
    hit_pct: dict[tuple[int, int], float] = {}
    move_times: list[tuple[float, float, float, ChessMove]] = []
    if moves:
        t_intro = 4.0
        t_end = 90.0
        span = t_end - t_intro
        n_moves = len(moves)
        for i, mv in enumerate(moves):
            t0 = t_intro + (i / n_moves) * span
            t1 = t_intro + ((i + 1) / n_moves) * span
            t_arrive = t0 + (t1 - t0) * 0.72
            move_times.append((t0, t_arrive, t1, mv))
            if mv.captured:
                # Distribute captures along the path between t0 and t_arrive
                sx, sy = mv.src
                dx, dy = mv.dst
                total_len = max(1, max(abs(dx - sx), abs(dy - sy)))
                for cap in mv.captured:
                    if mv.piece == "N":
                        frac = 0.98
                    else:
                        d_cap = max(abs(cap[0] - sx), abs(cap[1] - sy))
                        frac = min(0.98, max(0.15, d_cap / total_len))
                    hit_pct[cap] = t0 + (t_arrive - t0) * frac

    # Build CSS keyframes for dot clearing
    css_lines: list[str] = []
    cell_lookup = {(c.col, c.row): c for c in cells}

    for idx, c in enumerate(cells):
        if c.level <= 0:
            continue
        col_hex = dot_palette[c.level]
        t_hit = hit_pct.get((c.col, c.row), 89.5)
        t_flash = min(91.2, t_hit + 0.45)
        t_gone = min(92.0, t_hit + 1.25)
        css_lines.append(
            f"@keyframes d{idx}{{"
            f"0%,{t_hit:.2f}%{{fill:{col_hex};opacity:1}}"
            f"{t_flash:.2f}%{{fill:#ffe680;opacity:1}}"
            f"{t_gone:.2f}%,97%{{fill:{board_a};opacity:0.18}}"
            f"99.5%,100%{{fill:{col_hex};opacity:1}}"
            f"}}"
            f".d{idx}{{fill:{col_hex};animation:d{idx} {TOTAL_DURATION_S}s linear infinite}}"
        )

    # Moving chess piece position keyframes + stepped piece type switcher
    if move_times:
        first_cx, first_cy = cell_center(*move_times[0][3].src)
        first_piece = move_times[0][3].piece
        move_kf = [f"0%,4.00%{{transform:translate({first_cx:.1f}px,{first_cy:.1f}px)}}"]
        q_kf = [f"0%{{opacity:{1 if first_piece == 'Q' else 0}}}"]
        r_kf = [f"0%{{opacity:{1 if first_piece == 'R' else 0}}}"]
        b_kf = [f"0%{{opacity:{1 if first_piece == 'B' else 0}}}"]
        n_kf = [f"0%{{opacity:{1 if first_piece == 'N' else 0}}}"]

        for t0, t_arrive, t1, mv in move_times:
            sx, sy = cell_center(*mv.src)
            dx, dy = cell_center(*mv.dst)
            if mv.piece == "N":
                tm = (t0 + t_arrive) / 2.0
                mx, my = (sx + dx) / 2.0, min(sy, dy) - 16.0
                move_kf.append(
                    f"{t0:.2f}%{{transform:translate({sx:.1f}px,{sy:.1f}px) scale(1)}}"
                )
                move_kf.append(
                    f"{tm:.2f}%{{transform:translate({mx:.1f}px,{my:.1f}px) scale(1.24)}}"
                )
                move_kf.append(
                    f"{t_arrive:.2f}%,{t1:.2f}%{{transform:translate({dx:.1f}px,{dy:.1f}px) scale(1)}}"
                )
            else:
                move_kf.append(
                    f"{t0:.2f}%{{transform:translate({sx:.1f}px,{sy:.1f}px)}}"
                )
                move_kf.append(
                    f"{t_arrive:.2f}%,{t1:.2f}%{{transform:translate({dx:.1f}px,{dy:.1f}px)}}"
                )

            q_kf.append(f"{t0:.2f}%{{opacity:{1 if mv.piece == 'Q' else 0}}}")
            r_kf.append(f"{t0:.2f}%{{opacity:{1 if mv.piece == 'R' else 0}}}")
            b_kf.append(f"{t0:.2f}%{{opacity:{1 if mv.piece == 'B' else 0}}}")
            n_kf.append(f"{t0:.2f}%{{opacity:{1 if mv.piece == 'N' else 0}}}")

        move_kf.append(
            f"91%,100%{{transform:translate({first_cx:.1f}px,{first_cy:.1f}px)}}"
        )
        css_lines.append(
            "@keyframes piece_move{" + "".join(move_kf) + "}"
            "#active-piece{animation:piece_move "
            + f"{TOTAL_DURATION_S}s linear infinite}}"
        )
        for p_id, kf_list in [
            ("showQ", q_kf),
            ("showR", r_kf),
            ("showB", b_kf),
            ("showN", n_kf),
        ]:
            p_char = p_id[-1]
            kf_list.append("91%,100%{opacity:0}")
            init_op = 1 if p_char == first_piece else 0
            css_lines.append(
                f"@keyframes {p_id}{{{''.join(kf_list)}}}"
                f"#{p_id}{{opacity:{init_op};animation:{p_id} {TOTAL_DURATION_S}s step-end infinite}}"
            )

    # Tactical slash/trail beams & capture burst markers using pooled delay animation
    trail_elements: list[str] = []
    burst_elements: list[str] = []
    for i, (t0, t_arrive, _t1, mv) in enumerate(move_times):
        sx, sy = cell_center(*mv.src)
        dx, dy = cell_center(*mv.dst)
        delay_s = (t0 / 100.0) * TOTAL_DURATION_S
        if mv.piece == "N":
            mx, my = (sx + dx) / 2.0, min(sy, dy) - 18.0
            trail_elements.append(
                f'<path d="M{sx:.1f},{sy:.1f} Q{mx:.1f},{my:.1f} {dx:.1f},{dy:.1f}" '
                f'class="knight-arc" style="animation-delay:{delay_s:.2f}s"/>'
            )
        else:
            trail_elements.append(
                f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{dx:.1f}" y2="{dy:.1f}" '
                f'class="slash-beam" style="animation-delay:{delay_s:.2f}s"/>'
            )
        # Impact burst at destination
        hit_delay_s = (t_arrive / 100.0) * TOTAL_DURATION_S
        burst_elements.append(
            f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="9" class="hit-ring" '
            f'style="animation-delay:{hit_delay_s:.2f}s"/>'
        )

    # Algebraic move ticker (always visible from 0%, cycling smoothly across moves)
    ticker_items: list[str] = []
    if moves:
        css_lines.append(
            f"@keyframes tk_intro{{0%,3.99%{{opacity:1}}4.00%,100%{{opacity:0}}}}"
            f".tk_intro{{animation:tk_intro {TOTAL_DURATION_S}s step-end infinite}}"
        )
        ticker_items.append(
            f'<text x="312" y="254" class="mono-sm tk_intro" fill="{ticker_col}">0. Opening: Initializing tactical sweep on {total_active} targets...</text>'
        )
        sample_count = min(28, len(moves))
        for s_idx in range(sample_count):
            m_idx = min(
                len(moves) - 1, int(s_idx * len(moves) / sample_count)
            )
            t0 = move_times[m_idx][0]
            t_next = (
                move_times[
                    min(len(moves) - 1, int((s_idx + 1) * len(moves) / sample_count))
                ][0]
                if s_idx + 1 < sample_count
                else 91.0
            )
            mv = moves[m_idx]
            prev_mv = moves[m_idx - 1].notation if m_idx > 0 else "0. Opening"
            line_txt = f"{prev_mv}   •   {mv.notation}"
            kf_name = f"tk{s_idx}"
            css_lines.append(
                f"@keyframes {kf_name}{{0%,{max(0.0, t0 - 0.05):.2f}%{{opacity:0}}"
                f"{t0:.2f}%,{t_next - 0.05:.2f}%{{opacity:1}}"
                f"{t_next:.2f}%,100%{{opacity:0}}}}"
                f".{kf_name}{{opacity:0;animation:{kf_name} {TOTAL_DURATION_S}s step-end infinite}}"
            )
            ticker_items.append(
                f'<text x="312" y="254" class="mono-sm {kf_name}" fill="{ticker_col}">{html.escape(line_txt)}</text>'
            )
        css_lines.append(
            f"@keyframes tk_end{{0%,90.95%{{opacity:0}}91.00%,99.95%{{opacity:1}}100%{{opacity:0}}}}"
            f".tk_end{{opacity:0;animation:tk_end {TOTAL_DURATION_S}s step-end infinite}}"
        )
        ticker_items.append(
            f'<text x="312" y="254" class="mono-sm tk_end" fill="{ticker_col}">CHECKMATE // {len(moves)} moves executed • {total_active} targets cleared</text>'
        )

    # Month labels across top of board
    month_labels: list[str] = []
    seen_month = ""
    for col_idx in range(num_weeks):
        # Find any cell in this column
        col_cell = next((cell_lookup.get((col_idx, r)) for r in range(7) if (col_idx, r) in cell_lookup), None)
        if not col_cell:
            continue
        m_name = dt.date.fromisoformat(col_cell.date).strftime("%b")
        if m_name != seen_month:
            seen_month = m_name
            mx, _ = cell_xy(col_idx, 0)
            month_labels.append(
                f'<text x="{mx:.1f}" y="72" class="label-sm">{m_name}</text>'
            )

    # Rank labels (7..1)
    rank_labels = [
        f'<text x="{GRID_X - 11}" y="{GRID_Y + r * CELL_STEP + 10:.1f}" '
        f'text-anchor="end" class="label-xs">{RANKS[r]}</text>'
        for r in range(7)
    ]

    # Checkerboard tiles & contribution dots
    board_rects: list[str] = []
    dot_rects: list[str] = []
    for c in range(num_weeks):
        for r in range(7):
            x, y = cell_xy(c, r)
            tile_col = board_a if (c + r) % 2 == 0 else board_b
            board_rects.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{CELL_SIZE}" height="{CELL_SIZE}" '
                f'rx="2.4" fill="{tile_col}"/>'
            )
            idx = next(
                (i for i, cell in enumerate(cells) if cell.col == c and cell.row == r),
                None,
            )
            if idx is not None and cells[idx].level > 0:
                dot_rects.append(
                    f'<rect x="{x + 0.8:.1f}" y="{y + 0.8:.1f}" '
                    f'width="{CELL_SIZE - 1.6}" height="{CELL_SIZE - 1.6}" '
                    f'rx="2.6" class="d{idx}"/>'
                )

    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1120 340" width="100%" height="100%">
  <defs>
    <clipPath id="card-clip">
      <rect x="1" y="1" width="1118" height="338" rx="16"/>
    </clipPath>
    <clipPath id="ayanokoji-clip">
      <polygon points="0,0 278,0 250,340 0,340"/>
    </clipPath>
    <linearGradient id="slash-grad" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#ff4d6d"/>
      <stop offset="60%" stop-color="#ff9ebb"/>
      <stop offset="100%" stop-color="#ffe680"/>
    </linearGradient>
    <linearGradient id="bar-grad" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#ff4d6d"/>
      <stop offset="55%" stop-color="#ff7eb6"/>
      <stop offset="100%" stop-color="#f5b841"/>
    </linearGradient>
    <linearGradient id="portrait-fade" x1="65%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{bg_card}" stop-opacity="0"/>
      <stop offset="100%" stop-color="{bg_card}" stop-opacity="0.92"/>
    </linearGradient>
    {chess_piece_defs()}
  </defs>

  <style>
    .label-sm {{ font: 600 10.5px 'Segoe UI', system-ui, sans-serif; fill: {text_muted}; }}
    .label-xs {{ font: 600 9.5px 'Consolas', monospace; fill: {text_muted}; opacity: 0.72; }}
    .hud-title {{ font: 800 13px 'Segoe UI', system-ui, sans-serif; letter-spacing: 0.9px; fill: {text_main}; }}
    .hud-tag {{ font: 700 10.5px 'Consolas', monospace; fill: #ffb3d9; }}
    .mono-sm {{ font: 700 12px 'Consolas', monospace; }}
    .quote-txt {{ font: 700 11px 'Segoe UI', system-ui, sans-serif; fill: #ffe6f0; }}
    .piece-fill {{ fill: #fff6d6; }}
    .piece-stroke {{ stroke: #d4891c; stroke-width: 1.1; stroke-linejoin: round; }}

    @keyframes eye_glint {{
      0%, 16%, 24%, 58%, 66%, 100% {{ opacity: 0.12; transform: scale(0.7); }}
      20%, 62% {{ opacity: 1; transform: scale(1.25); }}
    }}
    .eye-glint {{
      transform-box: fill-box;
      transform-origin: center;
      animation: eye_glint 6s ease-in-out infinite;
    }}

    @keyframes beam_flash {{
      0% {{ opacity: 0; stroke-width: 1.5; }}
      0.7% {{ opacity: 0.95; stroke-width: 3.2; }}
      2.6% {{ opacity: 0; stroke-width: 0.8; }}
      100% {{ opacity: 0; }}
    }}
    .slash-beam {{
      stroke: url(#slash-grad);
      stroke-linecap: round;
      opacity: 0;
      animation: beam_flash {TOTAL_DURATION_S}s linear infinite;
    }}
    .knight-arc {{
      fill: none;
      stroke: #f5b841;
      stroke-dasharray: 5 3;
      stroke-linecap: round;
      opacity: 0;
      animation: beam_flash {TOTAL_DURATION_S}s linear infinite;
    }}

    @keyframes ring_pop {{
      0% {{ opacity: 0; stroke-width: 2.5; transform: scale(0.4); }}
      0.8% {{ opacity: 0.95; stroke-width: 2.2; transform: scale(1.15); }}
      2.2% {{ opacity: 0; stroke-width: 0.5; transform: scale(1.65); }}
      100% {{ opacity: 0; }}
    }}
    .hit-ring {{
      fill: none;
      stroke: #ffe680;
      opacity: 0;
      transform-box: fill-box;
      transform-origin: center;
      animation: ring_pop {TOTAL_DURATION_S}s ease-out infinite;
    }}

    @keyframes prog_fill {{
      0%, 4% {{ width: 0px; }}
      90%, 97% {{ width: 470px; }}
      99.5%, 100% {{ width: 0px; }}
    }}
    .prog-bar {{
      animation: prog_fill {TOTAL_DURATION_S}s linear infinite;
    }}

    @keyframes checkmate_flash {{
      0%, 89.5% {{ opacity: 0; }}
      91%, 96.5% {{ opacity: 1; }}
      98.5%, 100% {{ opacity: 0; }}
    }}
    .checkmate-banner {{
      opacity: 0;
      animation: checkmate_flash {TOTAL_DURATION_S}s ease-in-out infinite;
    }}

    @keyframes q_cycle_1 {{ 0%,45%{{opacity:1}} 46%,100%{{opacity:0}} }}
    @keyframes q_cycle_2 {{ 0%,45%{{opacity:0}} 46%,89%{{opacity:1}} 90%,100%{{opacity:0}} }}
    @keyframes q_cycle_3 {{ 0%,89%{{opacity:0}} 90%,99%{{opacity:1}} 100%{{opacity:0}} }}
    .qc1 {{ animation: q_cycle_1 {TOTAL_DURATION_S}s step-end infinite; }}
    .qc2 {{ opacity:0; animation: q_cycle_2 {TOTAL_DURATION_S}s step-end infinite; }}
    .qc3 {{ opacity:0; animation: q_cycle_3 {TOTAL_DURATION_S}s step-end infinite; }}

    {''.join(css_lines)}
  </style>

  <g clip-path="url(#card-clip)">
    <!-- Card background -->
    <rect x="0" y="0" width="1120" height="340" fill="{bg_card}"/>

    <!-- Left Panel: Ayanokoji Anime Mastermind Portrait -->
    <g clip-path="url(#ayanokoji-clip)">
      <rect x="0" y="0" width="278" height="340" fill="{panel_bg}"/>
      <image href="data:image/jpeg;base64,{portrait_b64}" x="0" y="-2" width="272" height="344" preserveAspectRatio="xMidYMid slice"/>
      <rect x="180" y="0" width="98" height="340" fill="url(#portrait-fade)"/>

      <!-- Dramatic Anime Speedlines -->
      <line x1="252" y1="0" x2="274" y2="140" stroke="#f5b841" stroke-opacity="0.22" stroke-width="1.5"/>
      <line x1="264" y1="60" x2="244" y2="290" stroke="#ff4d6d" stroke-opacity="0.28" stroke-width="1.5"/>

      <!-- Golden Eye Glints aligned on Ayanokoji's eyes -->
      <g class="eye-glint">
        <path d="M113.6,80 L115,87 L122,88.4 L115,89.8 L113.6,96.8 L112.2,89.8 L105.2,88.4 L112.2,87 Z" fill="#ffe885"/>
        <circle cx="113.6" cy="88.4" r="3" fill="#ffffff" fill-opacity="0.8"/>
      </g>
      <g class="eye-glint">
        <path d="M156.8,80 L158.2,87 L165.2,88.4 L158.2,89.8 L156.8,96.8 L155.4,89.8 L148.4,88.4 L155.4,87 Z" fill="#ffe885"/>
        <circle cx="156.8" cy="88.4" r="3" fill="#ffffff" fill-opacity="0.8"/>
      </g>

      <!-- Top White Room Badge -->
      <rect x="12" y="12" width="166" height="22" rx="6" fill="#240e1d" fill-opacity="0.86" stroke="{border_col}" stroke-width="1.2"/>
      <text x="20" y="27" class="hud-tag">WHITE ROOM // CHESS</text>

      <!-- Bottom Anime Dialogue Strip -->
      <rect x="10" y="280" width="234" height="48" rx="8" fill="#130b17" fill-opacity="0.90" stroke="{gold_col}" stroke-opacity="0.7" stroke-width="1.2"/>
      <text x="20" y="298" font-family="Segoe UI, sans-serif" font-weight="800" font-size="10.5" fill="{gold_col}">AYANOKOJI KIYOTAKA  •  綾小路</text>
      <text x="20" y="317" class="quote-txt qc1">"Scanning every dot on the board."</text>
      <text x="20" y="317" class="quote-txt qc2">"All commits are merely pieces."</text>
      <text x="20" y="317" class="quote-txt qc3">"Checkmate. Not a single dot left."</text>
    </g>

    <!-- Diagonal anime divider slash -->
    <line x1="278" y1="0" x2="250" y2="340" stroke="{border_col}" stroke-width="3"/>
    <line x1="283" y1="0" x2="255" y2="340" stroke="{gold_col}" stroke-opacity="0.65" stroke-width="1.2"/>

    <!-- Top Right HUD Header -->
    <rect x="296" y="16" width="795" height="34" rx="8" fill="{hud_bg}" stroke="{border_col}" stroke-opacity="0.35" stroke-width="1"/>
    <text x="312" y="38" class="hud-title">TACTICAL CONTRIBUTION CHESSBOARD</text>
    <rect x="784" y="22" width="296" height="22" rx="6" fill="#ff4d6d" fill-opacity="0.18" stroke="{border_col}" stroke-opacity="0.65" stroke-width="1"/>
    <text x="932" y="37" text-anchor="middle" class="mono-sm" fill="{text_main}">{data['total_contributions']:,} CONTRIBUTIONS • {total_active} ACTIVE DAYS</text>

    <!-- Month & Rank Headers -->
    {''.join(month_labels)}
    {''.join(rank_labels)}

    <!-- Chessboard Tiles + Contribution Dots -->
    <g>
      {''.join(board_rects)}
      {''.join(dot_rects)}
    </g>

    <!-- Tactical Move Slash Trails & Capture Rings -->
    <g>
      {''.join(trail_elements)}
      {''.join(burst_elements)}
    </g>

    <!-- Active Moving White-Gold Chess Piece -->
    <g id="active-piece">
      <circle cx="0" cy="0" r="14" fill="#f5b841" fill-opacity="0.22"/>
      <g id="showQ"><use href="#piece-Q"/></g>
      <g id="showR"><use href="#piece-R"/></g>
      <g id="showB"><use href="#piece-B"/></g>
      <g id="showN"><use href="#piece-N"/></g>
    </g>

    <!-- CHECKMATE Dramatic Anime Cut-In Banner -->
    <g class="checkmate-banner">
      <rect x="296" y="102" width="795" height="64" rx="8" fill="#180a16" fill-opacity="0.90" stroke="{gold_col}" stroke-width="2"/>
      <text x="693" y="131" text-anchor="middle" font-family="Segoe UI, sans-serif" font-weight="900" font-size="22" letter-spacing="3" fill="{gold_col}">チェックメイト  //  CHECKMATE</text>
      <text x="693" y="153" text-anchor="middle" font-family="Consolas, monospace" font-weight="700" font-size="12" fill="#ffb3d9">BOARD CLEARED IN {len(moves)} CALCULATED MOVES  •  0 TARGETS REMAINING</text>
    </g>

    <!-- Bottom Tactical Move Log & Progress Bar -->
    <rect x="296" y="216" width="795" height="106" rx="10" fill="{hud_bg}" stroke="{border_col}" stroke-opacity="0.35" stroke-width="1"/>
    <text x="312" y="236" class="label-sm">LIVE MOVE SEQUENCE</text>
    <text x="1074" y="236" text-anchor="end" class="label-sm">PIECES: ♕ QUEEN  •  ♖ ROOK  •  ♗ BISHOP  •  ♘ KNIGHT</text>
    {''.join(ticker_items)}

    <!-- Progress track -->
    <text x="312" y="284" class="label-sm">BOARD ELIMINATION PROGRESS</text>
    <rect x="312" y="294" width="470" height="10" rx="5" fill="{board_b}"/>
    <rect x="312" y="294" width="0" height="10" rx="5" fill="url(#bar-grad)" class="prog-bar"/>
    <text x="802" y="303" class="mono-sm" fill="{text_muted}">TARGET: {total_active} DOTS  •  LOOP: {int(TOTAL_DURATION_S)}s</text>
  </g>

  <!-- Outer Crisp Frame -->
  <rect x="1.5" y="1.5" width="1117" height="337" rx="16" fill="none" stroke="{border_col}" stroke-opacity="0.72" stroke-width="2"/>
</svg>
"""
    return svg


def build_tsundere_stats_svg(data: dict, mode: str) -> str:
    """Build a crisp live Tsundere GitHub Stats + Top Languages SVG card."""
    is_dark = mode == "dark"
    bg = "#0d1117" if is_dark else "#fff7fa"
    card_bg = "#16101c" if is_dark else "#ffffff"
    border = "#ff4d6d" if is_dark else "#e6396b"
    title_col = "#ff7eb6" if is_dark else "#d6285e"
    text_col = "#ffeef5" if is_dark else "#2b1222"
    muted = "#c89bb4" if is_dark else "#7a4460"
    track = "#26182f" if is_dark else "#f5dce7"

    langs = data.get("top_langs") or [("Python", 100, "#ff7eb6")]
    total_sz = max(1, sum(sz for _, sz, _ in langs))

    lang_rects: list[str] = []
    lang_labels: list[str] = []
    bar_x = 590
    bar_w = 460
    cur_bx = bar_x
    for idx, (name, sz, col) in enumerate(langs):
        pct = sz / total_sz
        seg_w = max(4.0, bar_w * pct) if idx < len(langs) - 1 else max(0.0, bar_x + bar_w - cur_bx)
        accent_palette = ["#ff4d6d", "#ff7eb6", "#f5b841", "#c77dff", "#ff9ebb", "#72efdd"]
        fill_col = accent_palette[idx % len(accent_palette)]
        lang_rects.append(
            f'<rect x="{cur_bx:.1f}" y="76" width="{seg_w:.1f}" height="12" fill="{fill_col}"/>'
        )
        cur_bx += seg_w

        row_y = 118 + (idx // 2) * 28
        col_x = 590 + (idx % 2) * 235
        lang_labels.append(
            f'<circle cx="{col_x + 6}" cy="{row_y - 4}" r="5" fill="{fill_col}"/>'
            f'<text x="{col_x + 18}" y="{row_y}" font-family="Segoe UI, sans-serif" font-weight="700" font-size="13.5" fill="{text_col}">{html.escape(name)} <tspan fill="{muted}">{pct * 100:.1f}%</tspan></text>'
        )

    stats_rows = [
        ("Total Contributions (1y)", f"{data['total_contributions']:,}"),
        ("Commits Logged", f"{data['commits']:,}"),
        ("Repositories Owned", f"{data['repo_count']:,}"),
        ("Stars &amp; Followers", f"{data['stars']} ★  /  {data['followers']} followers"),
    ]
    stat_svg = []
    for idx, (lbl, val) in enumerate(stats_rows):
        y = 92 + idx * 27
        stat_svg.append(
            f'<text x="48" y="{y}" font-family="Segoe UI, sans-serif" font-weight="600" font-size="13.5" fill="{muted}">{lbl}</text>'
            f'<text x="515" y="{y}" text-anchor="end" font-family="Consolas, monospace" font-weight="700" font-size="14.5" fill="{text_col}">{html.escape(val)}</text>'
        )

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1120 212" width="100%" height="100%">
  <rect x="0" y="0" width="1120" height="212" rx="16" fill="{bg}"/>
  <!-- Left Card: Tsundere GitHub Stats -->
  <rect x="16" y="14" width="528" height="184" rx="12" fill="{card_bg}" stroke="{border}" stroke-opacity="0.55" stroke-width="1.5"/>
  <text x="48" y="48" font-family="Segoe UI, sans-serif" font-weight="800" font-size="16" fill="{title_col}">TSUNDERE DEV STATS  //  @DANKAKSHAT</text>
  <line x1="48" y1="60" x2="515" y2="60" stroke="{border}" stroke-opacity="0.3" stroke-width="1"/>
  {''.join(stat_svg)}

  <!-- Right Card: Most Used Languages -->
  <rect x="562" y="14" width="542" height="184" rx="12" fill="{card_bg}" stroke="{border}" stroke-opacity="0.55" stroke-width="1.5"/>
  <text x="590" y="48" font-family="Segoe UI, sans-serif" font-weight="800" font-size="16" fill="{title_col}">MOST USED LANGUAGES  //  NOT LIKE I CARE!</text>
  <clipPath id="bar-clip"><rect x="590" y="76" width="460" height="12" rx="6"/></clipPath>
  <rect x="590" y="76" width="460" height="12" rx="6" fill="{track}"/>
  <g clip-path="url(#bar-clip)">
    {''.join(lang_rects)}
  </g>
  {''.join(lang_labels)}
</svg>
"""


def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("GITHUB_TOKEN") or None
    data = fetch_github_data(USERNAME, token)
    moves = plan_chess_moves(data["cells"], int(data["weeks"]))

    portrait_path = ASSETS_DIR / "ayanokoji-cutin.jpg"
    if not portrait_path.exists():
        raise FileNotFoundError(f"Missing portrait: {portrait_path}")
    portrait_b64 = base64.b64encode(portrait_path.read_bytes()).decode("ascii")

    for mode in ("dark", "light"):
        chess_svg = build_chess_svg(data, moves, mode, portrait_b64)
        ET.fromstring(chess_svg)
        (ASSETS_DIR / f"ayanokoji-chess-{mode}.svg").write_text(
            chess_svg, encoding="utf-8"
        )
        stats_svg = build_tsundere_stats_svg(data, mode)
        ET.fromstring(stats_svg)
        (ASSETS_DIR / f"tsundere-stats-{mode}.svg").write_text(
            stats_svg, encoding="utf-8"
        )

    print(
        f"Generated Ayanokoji chess SVGs ({len(moves)} chess moves across "
        f"{sum(1 for c in data['cells'] if c.level > 0)} active dots, "
        f"{data['total_contributions']} total contributions)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
