#!/usr/bin/env python3
"""Generate profile dashboard SVGs from GitHub's public GraphQL data."""

from __future__ import annotations

import html
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
OWNER = "MAFAZ9416"
API_URL = "https://api.github.com/graphql"
COLORS = ("#8B5CF6", "#22D3EE", "#A855F7", "#34D399", "#FBBF24", "#60A5FA")
FEATURED_PROJECTS = (("Progressly", "progressly"), ("VELTO Conversion", "velto"))
MAX_PROJECT_CARDS = 4
PROJECT_LINKS_START = "<!-- featured-project-links:start -->"
PROJECT_LINKS_END = "<!-- featured-project-links:end -->"
REPOSITORIES_QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    repositories(
      first: 100,
      after: $cursor,
      ownerAffiliations: OWNER,
      privacy: PUBLIC,
      isFork: false,
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      nodes {
        name
        url
        description
        updatedAt
        isArchived
        stargazerCount
        forkCount
        primaryLanguage { name }
        languages(first: 100, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name } }
        }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
CONTRIBUTIONS_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      totalIssueContributions
      totalPullRequestContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays { date contributionCount }
        }
      }
    }
  }
}
"""


def graphql(token: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    request_data = json.dumps({"query": query, "variables": variables}).encode()
    request = urllib.request.Request(
        API_URL,
        data=request_data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "MAFAZ9416-profile-dashboard",
        },
        method="POST",
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as error:
            if error.code in (429, 500, 502, 503, 504) and attempt < 2:
                delay = int(error.headers.get("Retry-After", "2"))
                time.sleep(min(delay, 30))
                continue
            if error.code == 403 and error.headers.get("X-RateLimit-Reset"):
                raise RuntimeError(
                    "GitHub API rate limit reached; retry after "
                    + error.headers["X-RateLimit-Reset"]
                ) from error
            raise RuntimeError(f"GitHub GraphQL request failed with HTTP {error.code}") from error
        except urllib.error.URLError as error:
            if attempt < 2:
                time.sleep(2**attempt)
                continue
            raise RuntimeError(f"Could not reach GitHub GraphQL API: {error.reason}") from error
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise RuntimeError("GitHub GraphQL returned invalid JSON") from error
    else:
        raise RuntimeError("GitHub GraphQL request failed after retries")

    if payload.get("errors"):
        messages = "; ".join(
            str(item.get("message", "Unknown GraphQL error"))
            for item in payload["errors"]
        )
        raise RuntimeError(f"GitHub GraphQL error: {messages}")
    return payload


def fetch_profile_data(token: str) -> dict[str, Any]:
    repositories: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        result = graphql(
            token,
            REPOSITORIES_QUERY,
            {"login": OWNER, "cursor": cursor},
        )
        user = result.get("data", {}).get("user")
        if not user:
            raise RuntimeError(f"GitHub user {OWNER} was not found")
        connection = user["repositories"]
        repositories.extend(connection["nodes"])
        page = connection["pageInfo"]
        if not page["hasNextPage"]:
            break
        cursor = page["endCursor"]
        if not cursor:
            raise RuntimeError("GitHub repository pagination returned no cursor")

    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=364)
    contributions = graphql(
        token,
        CONTRIBUTIONS_QUERY,
        {
            "login": OWNER,
            "from": datetime.combine(start, datetime_time.min, timezone.utc).isoformat(),
            "to": datetime.combine(
                today + timedelta(days=1), datetime_time.min, timezone.utc
            ).isoformat(),
        },
    )
    user = contributions.get("data", {}).get("user")
    if not user:
        raise RuntimeError(f"GitHub user {OWNER} was not found")
    collection = user["contributionsCollection"]
    calendar = collection["contributionCalendar"]
    days = [
        {
            "date": date.fromisoformat(day["date"]),
            "count": int(day["contributionCount"]),
        }
        for week in calendar["weeks"]
        for day in week["contributionDays"]
    ]
    days = [day for day in days if start <= day["date"] <= today]
    if not days or any(day["count"] < 0 for day in days):
        raise RuntimeError("GitHub returned invalid contribution calendar data")
    return {
        "repositories": repositories,
        "contribution_days": days,
        "contribution_total": int(calendar["totalContributions"]),
        "commits": int(collection["totalCommitContributions"]),
        "issues": int(collection["totalIssueContributions"]),
        "pull_requests": int(collection["totalPullRequestContributions"]),
        "start": start,
        "today": today,
    }


def aggregate_languages(repositories: list[dict[str, Any]]) -> dict[str, int]:
    totals: defaultdict[str, int] = defaultdict(int)
    for repository in repositories:
        for edge in repository["languages"]["edges"]:
            name = edge["node"]["name"]
            size = int(edge["size"])
            if name and size > 0:
                totals[name] += size
    return dict(totals)


def streak_lengths(days: list[dict[str, Any]]) -> tuple[int, int]:
    counts = {item["date"]: item["count"] for item in days}
    if not counts:
        return 0, 0
    current_day = max(counts)
    if counts[current_day] == 0:
        current_day -= timedelta(days=1)
    current = 0
    while counts.get(current_day, 0) > 0:
        current += 1
        current_day -= timedelta(days=1)

    longest = 0
    run = 0
    previous: date | None = None
    for item in sorted(days, key=lambda value: value["date"]):
        if item["count"] > 0 and (
            previous is None or item["date"] == previous + timedelta(days=1)
        ):
            run += 1
        elif item["count"] > 0:
            run = 1
        else:
            run = 0
        longest = max(longest, run)
        previous = item["date"]
    return current, longest


def svg_document(title: str, subtitle: str, content: str, height: int) -> str:
    safe_title = html.escape(title)
    safe_subtitle = html.escape(subtitle)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="{height}" viewBox="0 0 1200 {height}">
<defs>
  <linearGradient id="panel" x1="0" y1="0" x2="1" y2="1">
    <stop offset="0%" stop-color="#101725"/><stop offset="100%" stop-color="#090D15"/>
  </linearGradient>
  <radialGradient id="glow"><stop offset="0%" stop-color="#8B5CF6" stop-opacity=".16"/><stop offset="100%" stop-color="#8B5CF6" stop-opacity="0"/></radialGradient>
  <filter id="softGlow"><feGaussianBlur stdDeviation="9"/></filter>
</defs>
<rect width="1200" height="{height}" fill="#05070D"/>
<ellipse cx="600" cy="{height // 2}" rx="530" ry="{height // 2}" fill="url(#glow)"/>
<rect x="40" y="25" width="1120" height="{height - 50}" rx="24" fill="url(#panel)" stroke="#263040" stroke-width="1.5"/>
<rect x="40" y="25" width="1120" height="{height - 50}" rx="24" fill="#8B5CF6" opacity=".025" filter="url(#softGlow)"/>
<text x="70" y="68" fill="#A855F7" font-family="monospace" font-size="14" letter-spacing="3">{safe_subtitle}</text>
<text x="70" y="112" fill="#E6EDF3" font-family="Arial,sans-serif" font-size="30" font-weight="bold">{safe_title}</text>
{content}
</svg>
"""


