// autumn Discord bot: slash commands + reliable cron for the GitHub notifier workflows.
// Runs as a Cloudflare Worker. Secrets: DISCORD_PUBLIC_KEY, DISCORD_APP_ID, GITHUB_TOKEN.

const ORG = "autumn-scm";
const NOTIFIER_REPO = ".github";
const GH = "https://api.github.com";
const DISCORD = "https://discord.com/api/v10";
const RELEASE_REPOS = { "design-it": "nasrlol/design-it" }; // non-org repos /release knows about

// ---------- GitHub helpers ----------

async function gh(env, path, init = {}) {
  const res = await fetch(GH + path, {
    ...init,
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "autumn-discord-bot",
      ...(init.body ? { "Content-Type": "application/json" } : {}),
    },
  });
  if (!res.ok) throw new Error(`GitHub ${res.status}: ${(await res.text()).slice(0, 200)}`);
  return res.status === 204 ? null : res.json();
}

const gql = (env, query, variables = {}) =>
  gh(env, "/graphql", { method: "POST", body: JSON.stringify({ query, variables }) }).then((r) => {
    if (r.errors) throw new Error(r.errors.map((e) => e.message).join("; "));
    return r.data;
  });

// ---------- commands ----------

async function roadmap(env, opts) {
  const want = (opts.status || "In progress").toLowerCase();
  const items = [];
  let after = null;
  do {
    const d = await gql(env, `query($after:String){ organization(login:"${ORG}"){ projectV2(number:1){ url
      items(first:100, after:$after){ pageInfo{ hasNextPage endCursor } nodes{
        status: fieldValueByName(name:"Status"){ ... on ProjectV2ItemFieldSingleSelectValue{ name } }
        content{ ... on Issue{ title url assignees(first:3){ nodes{ login } } }
                 ... on PullRequest{ title url assignees(first:3){ nodes{ login } } }
                 ... on DraftIssue{ title assignees(first:3){ nodes{ login } } } } } } } } }`, { after });
    const page = d.organization.projectV2.items;
    items.push(...page.nodes.filter((n) => n.content && (n.status?.name || "").toLowerCase() === want));
    after = page.pageInfo.hasNextPage ? page.pageInfo.endCursor : null;
  } while (after);
  if (!items.length) return { content: `Nothing is **${want}** on the roadmap right now.` };
  const lines = items.slice(0, 20).map(({ content: c }) => {
    const who = c.assignees.nodes.map((a) => a.login).join(", ") || "unassigned";
    return `• ${c.url ? `[${c.title}](<${c.url}>)` : c.title}: ${who}`;
  });
  if (items.length > 20) lines.push(`…and ${items.length - 20} more`);
  return { content: `🗺️ **Roadmap: ${want}** (${items.length})\n${lines.join("\n")}`.slice(0, 1990) };
}

async function issue(env, opts, user) {
  const body = `${opts.body || ""}\n\n_Opened from Discord by ${user}_`.trim();
  const i = await gh(env, `/repos/${ORG}/${opts.repo}/issues`, {
    method: "POST",
    body: JSON.stringify({ title: opts.title, body }),
  });
  return { content: `📝 Opened [${opts.repo}#${i.number} ${i.title}](<${i.html_url}>)` };
}

async function prs(env, opts) {
  const q = `org:${ORG} is:pr is:open${opts.repo ? ` repo:${ORG}/${opts.repo}` : ""}`;
  const r = await gh(env, `/search/issues?per_page=20&q=${encodeURIComponent(q)}`);
  if (!r.total_count) return { content: "No open PRs. 🎉" };
  const lines = r.items.map((p) => {
    const repo = p.repository_url.split("/").pop();
    return `• [${repo}#${p.number} ${p.title}](<${p.html_url}>) by ${p.user.login}${p.draft ? " (draft)" : ""}`;
  });
  return { content: `🔀 **Open PRs** (${r.total_count})\n${lines.join("\n")}`.slice(0, 1990) };
}

