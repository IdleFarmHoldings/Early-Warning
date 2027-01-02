# Early Warning — notes for Claude

A family early-warning system for threats that could reach South Australia. Family members with no technical
background rely on the phone alerts and the family page, so **false alarms and silent failures both matter**.
This repo is public: never put the family's town, suburb, home coordinates or ntfy topic names in it.

## How it fits together

| Part | Where | What it does |
|---|---|---|
| Collector | `collector/run.py`, GitHub Actions `collector.yml` | Every 15 min: polls feeds, applies rules, pushes alerts to ntfy, writes data. Each run loops ~50 min and checks the outbox every minute, also during a full check (a watcher thread in `run.py`). |
| Watchdog | `collector/watchdog.py`, `watchdog.yml` | Every 30 min: restarts a stalled collector, alerts every channel (proactive, reactive, wa) if data is over 2 h old, and on recovery. |
| Outside restarter | `tools/cloudflare_restarter.js`, a Cloudflare Worker (pasted into Cloudflare by hand; a push does not update it) | Every 15 min: starts the collector if data is over 45 min old and no run is going. |
| Analysis | Scheduled Claude task "Early warning analysis" (04:39 and 16:39 Adelaide, Opus 5.5) | Reads `data/brief.json`, searches the news, updates the board and `data/status.json`, writes alerts to `alerts/outbox/`. |
| Hack forecast | `collector/forecast.py`, `collector/au_orgs.json` | Every check: which kinds of Australian organisation are likely to be reported hacked in the next 7 days (`data/forecast.json`), marked a week later (`data/au_victims.json`). |
| Conflict flash | `collector/flash.py`, `flash` in config, `collector/conflict_countries.json` | Every check: one plain "Strikes on <country> reported" alert when strikes on Iran are reported and something measured or official agrees, and the same for any new pair of countries striking each other (user's choice, 2 Jan 2027). |
| Save analysis | `tools/save_analysis.py`, `analysis-save.yml` (manual dispatch) | The analysis can't write to GitHub itself: it dispatches this workflow with `status` and `alerts` (gzip + base64) and a `run_id`; it checks them, writes `data/status.json`, `data/predictions.json` and `alerts/outbox/*.json` on live-data, and starts the collector if there are alerts. |
| Scorecard | Scheduled Claude task "Early warning monthly scorecard" (1st of the month, 13:12 Adelaide, Opus 5.5: user's choice, 26 Dec 2026) | Judges last month's alerts and the hack predictions into `data/scorecard.json`, saved through the Save analysis workflow (`scorecard`). |
| Family page | `index.html` (+ `analytics.html`, `plan.html`) on GitHub Pages | Reads live data from the `live-data` branch via raw.githubusercontent.com. |
| Phone alerts | ntfy.sh, topics in secrets `NTFY_PROACTIVE` / `NTFY_REACTIVE` / `NTFY_WA` | Proactive = "Early warning" channel; reactive = "Confirmed only"; wa = the WA family's channel. |
| WA family | `collector/walocal.py`, `wa.html`, `data/wa.json` | Second family in WA (user's choice, 11 Dec 2026): own channel and page. Home in the `EW_WA_HOME` secret. |

The scheduled task prompts live in the user's Claude account, not in this repo. If you change a data path,
file format or alert rule they depend on, update the prompts too (or tell the user they need updating).

## Branches

- `main`: code, pages, tests. Nothing automated commits here.
- `live-data`: `data/`, `state/`, `alerts/`, written by the collector, the watchdog and the scheduled tasks.
  Workflows check it out into `_data/` and set `EW_DATA=_data`; `common.DATA_ROOT` resolves every data path
  from that. Never commit data files to main, and never rewrite `live-data` history while the collector runs.
- `data/demo-*.json` stay on main: they are page assets for `?demo=` simulations.

## Working on it

- Tests: `python -m pytest -q tests` (offline, ~2 s). Run them before every push.
- To look at live data locally: `git fetch origin live-data && git worktree add _data live-data`, then
  `EW_DATA=_data python ...`.
- The user's choice: push tested changes **straight to main**, no pull requests. The running collector pulls
  main every minute, so a push is live within ~1 minute (workflow file changes apply from the next run).
- Commit messages: say what changed for the family, not just the code.

## Alert rules the family has chosen

- Plain language for non-technical readers: short sentences, no jargon, say what it means and what to do.
- Every alert should pass: "would the family do or decide something differently because of this?"
- Warning-sign alerts must show the evidence behind each sign (the headline or reading), not just a count.
- Single-sensor signs (GPS jamming, military flight counts, vessels near cables) are held on a watch list and
  only pushed when 2+ kinds line up in one region, or GPS jamming persists over SA / NSW.
- Cyber/outage triage weighs proximity, spread and criticality (core internet > banks/payments > major platform
  > obscure app). Critical (both channels, priority 5) needs evidence Australians are hit: a headline naming
  Australia or an Australian company, or our own telemetry. An Australian outlet running an overseas story is
  not enough. A Microsoft-type platform outage is a Warning. A confirmed hack of a big Australian company that many
  people use (supermarket, bank, telco, fuel, health, government; tier 3+) also goes to the Confirmed-only channel,
  at priority 4 with no emergency alarm (user's choice, 4 Dec 2026).
  Apple outages also go to the Confirmed-only channel at priority 4, no alarm (`incidents.reactive_platforms`, user's
  choice 9 Dec 2026: many Apple devices, Apple Pay), but only when Apple's own status page agrees or 3+ outlets report it.
  Incidents are grouped by target ("Banking & payments"), but each remembers the companies already told (4th field of
  `cooldown["inc-…"]`): a new company named in 2+ live reports (or in an attack report) re-alerts as a new incident.
  The analysis also runs a "missed incident check" against `recent_alerts` (9 Dec 2026: the NAB attack never pushed).
  Since 1 Jan 2027 it also runs a "missed hack check": a confirmed hack at any organisation households deal with (incl.
  shops exposed through a hacked supplier) that no recent alert names gets a note from the analysis. The analysis no
  longer sends its own day-before fire or weather notes; the collector does (see "Weather and fire days").
  Hacks at smaller Australian businesses (`collector/auhacks.py`, `small_hacks` in config; user's choice 11 Dec 2026, after
  Bunnings never pushed): a confirmed hack (2+ outlets, or the company itself speaks / tells the ASX) of any named
  Australian business gets one Early warning note at priority 3, at most 3 a day, until 31 Jan 2027; after that, board
  only (`brief.json` `au_hacks`). Since 26 Dec 2026: the same organisation is not told again for 30 days unless the headline
  reports a further attack or it is the company's own ASX notice (7 days), share-market commentary is ignored, and news
  notes wait until 7 am. Sources: Cyber Daily and iTnews feeds, an ASX-disclosure news search (`breach_asx`),
  ransomware.live (Australian victims; criminals' claims, never pushed unless the family uses that business) and
  Have I Been Pwned's latest breach. Big brands the triage pushes (tier 3+ target), family-list companies and anything in
  recent alerts are left alone; other big brands (Qantas, Australia Post) are told here (16 Dec 2026: both checks dropped them). Any organisation in
  `au_orgs.json` counts as Australian even if the headline doesn't say so (except names also used abroad:
  `auhacks.SHARED_ABROAD`); until 1 Jan 2027 David Jones, Monash IVF and Dan Murphy's hacks were dropped as foreign.
  Household names (`au_orgs.json` household = true) do not count toward the 3-a-day cap (user's choice, 1 Jan 2027:
  junk notes had used it up). "Told the ASX" no longer files a hack under "Banking & payments" (`incidents.ASX_DISCLOSURE`).
- News alone never sets off the emergency alarm (priority 5, both channels, repeats). Critical also needs something
  measured or first-hand to agree: our own telemetry (carrier drop, SA grid demand collapse) or a provider's status
  page. A news-only incident that would be Critical goes out once as a Warning saying so, and is marked
  `needs_confirming` in `brief.json` for the analysis. Official warnings (CFS, Bureau, WHO, GDACS) and measured
  signals keep their own emergency paths.
- Market moves are never pushed on their own: they are marked `big_move` for the board and the daily digest.
- Warning-sign alerts go out only when a sign the family has not been told about lights up (12 h cooldown); signs
  already told stay known while they show and for 72 h after (`state.signs_told`). The same signs dipping under
  the alert line and coming back do not re-alert.
- National shocks abroad (a whole country's flights, power, networks or payments halted) are alerted.
- Strikes on a watched country (`collector/flash.py`, user's choice, 2 Jan 2027: the US and Israel struck Iran and
  phones got seven separate notes, none saying what had happened or what to do): one Early warning note, priority 4,
  when 2+ outlets in the last 12 h report strikes ON the country (news keys in `flash.theatres`; threats, "weighs
  strikes", sanctions and Iran striking others do not count, see `tests/test_flash.py`) AND a measured or official sign
  agrees: the country's internet down, a US Do Not Travel raise in the region (`state.us_l4_raised`), or a national shock
  there seen in traffic or an official source. News alone never sends it. Once per country per 48 h. It says who struck,
  the evidence, and what it means for us (`so_what`). Stories from before `flash.since` are ignored. The separate
  blackout, shock and travel notes still go out. The collector cannot start the Claude analysis; the analysis reads
  `brief.json` `conflict_flash`.
  Any country (`flash.world`, user's choice, 2 Jan 2027: "any of these could have a ripple effect"): `world_pairs` reads
  who struck whom in strike headlines for every country and armed group in `conflict_countries.json` (the Houthis count
  as Yemen). Wars already going (either way round, seen in the last `known_days` = 14 days; `state.flash_pairs`) never
  alert, so Russia-Ukraine or Houthis-Saudi stay quiet; a new pair, or one resuming after a lull, does: 2+ outlets and a
  measured or official sign for either side -> priority 4 "Strikes on <country> reported"; 3+ outlets, news only ->
  priority 3 "Reports of strikes on <country>", saying our checks do not show it yet. At most 2 a check. The first 24 h
  after it went live only learned the wars already going. Strikes ON Iran are left to the Iran rule (`world_skip`).
  Workers' strikes, sport (cricket: "strikes early"), weather, cyber attacks, trade and threats are excluded; a country
  just before "sailors", "tanker" and the like is the victims' nationality, not the attacker. Test new wording against
  real headlines in `tests/test_flash.py`. The "what it means" line depends on the region (gulf, asia, europe, other).
  Leaders weighing new strikes (`news_watch` `strike_threats`) light a warning sign
  (`threat`) in the mideast, taiwan and korea scenarios; they never push.
- Weather and fire days (user's choice, 1 Jan 2027: daily weather notes breed complacency; in Dec 2026 the same
  "Severe heatwave" warning went out 25 times and each Extreme day brought 3-5 notes). Phones get only: a total fire
  ban or Catastrophic day in our fire districts (one note that morning, `run.local_alerts`, and one the evening before,
  `home.outlook_alerts`); the Bureau's extreme heatwave, destructive winds, very dangerous thunderstorm and
  moderate / major / flash flood warnings, plus severe thunderstorm and severe weather warnings that name Adelaide or
  the Mount Lofty Ranges (`home.bom_kind`). Each kind is told once per event (`state.bom_told`: not again until it has
  been gone a day). Extreme ratings without a ban, severe heatwaves, fire weather warnings and the forecast-model
  "hot and windy" day stay on the page and in the digest. The forecast model still pushes 42 C+ or 90 km/h gusts.
- CFS fires near home, including suburban house fires, must alert. Emergency-level alerts repeat twice.
  Ordinary CFS incidents push a phone note only under 10 km from home (`notify_radius_km`); farther ones (out to
  60 km, house fires to 25 km) show on the page and board only. Watch and Act and Emergency Warnings still alert
  out to 150 km. Fires close to home also go to the Confirmed-only channel (user's choice, 11 Dec 2026): CFS
  fires and house fires under `notify_radius_km`, and Watch and Act / Emergency Warnings among the nearby incidents
  (out to 60 km); farther warnings stay on the Early warning channel. CFS alerts carry the fire's location (`map`, from the public CAP feed): the phone note gets a "Map"
  button (Google Maps pin) and the tapped alert on the family page draws a map with 5/10 km rings. Home is never sent:
  "How far am I?" uses the phone's own location, and "Remember as home" is kept in that phone's browser only.
- Family checks (`collector/family.py`): hacks at companies the family uses, medicine shortages and trips come
  from the private `EW_FAMILY` secret and are marked `private`: they go to phones only, the public alert log gets
  "Private family alert", and state keys use hashes, never the names. Also: heatwave (3 days of 35 C+) and hot-night
  check-on prompts, school and kindy closures the evening before a Catastrophic day, SA Health alerts (measles,
  mosquito viruses), space weather strong enough to disrupt Starlink or the power grid (geomagnetic storms G4+, now or
  forecast, and solar radiation storms S4+; radio blackouts and weaker storms go to the digest only), and bird flu / fruit fly (pushed only if `animals` / `fruit_trees`).
  Scams, food recalls and general medicine shortages are news topics for the digest only.
- 4chan chatter (`collector/chan.py`, boards /pol/ /k/ /news/) is a tip-off for the analysis only: bursts of
  new threads on a topic go into `brief.json` as `chan_chatter`. It never pushes, never joins the watch list,
  and is never quoted to the family. Its baseline is learned per hour of day (~3 days to warm up).
- Ambulance delays (`localsa.fetch_ambulance`, SA Health's MHS005.json and monthly Priority 1/2 on-time charts) show on the
  family page under Near home and in `brief.json` `local_sa.ambulance`. They never push a phone alert.
- News signs ignore stories older than 72 h; keyword matches are noisy, so test new keywords against real
  headlines (see `tests/test_signs.py`) before relying on them.

## What could be hacked next (user's choice, 26 Dec 2026)

- The user wants the system to predict, especially what may be hacked next. Two layers, both on the family page under
  "What could be hacked next", neither ever pushes an alert of its own:
  1. `forecast.py`: the chance, per kind of organisation, of at least one more reported hack in 7 days. Worked out from
     the recent pace of hacks; a wave lifts every sector. One forecast a day is stored and marked a week later against a
     simple guess. Tested on 22 Nov - 18 Dec 2026: error (Brier) 0.279, simple guess 0.294, coin toss 0.25, so it does
     not beat a coin toss overall. When it said 60%+ it was right 30 times out of 30; its low numbers were far too low
     (under 50%: hit 46% of the time), and nothing in it can see a wave start. Its settings were chosen on those same
     weeks, so trust only the live record. Never present a low number as safe.
  2. The analysis's own specific predictions (below).
- New organisations: add them to `au_orgs.json` (name, sector, household name or not, pattern). The same list gives
  `auhacks.py` one name per organisation, so "Dicker" and "Dicker Data" are not told as two hacks.

### Predictions: what every analysis run must do

- Read `australia_says`, `hack_forecast` and `open_predictions` in `brief.json`.
- `australia_says` outranks the campaign tracker. While it says "criminals", do not describe the Australian hacks as part
  of a China (or other state) campaign, or let such a campaign raise the cyber score because it "touches Australia".
  (22 Dec 2026: the Signals Directorate said criminals, not states; the board went on suggesting China until 26 Dec.)
- Status has a `predictions` list. Mark open ones: send {id, outcome: "yes" | "no", outcome_note, outcome_url} when the
  news settles it ("no" only after its date). Do not guess an outcome: if it cannot be checked, leave it open.
- Make new ones so that 3-6 are open: {id (slug), text, why, chance_pct (whole number 1-95), by (YYYY-MM-DD, 7-30 days
  ahead), kind}. Each must be specific enough that a stranger could mark it right or wrong from the news, and rest on
  evidence: a hacked supplier whose other customers have not come forward, a sector's pace, a method spreading, a
  hack overseas at a firm that also operates here, an official warning. Mix likely and unlikely ones; a list of only
  sure things is useless. Look at how past ones did (`predictions_record`) and correct for being too sure or not enough.
- Never predict that a named company will be hacked. Predict a kind of organisation, or that more customers of a named,
  already hacked supplier will come forward. The page is public.
- Coverage check, once a day (morning run): our news searches miss smaller hacks (26 Dec 2026: Canberra Health Services,
  Queensland Health, Lorna Jane and others were missing). Read one public register with WebFetch (not a search):
  https://dailybriefing.groundwiresecurity.com/register or https://cyberincidents.au/ . Anything confirmed that is not under
  `hack_forecast` goes in the status as `hacked_orgs`: [{name, sector (a key from `hack_forecast.sectors`), date (first
  reported, YYYY-MM-DD), via (hacked supplier, if any), note, url}]. Leave out precautionary shutdowns and "no breach found".
  An organisation listed as hacked that turns out not to have been goes in `not_hacked`: [names]. The collector keeps both, so
  send each only once. Only the usual alert rules decide whether a phone is told. Do not make the collector scrape these
  registers: their terms for automatic use are not known.
- Read the `breach_nz` headlines too: New Zealand shares suppliers and attackers with us (24 Dec 2026: the hack that took New
  World and Pak'nSave websites offline was missed by that night's run). A big one there goes in `events_observed` and
  counts as evidence for the same kind of organisation here.
- World predictions (user's choice, 2 Jan 2027, after the strikes on Iran had no prediction written down): the same list
  also holds predictions about strikes, blockades, shipping, fuel and travel, with `kind` one of
  `save_analysis.WORLD_KINDS` (conflict, shipping, fuel, travel, world). Up to 4 open at a time, on top of the 6 hack
  ones; scored separately (`predictions_record.world` / `.hacks`) and shown under "What could happen next". The same
  rules apply: specific, dated, checkable from the news, resting on evidence, never naming a private person.
- `save_analysis.py` keeps the permanent record (`data/predictions.json`): a prediction cannot be edited, re-dated or
  dropped once saved, only marked. It adds `predictions` and `predictions_record` to the public status itself; copy them
  onto the board unchanged.
- Shape the cyber concern's drivers and "What to do now" around the likeliest kinds of target. In Monday's morning digest,
  add one short sentence naming the two likeliest kinds and the one thing to do about them.

## WA family channel

- A second family lives in WA. Their channel (`wa`, secret `NTFY_WA`) gets everything national (cyber incidents, Australian
  hacks incl. small ones, nationwide outages and shocks, cables, fuel shortages, space weather, WHO / GDACS, the Sunday
  "System OK" and the drill) plus their own local checks. It never gets SA-only alerts (marked `sa_only`: CFS, SA grid,
  SA Bureau and Hills forecast, Adelaide fuel prices, SA Health, school closures, bird flu / fruit fly, `esc-local`) or the
  SA family's `private` alerts. Routing: `run.wa_wanted` (collector) and `run.with_wa` (analysis outbox: alerts sent to
  `reactive` / `both` are mirrored; `"wa": true` adds, `"wa": false` or `"sa_only": true` blocks; `channel: "wa"` is WA only).
  Nothing goes to `wa` until `NTFY_WA` is set.
- Local checks (`collector/walocal.py`, only when `EW_WA_HOME` is set: JSON with lat, lon, town, places, lgas, fuel_suburb):
  Emergency WA (DFES) JSON feeds at api.emergency.wa.gov.au/v1 (warnings, incidents, fire-danger-ratings, total-fire-bans),
  the Bureau's WA CAP warnings (IDW*.cap.xml), Open-Meteo, FuelWatch and Google News (hospital, power, water, roads,
  emergency: page only, never pushed). Alerts: DFES Emergency Warning out to 150 km (priority 5, repeats); Watch and Act out
  to 150 km (5 within 60 km, 4 farther or for heat); bushfire Advice under 25 km and heatwave Advice out to 150 km (3);
  fires and house fires / hazmat under 10 km (3 / 4); earthquakes M3.5+ under 100 km (4); Extreme / Catastrophic fire danger
  today or tomorrow in North / South Goldfields (4); total fire bans (3); severe Bureau warnings for the Goldfields (4); a
  "System check" note if DFES warnings are unreadable for an hour. Settings in `config.json` `wa`.
- `data/wa.json` (live-data) feeds `wa.html`: distance bands only, never exact km or the town; `recent_alerts` = alerts
  sent to the `wa` channel. Tapping a WA notification opens `wa.html`. Preview: `wa.html?demo=wa` (`data/demo-wa.json`).
- "Near home" for DFES warnings means distance, or a warning naming the town / places among its suburbs. Council areas
  (`lgas`) only match fire bans: outback councils are huge (11 Dec 2026: a fire ~400 km away was called near home).
  Local news must name the town or "Goldfields" in the headline (`news_region`); "Boulder" brought in Colorado stories.
- DFES's total fire ban layout is undocumented (it was empty when built): `parse_fire_bans` matches districts / council
  areas anywhere in each ban. Check it against a real ban when one is declared.

## Stock exchange (ASX) disclosures

- `collector/asx.py` (user's choice, 16 Dec 2026: "this is an early warning system after all"): every check reads the
  ASX's public announcements list (`asx.api.markitdigital.com/asx-research/1.0/markets/announcements`, no key; 1000
  items cover ~2 days) for cyber headlines, and reads each new trading halt's document (`/file/<documentKey>`, PDF via
  `pypdf`, installed by `collector.yml`) for a cyber reason. These are the company's own words, usually hours before the
  news (1Bill and Wesfarmers ~8 h, Monash IVF's halt a day before its breach notice). Only the last 24 h can alert.
- Big brands under a tier 3+ triage target join incident triage as one official report (velocity 2): Warning, both
  channels, priority 4. Others go through `auhacks` (small_hacks cap and end date). `brief.json` `asx_disclosures`.
- Do not use the `cdn-api.markitdigital.com ... ?access_token=` file address seen on asx.com.au: that key is not ours.
- Matcher wording is tested against real ASX headlines in `tests/test_asx.py`; cyber security companies' business
  news ("contract win", "placement") is excluded.

## Cyber campaign tracker

- `campaigns.py` groups incidents worldwide by named attacker. No chaining: an unnamed incident joins an attacker only by
  matching that attacker's own named incidents, and only if no other attacker matches. Until 26 Dec 2026 chained links had
  joined China, Russia, Iran and criminal gangs into one "Suspected China campaign" of 170 incidents.
- `australia_says` (2+ headlines) records who Australia's government blames for the attacks here.

## First-hand sources

- `collector/firsthand.py`: providers' own status pages (Google Cloud, AWS, Azure, Cloudflare, Apple Australia). Only a BIG
  incident (the provider's top severity) joins incident triage, as one official report: it can push the usual
  one-off Warning, never Critical on its own. Small ones are listed in `brief.json` `status_pages`. Apple: BIG = an ongoing "Outage" touching
  Apple Pay / Apple Account / iCloud / iMessage / App Store and similar, or 3+ services.
- UKMTO: probe only (`latest.json` `ukmto`, samples in `data/probe/` on live-data) until a parser is written.
- Downdetector is not used: no public API, and its terms forbid scraping.

## Gotchas

- Google News sometimes returns months-old stories even for "last 24 h" searches.
- WHO's unsorted fallback feed returns archive reports; only reports from the last 14 days may alert.
- ntfy accepting a message (HTTP 200) is recorded as sent; phone-side delivery can still fail.
- `state/state.json` remembers what was alerted; deleting keys there re-sends old alerts.
- Some sites never answer GitHub's servers (checked 29 Nov 2026): cyber.gov.au times out (ACSC entries now come
  from a Google News `site:cyber.gov.au` search, marked `via: news`, never pushed), and NGA navigation warnings
  return 503 (off: `navwarn.enabled` false). The old CFS incidents JSON says "File unavailable" and the CFS map
  service was empty, so the SA fire count comes from the CFS warnings (CAP) feed until one of them works again. To test a feed from GitHub's side, run the manual "Probe failing feeds"
  workflow (`tools/probe_feeds.py`) and read its log.
