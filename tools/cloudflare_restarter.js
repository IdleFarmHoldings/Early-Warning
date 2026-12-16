// Outside restarter: runs on Cloudflare (Worker + cron trigger every 15 minutes), not on GitHub, so it still fires when
// GitHub's own timers do not (15-16 Dec 2026: no checks for 9 hours). If the data is over 45 minutes old and no
// collector run is going, it starts one. Needs the Worker secret GITHUB_TOKEN: a fine-grained token for this repository
// only, with Actions "Read and write". Never put the token in this file. It cannot help while GitHub itself is down;
// the HEALTHCHECK_URL watchdog is what tells us then.
const REPO = "IdleFarmHoldings/Early-Warning";
const DATA = `https://raw.githubusercontent.com/${REPO}/live-data/data/latest.json`;
const API = `https://api.github.com/repos/${REPO}/actions/workflows/collector.yml`;
const RESTART_AFTER_MIN = 45;

async function check(env, now = Date.now()) {
  const headers = {
    "Authorization": `Bearer ${env.GITHUB_TOKEN}`,
    "Accept": "application/vnd.github+json",
    "User-Agent": "early-warning-restarter",
  };
  // Asked every time, even when all is well, so a bad or expired token shows up as an error before it is needed
  const runs = await fetch(`${API}/runs?per_page=10`, { headers });
  if (!runs.ok) throw new Error(`GitHub refused the run list (${runs.status}): check GITHUB_TOKEN`);
  const busy = (await runs.json()).workflow_runs.some((r) => r.status !== "completed");

  let age = Infinity; // unreadable data counts as stale
  try {
    const res = await fetch(`${DATA}?t=${now}`);
    if (res.ok) age = (now - Date.parse((await res.json()).generated_at)) / 60000 || 0;
  } catch (e) {
    console.log(`could not read the data: ${e}`);
  }

  if (age <= RESTART_AFTER_MIN || busy) return `ok: data ${Math.round(age)} min old, run going: ${busy}`;
  const start = await fetch(`${API}/dispatches`, { method: "POST", headers, body: JSON.stringify({ ref: "main" }) });
  if (!start.ok) throw new Error(`could not start the collector (${start.status}): token needs Actions read and write`);
  return `started the collector: data was ${Math.round(age)} min old`;
}

export default {
  async scheduled(event, env) {
    console.log(await check(env));
  },
};