def render_stats(data: dict[str, Any]) -> str:
    repositories = data["repositories"]
    values = [
        ("PUBLIC REPOSITORIES", len(repositories), "#C084FC"),
        ("STARS RECEIVED", sum(int(repo["stargazerCount"]) for repo in repositories), "#22D3EE"),
        ("FORKS", sum(int(repo["forkCount"]) for repo in repositories), "#A855F7"),
        ("PUBLIC COMMITS | 365D", data["commits"], "#22D3EE"),
        ("PUBLIC PULL REQUESTS | 365D", data["pull_requests"], "#C084FC"),
        ("PUBLIC ISSUES | 365D", data["issues"], "#22D3EE"),
    ]
    cards = []
    for index, (label, value, color) in enumerate(values):
        column = index % 3
        row = index // 3
        x = 70 + column * 355
        y = 145 + row * 145
        cards.append(
            f'<g><rect x="{x}" y="{y}" width="325" height="112" rx="18" fill="#0C1420" stroke="#263040"/>'
            f'<rect x="{x + 1}" y="{y + 1}" width="323" height="110" rx="18" fill="none" stroke="{color}" stroke-opacity=".4"/>'
            f'<text x="{x + 162}" y="{y + 37}" text-anchor="middle" fill="#94A3B8" font-family="monospace" font-size="12">{html.escape(label)}</text>'
            f'<text x="{x + 162}" y="{y + 82}" text-anchor="middle" fill="{color}" font-family="Arial,sans-serif" font-weight="bold" font-size="32">{value:,}</text></g>'
        )
    note = (
        '<text x="600" y="445" text-anchor="middle" fill="#64748B" font-family="monospace" font-size="12">'
        "PUBLIC, NON-FORK REPOSITORIES | CONTRIBUTION COUNTS OVER THE LAST 365 DAYS"
        "</text>"
    )
    return svg_document(
        "GitHub Statistics", "05 / VERIFIED PUBLIC ACTIVITY", "".join(cards) + note, 475
    )


