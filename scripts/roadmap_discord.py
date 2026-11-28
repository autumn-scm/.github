"""Post Roadmap items that moved to Done since the last run to Discord."""
import json, os, subprocess, urllib.request
from datetime import datetime, timezone

ORG, PROJECT, DONE = "autumn-scm", 1, "Done"
QUERY = """
query($org:String!, $num:Int!, $after:String) {
  organization(login:$org) { projectV2(number:$num) { url items(first:100, after:$after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      content {
        ... on Issue { title url number repository { name } assignees(first:5) { nodes { login } } }
        ... on PullRequest { title url number repository { name } assignees(first:5) { nodes { login } } }
        ... on DraftIssue { title assignees(first:5) { nodes { login } } }
      }
      status: fieldValueByName(name:"Status") {
        ... on ProjectV2ItemFieldSingleSelectValue { name updatedAt }
      }
    }
  } } }
}"""


def gh(*args, stdin=None):
    return subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, check=True).stdout


def items():
    after = None
    while True:
        args = ["api", "graphql", "-f", f"query={QUERY}", "-f", f"org={ORG}", "-F", f"num={PROJECT}"]
        if after:
            args += ["-f", f"after={after}"]
        page = json.loads(gh(*args))["data"]["organization"]["projectV2"]["items"]
        yield from page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return
        after = page["pageInfo"]["endCursor"]


def post(content):
    body = json.dumps({"content": content, "allowed_mentions": {"parse": ["everyone"]}}).encode()
    req = urllib.request.Request(os.environ["DISCORD_WEBHOOK"], data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "autumn-roadmap"})
    urllib.request.urlopen(req).close()


def main():
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    last = os.environ.get("LAST_CHECK", "").strip()
    if last:  # first run only records a baseline, so old Done items aren't announced
        done = [i for i in items() if (i["status"] or {}).get("name") == DONE
                and i["status"]["updatedAt"] > last and i["content"]]
        for i in sorted(done, key=lambda i: i["status"]["updatedAt"]):
            c = i["content"]
            who = ", ".join(a["login"] for a in c["assignees"]["nodes"]) or "someone"
            title = f"[{c['title']}](<{c['url']}>)" if c.get("url") else c["title"]
            where = f" in `{c['repository']['name']}`" if c.get("repository") else ""
            post(f"@everyone ✅ Roadmap item completed{where}: **{title}** by {who}")
            print("announced:", c["title"])
    gh("variable", "set", "ROADMAP_LAST_CHECK", "--body", now, "--repo", os.environ["REPO"])


if __name__ == "__main__":
    main()
