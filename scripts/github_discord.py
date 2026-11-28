"""GitHub -> Discord notifications for autumn-scm.

Jobs:
  poll     review requests (#pull-requests), failed CI on default branches (#ci),
           new GitHub Discussions (forum posts in #discussions). Every 10 min, stateful.
  stale    open PRs with no review after 2 days (#pull-requests). Daily.
  digest   weekly summary (#announcements). Mondays.
"""
import json, os, subprocess, sys, urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone

ORG = "autumn-scm"
HOOKS = json.loads(os.environ.get("DISCORD_WEBHOOKS") or "{}")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USERS = {k: v for k, v in json.load(open(os.path.join(ROOT, "discord-users.json"))).items() if not k.startswith("_")}
NOW = datetime.now(timezone.utc)
ISO = "%Y-%m-%dT%H:%M:%SZ"


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def gql(query, **vars):
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in vars.items():
        args += ["-f", f"{k}={v}"]
    return json.loads(gh(*args))["data"]


def search(q, fields, type="ISSUE"):
    query = f"""query($q:String!, $after:String) {{ search(query:$q, type:{type}, first:50, after:$after) {{
      pageInfo {{ hasNextPage endCursor }} nodes {{ {fields} }} }} }}"""
    after = None
    while True:
        v = {"q": q} | ({"after": after} if after else {})
        page = gql(query, **v)["search"]
        yield from (n for n in page["nodes"] if n)
        if not page["pageInfo"]["hasNextPage"]:
            return
        after = page["pageInfo"]["endCursor"]


def who(login):
    uid = USERS.get(login or "")
    return f"<@{uid}>" if uid else f"**{login or 'someone'}**"


def post(hook, payload):
    payload.setdefault("allowed_mentions", {"parse": ["users"]})
    req = urllib.request.Request(HOOKS[hook], json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "autumn-github-discord"})
    urllib.request.urlopen(req).close()


# ---------- poll (stateful) ----------

PR_FIELDS = """... on PullRequest { number title url isDraft createdAt author { login } repository { name }
  reviewRequests(first:10) { nodes { requestedReviewer { ... on User { login } ... on Team { name } } } }
  reviews(first:1) { totalCount } }"""


def poll_reviews(state):
    current = {}
    for pr in search(f"org:{ORG} is:pr is:open draft:false", PR_FIELDS):
        for rr in pr["reviewRequests"]["nodes"]:
            r = rr["requestedReviewer"] or {}
            name = r.get("login") or r.get("name")
            if name:
                current[f"{pr['repository']['name']}#{pr['number']}:{name}"] = (pr, name, "login" in r)
    if "reviews" in state:  # first run is a silent baseline
        for key in sorted(set(current) - set(state["reviews"])):
            pr, name, is_user = current[key]
            target = who(name) if is_user else f"team **{name}**"
            post("prs", {"content": f"👀 {target}, {who(pr['author'] and pr['author']['login'])} asked for your review on "
                                    f"[{pr['repository']['name']}#{pr['number']} {pr['title']}](<{pr['url']}>)"})
            print("review ping", key)
    state["reviews"] = sorted(current)


def poll_ci(state):
    since = state.get("ci_since")
    state["ci_since"] = NOW.strftime(ISO)
    if not since:
        return
    repos = json.loads(gh("api", f"orgs/{ORG}/repos?per_page=100"))
    for repo in repos:
        if repo["archived"] or repo["size"] == 0:
            continue
        runs = json.loads(gh("api", f"repos/{ORG}/{repo['name']}/actions/runs?status=failure&per_page=50"
                                    f"&branch={repo['default_branch']}&created=>={since}"))["workflow_runs"]
        for run in sorted(runs, key=lambda r: r["created_at"]):
            if run["updated_at"] < since:
                continue
            msg = (run.get("head_commit") or {}).get("message", "").split("\n")[0][:120]
            post("ci", {"content": f"❌ **{run['name']}** failed on `{repo['name']}@{run['head_branch']}`: {msg}\n"
                                   f"{who(run['actor']['login'])} · [view run](<{run['html_url']}>)"})
            print("ci failure", repo["name"], run["id"])


DISC_FIELDS = """... on Discussion { title url body createdAt author { login } repository { name } category { name emoji } }"""


