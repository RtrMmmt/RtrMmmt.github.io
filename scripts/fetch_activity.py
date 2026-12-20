import json
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import requests

GITHUB_USERS = ["RtrMmmt", "r-mammoto"]
GITLAB_USER = "r-mammoto"
GITLAB_BASE_URL = "https://gitlab.arm.com"
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")

os.makedirs("assets", exist_ok=True)
os.makedirs("data", exist_ok=True)

daily_counts = defaultdict(int)
activities = []
gitlab_project_cache = {}


def fetch_github_calendar(username: str) -> bool:
    query = """
    query($login: String!) {
      user(login: $login) {
        contributionsCollection {
          contributionCalendar {
            weeks {
              contributionDays { date contributionCount }
            }
          }
        }
      }
    }
    """
    headers = {"Authorization": f"Bearer {GH_TOKEN}"} if GH_TOKEN else {}
    try:
        res = requests.post(
            "https://api.github.com/graphql",
            json={"query": query, "variables": {"login": username}},
            headers=headers,
            timeout=15,
        )
        res.raise_for_status()
        data = res.json()
        weeks = (
            data.get("data", {})
            .get("user", {})
            .get("contributionsCollection", {})
            .get("contributionCalendar", {})
            .get("weeks", [])
        )
        for w in weeks:
            for d in w["contributionDays"]:
                daily_counts[d["date"]] += d["contributionCount"]
        return True
    except Exception as exc:
        print(f"[WARN] GitHub calendar fetch failed ({username}): {exc}")
        return False


def fetch_github_events(username: str):
    headers = {"Authorization": f"Bearer {GH_TOKEN}"} if GH_TOKEN else {}
    try:
        res = requests.get(
            f"https://api.github.com/users/{username}/events/public?per_page=100",
            headers=headers,
            timeout=15,
        )
        res.raise_for_status()
    except Exception as exc:
        print(f"[WARN] GitHub events fetch failed ({username}): {exc}")
        return

    for e in res.json():
        etype = e.get("type")
        repo = e.get("repo", {}).get("name", "")
        payload = e.get("payload", {})
        created = e.get("created_at", "")

        if etype == "PullRequestEvent":
            pr = payload.get("pull_request", {})
            activities.append({
                "source": "GitHub",
                "action": f"PR {payload.get('action', '')}".strip(),
                "title": pr.get("title") or f"PR #{pr.get('number', '')}",
                "repo": repo,
                "url": pr.get("html_url") or f"https://github.com/{repo}",
                "date": created,
            })
        elif etype == "IssuesEvent":
            issue = payload.get("issue", {})
            activities.append({
                "source": "GitHub",
                "action": f"Issue {payload.get('action', '')}".strip(),
                "title": issue.get("title") or f"Issue #{issue.get('number', '')}",
                "repo": repo,
                "url": issue.get("html_url") or f"https://github.com/{repo}",
                "date": created,
            })
        elif etype in ("IssueCommentEvent", "PullRequestReviewCommentEvent"):
            target = payload.get("issue") or payload.get("pull_request") or {}
            comment = payload.get("comment", {})
            activities.append({
                "source": "GitHub",
                "action": "Commented",
                "title": target.get("title") or "(comment)",
                "repo": repo,
                "url": comment.get("html_url") or target.get("html_url") or f"https://github.com/{repo}",
                "date": created,
            })


def get_gitlab_project(project_id: int) -> dict:
    if not project_id:
        return {"name": "GitLab", "web_url": f"{GITLAB_BASE_URL}/{GITLAB_USER}"}
    if project_id in gitlab_project_cache:
        return gitlab_project_cache[project_id]
    try:
        res = requests.get(f"{GITLAB_BASE_URL}/api/v4/projects/{project_id}", timeout=10)
        res.raise_for_status()
        p = res.json()
        info = {
            "name": p.get("path_with_namespace", f"Project #{project_id}"),
            "web_url": p.get("web_url", f"{GITLAB_BASE_URL}/{GITLAB_USER}"),
        }
    except Exception:
        info = {
            "name": f"Project #{project_id}",
            "web_url": f"{GITLAB_BASE_URL}/{GITLAB_USER}",
        }
    gitlab_project_cache[project_id] = info
    return info