def render_languages(languages: dict[str, int]) -> str:
    total = sum(languages.values())
    sorted_languages = sorted(languages.items(), key=lambda item: (-item[1], item[0]))
    top = sorted_languages[:5]
    if len(sorted_languages) > 5:
        top.append(("Other languages", sum(size for _, size in sorted_languages[5:])))
    content: list[str] = []
    if total == 0:
        content.append(
            '<text x="600" y="230" text-anchor="middle" fill="#94A3B8" font-family="monospace" font-size="16">No public repository language data is available yet.</text>'
        )
    else:
        for index, (name, size) in enumerate(top):
            y = 165 + index * 48
            percent = size * 100 / total
            color = COLORS[index % len(COLORS)]
            label = html.escape(name)
            content.append(
                f'<text x="85" y="{y + 17}" fill="#E6EDF3" font-family="Arial,sans-serif" font-size="16">{label}</text>'
                f'<rect x="340" y="{y}" width="610" height="20" rx="10" fill="#1E293B"/>'
                f'<rect x="340" y="{y}" width="{610 * percent / 100:.2f}" height="20" rx="10" fill="{color}"/>'
                f'<text x="1080" y="{y + 17}" text-anchor="end" fill="{color}" font-family="monospace" font-size="14">{percent:.1f}%</text>'
            )
        content.append(
            '<text x="600" y="435" text-anchor="middle" fill="#64748B" font-family="monospace" font-size="12">'
            "SHARE OF LANGUAGE BYTES ACROSS PUBLIC, NON-FORK REPOSITORIES | NOT TIME SPENT"
            "</text>"
        )
    return svg_document(
        "Repository Language Profile", "06 / GITHUB LANGUAGE DATA", "".join(content), 470
    )


def render_streak(data: dict[str, Any]) -> str:
    current, longest = streak_lengths(data["contribution_days"])
    current_label = f"{current} days"
    if current >= 365:
        current_label = "365+ days"
    items = [
        ("CURRENT STREAK", current_label, "#C084FC"),
        ("LONGEST STREAK | 365D", f"{longest} days", "#22D3EE"),
        ("CONTRIBUTIONS | 365D", f'{data["contribution_total"]:,}', "#A855F7"),
    ]
    cards = []
    for index, (label, value, color) in enumerate(items):
        x = 75 + index * 355
        cards.append(
            f'<g><rect x="{x}" y="165" width="325" height="135" rx="20" fill="#0C1420" stroke="#263040"/>'
            f'<rect x="{x + 1}" y="166" width="323" height="133" rx="20" fill="none" stroke="{color}" stroke-opacity=".4"/>'
            f'<text x="{x + 162}" y="210" text-anchor="middle" fill="#94A3B8" font-family="monospace" font-size="13">{html.escape(label)}</text>'
            f'<text x="{x + 162}" y="260" text-anchor="middle" fill="{color}" font-family="Arial,sans-serif" font-size="28" font-weight="bold">{html.escape(value)}</text></g>'
        )
    note = (
        '<text x="600" y="345" text-anchor="middle" fill="#64748B" font-family="monospace" font-size="12">'
        "STREAK = CONSECUTIVE CALENDAR DAYS WITH AT LEAST ONE PUBLIC CONTRIBUTION"
        "</text>"
    )
    return svg_document(
        "GitHub Streak Analytics", "07 / PUBLIC CONTRIBUTIONS", "".join(cards) + note, 390
    )


