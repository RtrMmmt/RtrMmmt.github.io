import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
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
            raw_action = payload.get("action", "")
            if raw_action == "closed":
                action = "Merged" if pr.get("merged") else "Closed"
            else:
                action = f"PR {raw_action}".strip()
            activities.append({
                "source": "GitHub",
                "action": action,
                "title": pr.get("title") or f"PR #{pr.get('number', '')}",
                "repo": repo,
                "url": pr.get("html_url") or f"https://github.com/{repo}",
                "date": created,
            })
        elif etype == "IssuesEvent":
            issue = payload.get("issue", {})
            raw_action = payload.get("action", "")
            action = "Closed" if raw_action == "closed" else f"Issue {raw_action}".strip()
            activities.append({
                "source": "GitHub",
                "action": action,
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
                if action_raw == "accepted":
                    action = "Merged"
                elif action_raw == "closed":
                    action = "Closed"
                else:
                    action = f"MR {action_raw}".strip()
            elif target_type == "Issue" and iid:
                url = f"{web_url}/-/issues/{iid}"
                action = "Closed" if action_raw == "closed" else f"Issue {action_raw}".strip()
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

def fetch_closed_and_merged(items: list) -> list:
    gh_headers = {"Authorization": f"Bearer {GH_TOKEN}"} if GH_TOKEN else {}
    gh_re = re.compile(r"^https://github\.com/([^/]+/[^/]+)/(pull|issues)/(\d+)")
    gl_re = re.compile(rf"^{re.escape(GITLAB_BASE_URL)}/(.+?)/-/(merge_requests|issues)/(\d+)")

    checked_urls = set()
    extra = []

    for act in items:
        if "opened" not in (act.get("action") or "").lower():
            continue

        url = act.get("url") or ""
        if not url or url in checked_urls:
            continue
        checked_urls.add(url)

        # GitHub PR / Issue
        m = gh_re.match(url)
        if m:
            repo, kind, num = m.groups()
            endpoint = "pulls" if kind == "pull" else "issues"
            try:
                res = requests.get(
                    f"https://api.github.com/repos/{repo}/{endpoint}/{num}",
                    headers=gh_headers,
                    timeout=15,
                )
                res.raise_for_status()
                data = res.json()
            except Exception as exc:
                print(f"[WARN] GitHub status check failed ({url}): {exc}")
                continue

            if kind == "pull" and data.get("merged_at"):
                extra.append({**act, "date": data["merged_at"], "action": "Merged"})
            elif data.get("state") == "closed" and data.get("closed_at"):
                extra.append({**act, "date": data["closed_at"], "action": "Closed"})
            continue

        # GitLab MR / Issue
        m = gl_re.match(url)
        if m:
            repo_path, kind, iid = m.groups()
            encoded_repo = quote(repo_path, safe="")
            try:
                res = requests.get(
                    f"{GITLAB_BASE_URL}/api/v4/projects/{encoded_repo}/{kind}/{iid}",
                    timeout=15,
                )
                res.raise_for_status()
                data = res.json()
            except Exception as exc:
                print(f"[WARN] GitLab status check failed ({url}): {exc}")
                continue

            if kind == "merge_requests" and data.get("state") == "merged" and data.get("merged_at"):
                extra.append({**act, "date": data["merged_at"], "action": "Merged"})
            elif data.get("state") == "closed" and data.get("closed_at"):
                extra.append({**act, "date": data["closed_at"], "action": "Closed"})

    return extra

def generate_heatmap_svg(daily_counts, output_path):
    today = datetime.now(timezone.utc).date()
    # 日曜始まりで過去53週分を計算
    days_since_sunday = (today.weekday() + 1) % 7
    start_date = today - timedelta(days=days_since_sunday + 52 * 7)

    cell = 11
    gap = 3
    step = cell + gap
    top_pad = 18  # 月ラベル用の余白

    cols = 53
    rows = 7
    width = cols * step - gap
    height = top_pad + rows * step - gap

    colors = ["#161b22", "#0e4429", "#006d32", "#26a641", "#39d353"]

    def get_color(count):
        if count == 0:
            return colors[0]
        if count <= 2:
            return colors[1]
        if count <= 5:
            return colors[2]
        if count <= 9:
            return colors[3]
        return colors[4]

    rects = []
    labels = []
    total = 0
    last_month = None
    last_label_col = -3  # ラベルの重なり防止

    for col in range(cols):
        week_start = start_date + timedelta(days=col * 7)
        x = col * step

        # 月が変わった列に月ラベルを配置
        if week_start.month != last_month:
            if col - last_label_col >= 2:
                month_name = week_start.strftime("%b")
                labels.append(
                    f'<text x="{x}" y="11" fill="#8b949e" '
                    f'font-family="ui-monospace, SFMono-Regular, Menlo, monospace" '
                    f'font-size="10">{month_name}</text>'
                )
                last_label_col = col
            last_month = week_start.month

        for row in range(rows):
            d = week_start + timedelta(days=row)
            if d > today:
                continue
            ds = d.isoformat()
            c = daily_counts.get(ds, 0)
            total += c
            y = top_pad + row * step
            color = get_color(c)
            rects.append(
                f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" '
                f'rx="2" ry="2" fill="{color}"><title>{ds}: {c}</title></rect>'
            )

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}">\n'
        + "\n".join(labels)
        + "\n"
        + "\n".join(rects)
        + "\n</svg>\n"
    )

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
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
        activities.extend(fetch_closed_and_merged(activities))
        activities.sort(key=lambda x: x["date"], reverse=True)

        # 同じリポジトリ・同じタイトル・同じアクション（Commented同士など）だけ最新1件にまとめる
        seen = set()
        deduped = []
        for act in activities:
            act_type = act.get("action") or act.get("type") or ""
            key = (act["repo"], act["title"], act_type)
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