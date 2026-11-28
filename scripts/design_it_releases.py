"""Post new nasrlol/design-it releases to Discord, attaching the Windows .exe builds."""
import json, os, subprocess, tempfile, urllib.error, urllib.request, uuid
from datetime import datetime, timedelta, timezone

SOURCE = "nasrlol/design-it"
MAX_FILE = 10 * 1024 * 1024    # Discord's per-file limit on unboosted servers
MAX_TOTAL = 24 * 1024 * 1024
ASSET_GRACE = timedelta(minutes=30)  # wait this long for builds to be uploaded


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def ready(rel):
    if rel["assets"]:
        return True
    published = datetime.fromisoformat(rel["published_at"].replace("Z", "+00:00"))
    return datetime.now(timezone.utc) - published > ASSET_GRACE


def multipart(payload, files):
    boundary = uuid.uuid4().hex
    out = bytearray()
    def part(headers, data):
        out.extend(f"--{boundary}\r\n{headers}\r\n\r\n".encode()); out.extend(data); out.extend(b"\r\n")
    part('Content-Disposition: form-data; name="payload_json"\r\nContent-Type: application/json', json.dumps(payload).encode())
    for i, (name, data) in enumerate(files):
        part(f'Content-Disposition: form-data; name="files[{i}]"; filename="{name}"\r\nContent-Type: application/octet-stream', data)
    out.extend(f"--{boundary}--\r\n".encode())
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def send(payload, files):
    body, ctype = multipart(payload, files)
    req = urllib.request.Request(os.environ["DISCORD_WEBHOOK"], body, method="POST",
                                 headers={"Content-Type": ctype, "User-Agent": "autumn-design-it"})
    urllib.request.urlopen(req).close()


def post(rel):
    exes = [a for a in rel["assets"] if a["name"].lower().endswith(".exe") and a["size"] <= MAX_FILE]
    files, total = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        for a in sorted(exes, key=lambda a: "x64" not in a["name"]):  # x64 first
            if total + a["size"] > MAX_TOTAL:
                break
            gh("release", "download", rel["tag_name"], "-R", SOURCE, "-p", a["name"], "-D", tmp)
            files.append((a["name"], open(os.path.join(tmp, a["name"]), "rb").read()))
            total += a["size"]
    downloads = "\n".join(f"[{a['name']}]({a['browser_download_url']}) ({a['size'] / 1e6:.1f} MB)"
                          for a in rel["assets"]) or "_no builds attached_"
    notes = (rel["body"] or "").strip()
    embed = {
        "title": f"🎨 {rel['name'] or rel['tag_name']}",
        "url": rel["html_url"],
        "color": 0xD9822B,
        "description": (notes[:3000] + "…") if len(notes) > 3000 else notes,
        "fields": [{"name": "Downloads", "value": downloads[:1024]}],
        "footer": {"text": SOURCE + (" · pre-release" if rel["prerelease"] else "")},
        "timestamp": rel["published_at"],
    }
    payload = {"content": f"**design-it {rel['tag_name']}** is out", "embeds": [embed], "allowed_mentions": {"parse": []}}
    try:
        send(payload, files)
    except urllib.error.HTTPError as e:
        if e.code not in (400, 413) or not files:
            raise
        print(f"upload rejected ({e.code}), posting links only")
        send(payload, [])
    print("posted", rel["tag_name"], "with", [n for n, _ in files])


def main():
    rels = [r for r in json.loads(gh("api", f"repos/{SOURCE}/releases?per_page=20")) if not r["draft"]]
    rels.sort(key=lambda r: r["id"])
    last = os.environ.get("LAST_RELEASE_ID", "").strip()
    # first run: announce only the latest release instead of the whole history
    new = [r for r in rels if r["id"] > int(last)] if last else rels[-1:]
    posted = None
    for rel in new:
        if not ready(rel):
            print("waiting for builds on", rel["tag_name"])
            break
        post(rel)
        posted = rel["id"]
    if posted:
        gh("variable", "set", "DESIGNIT_LAST_RELEASE_ID", "--body", str(posted), "--repo", os.environ["REPO"])


if __name__ == "__main__":
    main()