def render_contributions(data: dict[str, Any]) -> str:
    days = data["contribution_days"]
    counts = {item["date"]: item["count"] for item in days}
    first_sunday = min(counts) - timedelta(days=(min(counts).weekday() + 1) % 7)
    cell = 13
    gap = 4
    start_x = 112
    start_y = 180
    colors = ("#111824", "#3B2461", "#6D28D9", "#8B5CF6", "#22D3EE")
    shapes: list[str] = []
    month_labels: dict[int, str] = {}
    for day, count in sorted(counts.items()):
        offset = (day - first_sunday).days
        column, row = divmod(offset, 7)
        x = start_x + column * (cell + gap)
        y = start_y + row * (cell + gap)
        level = 0 if count == 0 else 1 if count < 2 else 2 if count < 5 else 3 if count < 10 else 4
        shapes.append(
            f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="{colors[level]}"><title>{day.isoformat()}: {count} public contributions</title></rect>'
        )
        if day.day == 1:
            month_labels[column] = day.strftime("%b").upper()
    for column, month in month_labels.items():
        shapes.append(
            f'<text x="{start_x + column * (cell + gap)}" y="164" fill="#94A3B8" font-family="monospace" font-size="11">{month}</text>'
        )
    for row, label in enumerate(("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")):
        shapes.append(
            f'<text x="65" y="{start_y + row * (cell + gap) + 11}" fill="#64748B" font-family="monospace" font-size="9">{label}</text>'
        )
    legend_x = 430
    for index, color in enumerate(colors):
        shapes.append(
            f'<rect x="{legend_x + index * 22}" y="340" width="14" height="14" rx="3" fill="{color}"/>'
        )
    shapes.append(
        '<text x="390" y="352" text-anchor="end" fill="#94A3B8" font-family="Arial,sans-serif" font-size="12">Less</text>'
        '<text x="555" y="352" fill="#94A3B8" font-family="Arial,sans-serif" font-size="12">More</text>'
        f'<text x="800" y="352" fill="#94A3B8" font-family="monospace" font-size="12">{data["contribution_total"]:,} public contributions in the last 365 days</text>'
    )
    shapes.append(
        '<text x="600" y="405" text-anchor="middle" fill="#64748B" font-family="monospace" font-size="12">'
        "DAILY COUNTS FROM GITHUB | PUBLIC ACTIVITY ONLY"
        "</text>"
    )
    return svg_document(
        "Contribution Graph", "09 / CONTRIBUTION ACTIVITY", "".join(shapes), 440
    )