async function release(env, opts) {
  const full = RELEASE_REPOS[opts.repo] || `${ORG}/${opts.repo}`;
  let rel;
  try {
    rel = await gh(env, `/repos/${full}/releases/latest`);
  } catch {
    return { content: `\`${full}\` has no published releases yet.` };
  }
  const assets = rel.assets.map((a) => `[${a.name}](${a.browser_download_url}) (${(a.size / 1e6).toFixed(1)} MB)`);
  return {
    embeds: [{
      title: `📦 ${rel.name || rel.tag_name}`,
      url: rel.html_url,
      color: 0xd9822b,
      description: (rel.body || "").slice(0, 1500),
      fields: [{ name: "Downloads", value: (assets.join("\n") || "_no files_").slice(0, 1024) }],
      footer: { text: full },
      timestamp: rel.published_at,
    }],
  };
}

async function leaderboard(env) {
  const now = new Date();
  const monday = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - ((now.getUTCDay() + 6) % 7)));
  const q = `org:${ORG} author-date:>=${monday.toISOString().slice(0, 10)}`;
  const r = await gh(env, `/search/commits?per_page=100&q=${encodeURIComponent(q)}`);
  const counts = {};
  for (const c of r.items) {
    const who = c.author?.login || c.commit.author.name;
    if (!who.endsWith("[bot]")) counts[who] = (counts[who] || 0) + 1;
  }
  const ranked = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 10);
  const medals = ["🥇", "🥈", "🥉"];
  const lines = ranked.map(([w, k], i) => `${medals[i] || `\`${i + 1}.\``} **${w}**: ${k}`);
  return { content: `🏆 **Commits this week**\n${lines.join("\n") || "_no commits yet this week_"}` };
}

const COMMANDS = { roadmap, issue, prs, release, leaderboard };

// ---------- Discord plumbing ----------

function hexToBytes(hex) {
  return new Uint8Array(hex.match(/.{2}/g).map((b) => parseInt(b, 16)));
}

async function verify(request, body, env) {
  const sig = request.headers.get("X-Signature-Ed25519");
  const ts = request.headers.get("X-Signature-Timestamp");
  if (!sig || !ts) return false;
  const key = await crypto.subtle.importKey("raw", hexToBytes(env.DISCORD_PUBLIC_KEY), { name: "Ed25519" }, false, ["verify"]);
  return crypto.subtle.verify("Ed25519", key, hexToBytes(sig), new TextEncoder().encode(ts + body));
}

const json = (obj) => new Response(JSON.stringify(obj), { headers: { "Content-Type": "application/json" } });

async function followUp(env, token, payload) {
  await fetch(`${DISCORD}/webhooks/${env.DISCORD_APP_ID}/${token}/messages/@original`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allowed_mentions: { parse: [] }, ...payload }),
  });
}

async function handle(env, interaction) {
  const { name, options = [] } = interaction.data;
  const opts = Object.fromEntries(options.map((o) => [o.name, o.value]));
  const member = interaction.member?.user || interaction.user;
  try {
    return await COMMANDS[name](env, opts, member?.global_name || member?.username || "someone");
  } catch (e) {
    return { content: `⚠️ ${String(e.message || e).slice(0, 300)}` };
  }
}

// ---------- cron: kick the notifier workflows (GitHub's own scheduler is unreliable) ----------

async function dispatch(env, workflow, inputs) {
  await gh(env, `/repos/${ORG}/${NOTIFIER_REPO}/actions/workflows/${workflow}/dispatches`, {
    method: "POST",
    body: JSON.stringify({ ref: "main", ...(inputs ? { inputs } : {}) }),
  });
}

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "POST") return new Response("autumn discord bot", { status: 200 });
    const body = await request.text();
    if (!(await verify(request, body, env))) return new Response("bad signature", { status: 401 });
    const interaction = JSON.parse(body);
    if (interaction.type === 1) return json({ type: 1 }); // PING
    if (interaction.type === 2) {
      // defer, then answer once GitHub has responded
      ctx.waitUntil(handle(env, interaction).then((p) => followUp(env, interaction.token, p)));
      return json({ type: 5 });
    }
    return new Response("unhandled", { status: 400 });
  },

  async scheduled(event, env, ctx) {
    const jobs = [dispatch(env, "roadmap-discord.yml"), dispatch(env, "design-it-releases.yml"),
                  dispatch(env, "github-discord.yml", { job: "poll" })];
    if (new Date(event.scheduledTime).getUTCMinutes() < 10) jobs.push(dispatch(env, "commit-leaderboard.yml")); // hourly
    ctx.waitUntil(Promise.allSettled(jobs));
  },
};
