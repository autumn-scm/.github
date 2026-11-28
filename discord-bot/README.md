# autumn Discord bot

Slash commands for the autumn Discord, running as a Cloudflare Worker (`worker.js`).

| Command | What it does |
|---|---|
| `/roadmap [status]` | Roadmap items in a column (default: In progress) with assignees |
| `/issue repo title [body]` | Opens a GitHub issue, noting who opened it from Discord |
| `/prs [repo]` | Open pull requests across the org |
| `/release repo` | Latest release with download links (incl. design-it) |
| `/leaderboard` | Commits per person this week |

Its cron trigger also dispatches the notifier workflows every 10 minutes (the leaderboard hourly),
because GitHub's own `schedule` trigger is unreliable.

## Deploy

1. Put credentials in files: `~/.autumn-cf-token` (Cloudflare API token, "Edit Cloudflare Workers"
   template), `~/.autumn-worker-gh-token` (GitHub classic PAT: `repo`, `read:project`),
   `~/.autumn-discord-token` (bot token).
2. `python3 discord-bot/deploy.py`. It uploads the worker, sets its secrets and cron, registers the
   commands and points Discord's interactions endpoint at the worker.

To change a command, edit `commands.json` / `worker.js` and run the deploy again.
