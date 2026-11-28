#!/usr/bin/env python3
"""Deploy the autumn Discord bot to Cloudflare Workers and wire it into Discord.

Reads credentials from files (never from argv, so they stay out of shell history):
  ~/.autumn-cf-token          Cloudflare API token ("Edit Cloudflare Workers" template)
  ~/.autumn-worker-gh-token   GitHub token for the bot (repo + read:project)
  ~/.autumn-discord-token     Discord bot token
Usage: python3 discord-bot/deploy.py
"""
import json, os, secrets, urllib.error, urllib.request, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "autumn-discord-bot"
GUILD = "1572269005740318741"
CF = "https://api.cloudflare.com/client/v4"
DISCORD = "https://discord.com/api/v10"


def read(path):
    return open(os.path.expanduser(path)).read().strip()


CF_TOKEN, GH_TOKEN, BOT = read("~/.autumn-cf-token"), read("~/.autumn-worker-gh-token"), read("~/.autumn-discord-token")


def req(method, url, body=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"User-Agent": "DiscordBot (autumn-deploy, 1.0)", **(headers or {})}
    if body is not None:
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, h, method=method)) as r:
            s = r.read()
            return json.loads(s) if s else None
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {url.split('?')[0]} -> {e.code}: {e.read().decode()[:500]}")


cf = lambda m, p, **kw: req(m, CF + p, headers={"Authorization": f"Bearer {CF_TOKEN}", **kw.pop("headers", {})}, **kw)
dc = lambda m, p, b=None: req(m, DISCORD + p, b, {"Authorization": f"Bot {BOT}"})

# 1. account
acc = cf("GET", "/accounts")["result"][0]["id"]
print("cloudflare account ok")

# 2. upload worker
boundary = uuid.uuid4().hex
meta = json.dumps({"main_module": "worker.js", "compatibility_date": "2024-09-23"})
code = open(os.path.join(HERE, "worker.js"), "rb").read()
body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"metadata\"\r\nContent-Type: application/json\r\n\r\n{meta}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"worker.js\"; filename=\"worker.js\"\r\n"
        f"Content-Type: application/javascript+module\r\n\r\n").encode() + code + f"\r\n--{boundary}--\r\n".encode()
cf("PUT", f"/accounts/{acc}/workers/scripts/{NAME}", raw=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
print("worker uploaded")

# 3. secrets
app = dc("GET", "/applications/@me")
for k, v in {"DISCORD_PUBLIC_KEY": app["verify_key"], "DISCORD_APP_ID": app["id"], "GITHUB_TOKEN": GH_TOKEN}.items():
    cf("PUT", f"/accounts/{acc}/workers/scripts/{NAME}/secrets", body={"name": k, "text": v, "type": "secret_text"})
print("secrets set")

# 4. cron (backup trigger for the GitHub notifier workflows)
cf("PUT", f"/accounts/{acc}/workers/scripts/{NAME}/schedules", body=[{"cron": "*/10 * * * *"}])
print("cron set")

# 5. public URL on workers.dev
try:
    sub = cf("GET", f"/accounts/{acc}/workers/subdomain")["result"]["subdomain"]
except SystemExit:
    sub = None
if not sub:
    sub = cf("PUT", f"/accounts/{acc}/workers/subdomain", body={"subdomain": f"autumn-{secrets.token_hex(3)}"})["result"]["subdomain"]
cf("POST", f"/accounts/{acc}/workers/scripts/{NAME}/subdomain", body={"enabled": True})
url = f"https://{NAME}.{sub}.workers.dev"
print("worker url:", url)

# 6. slash commands (guild commands show up instantly)
cmds = json.load(open(os.path.join(HERE, "commands.json")))
dc("PUT", f"/applications/{app['id']}/guilds/{GUILD}/commands", cmds)
print("commands registered:", ", ".join("/" + c["name"] for c in cmds))

# 7. point Discord at the worker (Discord sends a signed PING to verify it)
import time
for attempt in range(6):  # a fresh workers.dev route can take a few seconds to go live
    try:
        dc("PATCH", "/applications/@me", {"interactions_endpoint_url": url})
        break
    except SystemExit as e:
        if attempt == 5:
            raise
        time.sleep(10)
print("interactions endpoint set. Done.")
