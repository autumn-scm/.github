"""Keep one Discord message updated with commit counts per author across the org."""
import json, os, subprocess, urllib.error, urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone

ORG = "autumn-scm"
MEDALS = ["🥇", "🥈", "🥉"]


def gh_json(*args):
    out = subprocess.run(["gh", "api", "--paginate", *args], capture_output=True, text=True, check=True).stdout
    # --paginate concatenates JSON arrays; merge them
    return json.loads("[" + out.replace("][", "],[") + "]") if out.strip() else []


def commits():
    repos = [r for page in gh_json(f"orgs/{ORG}/repos?per_page=100") for r in page
             if not r["archived"] and not r["fork"] and r["size"] > 0]
    for r in repos:
        for page in gh_json(f"repos/{ORG}/{r['name']}/commits?per_page=100"):
            for c in page:
                login = (c.get("author") or {}).get("login") or c["commit"]["author"]["name"]
                if login.endswith("[bot]"):
                    continue
                yield login, c["commit"]["author"]["date"], r["name"]


def board(counter, n=10):
    if not counter:
        return "_no commits yet_"
    return "\n".join(f"{MEDALS[i] if i < 3 else f'`{i + 1}.`'} **{who}**: {k}"
                     for i, (who, k) in enumerate(counter.most_common(n)))


def main():
    now = datetime.now(timezone.utc)
    week = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    fmt = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
    all_time, this_week, this_month, repos = Counter(), Counter(), Counter(), Counter()
    for who, date, repo in commits():
        all_time[who] += 1
        repos[repo] += 1
        if date >= fmt(month):
            this_month[who] += 1
        if date >= fmt(week):
            this_week[who] += 1
    embed = {
        "title": "🏆 Commit leaderboard",
        "color": 0xD9822B,
        "fields": [
            {"name": "This week", "value": board(this_week), "inline": True},
            {"name": "This month", "value": board(this_month), "inline": True},
            {"name": "All time", "value": board(all_time), "inline": True},
            {"name": "By repo", "value": " · ".join(f"`{r}` {k}" for r, k in repos.most_common()) or "-"},
        ],
        "footer": {"text": "Default branches of all autumn-scm repos · updated hourly"},
        "timestamp": now.isoformat(),
    }
    hook = os.environ["DISCORD_WEBHOOK"]
    body = json.dumps({"embeds": [embed], "allowed_mentions": {"parse": []}}).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "autumn-leaderboard"}
    mid = os.environ.get("MESSAGE_ID", "").strip()
    if mid:
        try:
            urllib.request.urlopen(urllib.request.Request(f"{hook}/messages/{mid}", body, headers, method="PATCH")).close()
            return
        except urllib.error.HTTPError as e:
            if e.code != 404:  # message was deleted: post a new one
                raise
    with urllib.request.urlopen(urllib.request.Request(f"{hook}?wait=true", body, headers, method="POST")) as r:
        mid = json.load(r)["id"]
    subprocess.run(["gh", "variable", "set", "LEADERBOARD_MESSAGE_ID", "--body", mid, "--repo", os.environ["REPO"]], check=True)


if __name__ == "__main__":
    main()