def fetch_gitlab_data(username: str) -> bool:
    cal_ok = False
    try:
        cal_res = requests.get(f"{GITLAB_BASE_URL}/users/{username}/calendar.json", timeout=15)
        cal_res.raise_for_status()
        for date_str, count in cal_res.json().items():
            daily_counts[date_str] += count
        cal_ok = True
    except Exception as exc:
        print(f"[WARN] GitLab calendar fetch failed ({username}): {exc}")

    try:
        ev_res = requests.get(
            f"{GITLAB_BASE_URL}/api/v4/users/{username}/events?per_page=100",
            timeout=15,
        )
        ev_res.raise_for_status()
        for e in ev_res.json():
            target_type = e.get("target_type") or ""
            if target_type not in ("MergeRequest", "Issue", "Note", "DiffNote"):
                continue

            proj = get_gitlab_project(e.get("project_id"))
            web_url = proj["web_url"]
            iid = e.get("target_iid")
            action_raw = e.get("action_name", "")

            if target_type == "MergeRequest" and iid:
                url = f"{web_url}/-/merge_requests/{iid}"
                action = f"MR {action_raw}".strip()
            elif target_type == "Issue" and iid:
                url = f"{web_url}/-/issues/{iid}"
                action = f"Issue {action_raw}".strip()
            elif target_type in ("Note", "DiffNote"):
                note = e.get("note", {})
                ntype = note.get("noteable_type")
                niid = note.get("noteable_iid")
                nid = note.get("id")
                if ntype == "MergeRequest" and niid:
                    url = f"{web_url}/-/merge_requests/{niid}#note_{nid}"
                elif ntype == "Issue" and niid:
                    url = f"{web_url}/-/issues/{niid}#note_{nid}"
                else:
                    url = web_url
                action = "Commented"
            else:
                url = web_url
                action = f"{target_type} {action_raw}".strip()

            activities.append({
                "source": "GitLab",
                "action": action,
                "title": e.get("target_title") or "(activity)",
                "repo": proj["name"],
                "url": url,
                "date": e.get("created_at", ""),
            })
    except Exception as exc:
        print(f"[WARN] GitLab events fetch failed ({username}): {exc}")

    return cal_ok


def generate_heatmap_svg(counts: dict, output_path: str) -> int:
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=364)
    start -= timedelta(days=(start.weekday() + 1) % 7)

    cell, gap = 11, 3
    step = cell + gap
    colors = ["#161b22", "#0e4429", "#006d32", "#26a641", "#39d353"]

    def get_color(n: int) -> str:
        if n == 0:
            return colors[0]
        if n <= 2:
            return colors[1]
        if n <= 5:
            return colors[2]
        if n <= 9:
            return colors[3]
        return colors[4]

    rects = []
    total = 0
    cur = start
    col = 0
    while cur <= today:
        row = (cur.weekday() + 1) % 7
        c = counts.get(cur.isoformat(), 0)
        total += c
        x, y = col * step, row * step
        rects.append(
            f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="2.5" fill="{get_color(c)}">'
            f'<title>{cur.isoformat()}: {c} contributions</title></rect>'
        )
        if row == 6:
            col += 1
        cur += timedelta(days=1)

    width = (col + 1) * step - gap
    height = 7 * step - gap
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">\n'
        + "\n".join(rects)
        + "\n</svg>"
    )
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(svg)
    return total


if __name__ == "__main__":
    fetched_any_cal = False
    for user in GITHUB_USERS:
        if fetch_github_calendar(user):
            fetched_any_cal = True
        fetch_github_events(user)
    if fetch_gitlab_data(GITLAB_USER):
        fetched_any_cal = True

    total_contribs = 0
    if fetched_any_cal:
        total_contribs = generate_heatmap_svg(daily_counts, "assets/heatmap.svg")

    if activities or fetched_any_cal:
        activities.sort(key=lambda x: x["date"], reverse=True)

        # 同じリポジトリ・同じタイトルの重複を最新1件にまとめる
        seen = set()
        deduped = []
        for act in activities:
            key = (act["repo"], act["title"])
            if key in seen:
                continue
            seen.add(key)
            deduped.append(act)

        payload = {
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "total_contributions": total_contribs,
            "activities": deduped[:10],  # 10件にするとさらにすっきりします
        }
        with open("data/activity.json", "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)