def render_achievements(data: dict[str, Any], languages: dict[str, int]) -> str:
    repositories = data["repositories"]
    top_language = max(languages, key=languages.get) if languages else "Not available"
    milestones = [
        ("PUBLIC PROJECTS", f"{len(repositories):,}", "Non-fork repositories", "#A855F7"),
        (
            "STARS RECEIVED",
            f'{sum(int(repo["stargazerCount"]) for repo in repositories):,}',
            "Across public repositories",
            "#22D3EE",
        ),
        ("TOP LANGUAGE", top_language, "By repository language bytes", "#A855F7"),
    ]
    cards = []
    for index, (label, value, detail, color) in enumerate(milestones):
        x = 75 + index * 355
        font_size = 24 if len(value) < 15 else 18
        cards.append(
            f'<g><rect x="{x}" y="160" width="325" height="150" rx="20" fill="#111827" stroke="{color}" stroke-opacity=".55"/>'
            f'<circle cx="{x + 40}" cy="203" r="7" fill="{color}"/>'
            f'<text x="{x + 62}" y="208" fill="#94A3B8" font-family="monospace" font-size="12">{html.escape(label)}</text>'
            f'<text x="{x + 28}" y="258" fill="{color}" font-family="Arial,sans-serif" font-size="{font_size}" font-weight="bold">{html.escape(value)}</text>'
            f'<text x="{x + 28}" y="285" fill="#94A3B8" font-family="Arial,sans-serif" font-size="13">{html.escape(detail)}</text></g>'
        )
    note = (
        '<text x="600" y="350" text-anchor="middle" fill="#64748B" font-family="monospace" font-size="12">'
        "LIVE DEVELOPER MILESTONES | NOT OFFICIAL GITHUB ACHIEVEMENT BADGES"
        "</text>"
    )
    return svg_document(
        "Achievements & Milestones", "08 / PUBLIC REPOSITORY MILESTONES", "".join(cards) + note, 390
    )


def select_projects(
    repositories: list[dict[str, Any]],
) -> list[tuple[str, dict[str, Any] | None]]:
    by_name = {repo["name"].casefold(): repo for repo in repositories}
    projects: list[tuple[str, dict[str, Any] | None]] = []
    selected_names = {OWNER.casefold()}
    for label, repository_name in FEATURED_PROJECTS:
        projects.append((label, by_name.get(repository_name.casefold())))
        selected_names.add(repository_name.casefold())

    for repo in repositories:
        if len(projects) >= MAX_PROJECT_CARDS:
            break
        name = repo["name"]
        if (
            name.casefold() in selected_names
            or repo.get("isArchived")
            or not (repo.get("description") or repo.get("primaryLanguage"))
        ):
            continue
        projects.append((name, repo))
        selected_names.add(name.casefold())
    return projects


def render_projects(repositories: list[dict[str, Any]]) -> str:
    projects = select_projects(repositories)
    cards = []
    for index, (label, repository_name) in enumerate(projects):
        x = 65 + index % 2 * 555
        y = 150 + index // 2 * 215
        repo = repository_name
        border = "#8B5CF6" if index % 2 == 0 else "#22D3EE"
        if repo:
            name = html.escape(str(repo.get("name") or label)[:34])
            description = html.escape(
                str(repo.get("description") or "No repository description provided.")[:62]
            )
            language = (repo.get("primaryLanguage") or {}).get("name") or "No primary language"
            url = str(repo.get("url") or "")
            details = (
                f'<text x="{x + 28}" y="{y + 72}" fill="#E6EDF3" font-family="Arial,sans-serif" font-size="20" font-weight="bold">{name[:34]}</text>'
                f'<text x="{x + 28}" y="{y + 103}" fill="#94A3B8" font-family="Arial,sans-serif" font-size="13">{description[:62]}</text>'
                f'<text x="{x + 28}" y="{y + 137}" fill="#22D3EE" font-family="monospace" font-size="12">{html.escape(str(language))} | {int(repo.get("stargazerCount") or 0)} stars | {int(repo.get("forkCount") or 0)} forks</text>'
                f'<text x="{x + 28}" y="{y + 168}" fill="#C084FC" font-family="monospace" font-size="11">{html.escape(url[:62])}</text>'
            )
        else:
            details = (
                f'<text x="{x + 28}" y="{y + 76}" fill="#E6EDF3" font-family="Arial,sans-serif" font-size="20" font-weight="bold">{html.escape(label)}</text>'
                f'<text x="{x + 28}" y="{y + 111}" fill="#94A3B8" font-family="Arial,sans-serif" font-size="13">No public repository verified for this project.</text>'
                f'<text x="{x + 28}" y="{y + 146}" fill="#64748B" font-family="monospace" font-size="11">PROJECT CARD RETAINED | NO LINK OR METRICS</text>'
            )
        cards.append(
            f'<rect x="{x}" y="{y}" width="520" height="195" rx="20" fill="#111827" stroke="{border}" stroke-opacity=".6"/>'
            f'<text x="{x + 28}" y="{y + 31}" fill="{border}" font-family="monospace" font-size="11" letter-spacing="2">{html.escape(label.upper())}</text>'
            + details
        )
    rows = (len(projects) + 1) // 2
    note_y = 150 + rows * 215 + 30
    note = (
        f'<text x="600" y="{note_y}" text-anchor="middle" fill="#64748B" font-family="monospace" font-size="12">'
        "FEATURED PICKS + RECENT PUBLIC REPOSITORIES | LIVE DATA FROM GITHUB"
        "</text>"
    )
    return svg_document(
        "Featured Projects", "10 / PROJECT SHOWCASE", "".join(cards) + note, note_y + 35
    )