def poll_discussions(state):
    since = state.get("disc_since")
    state["disc_since"] = NOW.strftime(ISO)
    if not since:
        return
    found = [d for d in search(f"org:{ORG} created:>={since}", DISC_FIELDS, type="DISCUSSION") if d["createdAt"] >= since]
    for d in sorted(found, key=lambda d: d["createdAt"]):
        body = (d["body"] or "").strip()
        post("discussions", {
            "thread_name": d["title"][:100],
            "content": f"{who(d['author'] and d['author']['login'])} started a discussion in `{d['repository']['name']}` "
                       f"({d['category']['name']})\n\n{body[:1500]}{'…' if len(body) > 1500 else ''}\n\n<{d['url']}>",
        })
        print("discussion", d["url"])


def poll():
    raw = os.environ.get("BOT_STATE", "").strip()
    state = json.loads(raw) if raw else {}
    for job in (poll_reviews, poll_ci, poll_discussions):
        try:
            job(state)
        except Exception as e:  # one failing job shouldn't block the others
            print(f"{job.__name__} failed: {e}", file=sys.stderr)
    gh("variable", "set", "DISCORD_BOT_STATE", "--body", json.dumps(state), "--repo", os.environ["REPO"])


# ---------- stale ----------

def stale():
    cutoff = (NOW - timedelta(days=2)).strftime("%Y-%m-%d")
    prs = list(search(f"org:{ORG} is:pr is:open draft:false review:none created:<{cutoff}", PR_FIELDS))
    if not prs:
        return print("no stale PRs")
    lines = []
    for pr in sorted(prs, key=lambda p: p["createdAt"]):
        days = (NOW - datetime.fromisoformat(pr["createdAt"].replace("Z", "+00:00"))).days
        reviewers = [r["requestedReviewer"].get("login") for r in pr["reviewRequests"]["nodes"] if r["requestedReviewer"]]
        nudge = ", ".join(who(r) for r in reviewers if r) or f"anyone (author {who(pr['author'] and pr['author']['login'])})"
        lines.append(f"• [{pr['repository']['name']}#{pr['number']} {pr['title']}](<{pr['url']}>), {days}d old → {nudge}")
    post("prs", {"content": "⏰ **PRs waiting for a first review**\n" + "\n".join(lines)[:1900]})


# ---------- digest ----------

def digest():
    sys.path.insert(0, os.path.dirname(__file__))
    import commit_leaderboard, roadmap_discord
    since_dt = NOW - timedelta(days=7)
    since, since_day = since_dt.strftime(ISO), since_dt.strftime("%Y-%m-%d")
    merged = list(search(f"org:{ORG} is:pr is:merged merged:>={since_day}",
                         "... on PullRequest { number title url repository { name } author { login } }"))
    closed = list(search(f"org:{ORG} is:issue is:closed reason:completed closed:>={since_day}",
                         "... on Issue { number title url repository { name } }"))
    done = [i["content"] for i in roadmap_discord.items()
            if (i["status"] or {}).get("name") == "Done" and i["status"]["updatedAt"] >= since and i["content"]]
    commits = Counter(w for w, d, _ in commit_leaderboard.commits() if d >= since)

    def lst(items, fmt, n=10):
        out = [fmt(x) for x in items[:n]]
        if len(items) > n:
            out.append(f"…and {len(items) - n} more")
        return "\n".join(out) or "_none_"

    top = ", ".join(f"{who(w)} ({k})" for w, k in commits.most_common(3)) or "_no commits_"
    post("digest", {"embeds": [{
        "title": f"📬 Weekly digest · {since_dt:%d %b} – {NOW:%d %b}",
        "color": 0xD9822B,
        "description": f"**{sum(commits.values())}** commits · **{len(merged)}** PRs merged · "
                       f"**{len(closed)}** issues closed · **{len(done)}** roadmap items done",
        "fields": [
            {"name": "🔀 Merged PRs", "value": lst(merged, lambda p: f"[{p['repository']['name']}#{p['number']}]({p['url']}) {p['title'][:60]}")[:1024]},
            {"name": "✅ Roadmap done", "value": lst(done, lambda c: f"[{c['title'][:70]}]({c['url']})" if c.get("url") else c["title"][:70])[:1024]},
            {"name": "🏆 Top committers", "value": top[:1024]},
        ],
        "timestamp": NOW.isoformat(),
    }], "allowed_mentions": {"parse": []}})


if __name__ == "__main__":
    {"poll": poll, "stale": stale, "digest": digest}[sys.argv[1]]()