def update_project_links(repositories: list[dict[str, Any]]) -> str:
    readme_path = ROOT / "README.md"
    readme = readme_path.read_text(encoding="utf-8")
    if readme.count(PROJECT_LINKS_START) != 1 or readme.count(PROJECT_LINKS_END) != 1:
        raise RuntimeError("README project-link markers are missing or duplicated")
    start = readme.index(PROJECT_LINKS_START)
    end = readme.index(PROJECT_LINKS_END)
    if start >= end:
        raise RuntimeError("README project-link markers are out of order")

    links = []
    for _, repo in select_projects(repositories):
        if repo and repo.get("url"):
            name = html.escape(str(repo.get("name") or "Repository"))
            url = html.escape(str(repo["url"]), quote=True)
            links.append(f'<a href="{url}">{name}</a>')
    link_content = " | ".join(links) or "No verified public project repositories are available."
    section = (
        f"{PROJECT_LINKS_START}\n"
        f'<p align="center">{link_content}</p>\n'
        f"{PROJECT_LINKS_END}"
    )
    return readme[:start] + section + readme[end + len(PROJECT_LINKS_END):]


def write_outputs(data: dict[str, Any]) -> None:
    languages = aggregate_languages(data["repositories"])
    outputs = {
        ROOT / "README.md": update_project_links(data["repositories"]),
        ROOT / "assets" / "github-stats.svg": render_stats(data),
        ROOT / "assets" / "top-languages.svg": render_languages(languages),
        ROOT / "assets" / "streak.svg": render_streak(data),
        ROOT / "assets" / "achievements.svg": render_achievements(data, languages),
        ROOT / "assets" / "contributions.svg": render_contributions(data),
        ROOT / "assets" / "projects.svg": render_projects(data["repositories"]),
    }
    temporary: list[tuple[Path, Path]] = []
    try:
        for destination, content in outputs.items():
            handle = tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n", dir=destination.parent,
                prefix=f".{destination.name}.", suffix=".tmp", delete=False
            )
            temporary_path = Path(handle.name)
            with handle:
                handle.write(content)
            temporary.append((temporary_path, destination))
        for temporary_path, destination in temporary:
            os.replace(temporary_path, destination)
    finally:
        for temporary_path, _ in temporary:
            if temporary_path.exists():
                temporary_path.unlink()


def main() -> int:
    token = os.environ.get("GH_TOKEN")
    if not token:
        print("GH_TOKEN is required to fetch public contribution data.", file=sys.stderr)
        return 2
    try:
        data = fetch_profile_data(token)
        write_outputs(data)
    except (RuntimeError, KeyError, TypeError, ValueError) as error:
        print(f"Profile data generation failed: {error}", file=sys.stderr)
        return 1
    print("Updated dashboard SVGs and verified project links from GitHub public data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
