"""Conflict flash: one plain alert when strikes on a country we watch are reported AND something measured or
official agrees (user's choice, 2 Jan 2027). On 2 Jan 2027 the US and Israel struck Iran about five hours after the
morning analysis. Phones got seven separate notes in an hour (Iran's internet blackout, "UNCONFIRMED: possible
flights grounded", six US "Do Not Travel" changes), but none said plainly what had happened, what it meant for us
or what to do.

The rule: 2+ outlets in the last 12 h report strikes ON the country (not threats, not the country striking
someone else), and at least one of: the country's internet is down (our own measurement), the US raised a country
in the region to Do Not Travel, or a national shock there shows in air traffic or an official source. News alone
never sends it. One alert per country per 48 h, Warning level (priority 4, no emergency alarm).

Any country (user's choice, 2 Jan 2027: "any of these could have a ripple effect"): the same idea for every pair of
countries in conflict_countries.json, one striking the other. Wars that go on every day (Russia and Ukraine, the
Houthis and Saudi Arabia) would alert all the time, so only a NEW pair alerts: one not seen in strike headlines for
`world.known_days` days, either way round. For its first `world.learn_hours` hours the check only learns which wars
are already going. A new pair with a measured or official sign and 2+ outlets: priority 4. With 3+ outlets and no
sign yet: priority 3, saying our own checks do not show it yet. At most `world.max_alerts` a check."""
import json
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from common import CONFIG, iso
from precursors import _too_old

CFG = CONFIG.get("flash") or {}

VERB = (r"(?:strikes?|struck|air ?strikes?|bomb(?:s|ed|ing)?|hits?|attacks?|attacked|targets?|targeted|pounds?|"
        r"pounded|raids?|launch(?:es|ed)? strikes)")
# Threats, plans and looking back are not strikes. "weighs strikes on Iran" must not count.
THREAT = re.compile(r"\b(weighs?|eyes|mulls?|consider(?:s|ing)?|could|would|may|might|threat(?:en|ens|ened)?s?|"
                    r"warns?|plans?|planning|ready|prepar(?:e|es|ing)|not imminent|if|deal|talks|anniversary|"
                    r"year after|years after|months after|looking back|recalls?|remember(?:s|ed)?|vows?|"
                    r"urges?|calls? for|rules? out|denies|denied|fears?|sanctions?|tariffs?|hack(?:s|ed|ers?)?|"
                    r"cyber\w*|exports?|visa|football|soccer|match|cup)\b", re.I)


def _alt(words):
    """Whole words or names, also when they end in a full stop ("U.S.")."""
    return "(?<![A-Za-z])(?:" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + ")(?![A-Za-z])"


def _clean(title):
    """Drop Google News's " - Publisher" ending."""
    return title.rsplit(" - ", 1)[0] if " - " in title else title


def _outlet(title):
    return title.rsplit(" - ", 1)[1].strip().lower() if " - " in title else ""


def strike_headline(title, theatre):
    """Return the actors named ("the US", "Israel") if the headline reports strikes on the theatre's country,
    else None. An empty set means strikes are reported but no attacker is named."""
    t = _clean(title)
    if THREAT.search(t):
        return None
    tgt = _alt(theatre["targets"])
    on = re.search(r"\b" + VERB + r"\s+(?:on|in|against|across|inside)\s+(?:the\s+)?" + tgt, t, re.I)
    actors = set()
    for name, words in theatre["actors"].items():
        if re.search(_alt(words) + r"[^;:]{0,60}?\b" + VERB + r"\b[^;:]{0,60}?" + tgt, t, re.I):
            actors.add(name)
    if not on and not actors:
        return None
    if not actors:  # "strikes on Iran" with the attacker named anywhere in the headline
        actors = {name for name, words in theatre["actors"].items() if re.search(_alt(words), t, re.I)}
    return actors


def _internet_drop(internet, country):
    row = (internet or {}).get(country) or {}
    d = [row[ds]["drop_pct"] for ds in ("ping-slash24", "bgp") if isinstance(row.get(ds), dict)
         and row[ds].get("drop_pct") is not None and (row[ds].get("baseline") or 0) >= 50]
    return max(d) if d else None


def _parse(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _join(xs):
    xs = list(xs)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def signs_for(theatre, internet, state, shocks, now):
    """Measured or official signs that agree with the news, in plain words."""
    hours = CFG.get("sign_hours", 12)
    out = []
    for c in theatre.get("internet") or []:
        d = _internet_drop(internet, c)
        last = _parse((state.get("cooldown") or {}).get(f"net-{c}"))
        if d is not None and d >= CONFIG["internet_country_drop_pct"]:
            out.append(f"{c}'s internet is about {round(d)}% down")
        elif last and now - last <= timedelta(hours=hours):
            out.append(f"{c}'s internet dropped off earlier")
    raised = [c for c, t in (state.get("us_l4_raised") or {}).items()
              if c in (theatre.get("advisory_countries") or []) and _parse(t) and now - _parse(t) <= timedelta(hours=hours)]
    if raised:
        out.append(f"the US told its people not to travel to {_join(sorted(raised)[:4])}"
                   + (f" and {len(raised) - 4} more" if len(raised) > 4 else ""))
    for s in shocks or []:
        if s.get("country") in (theatre.get("shock_countries") or []) and \
                set(s.get("signals") or []) & {"traffic", "official"}:
            out.append(f"{s['country']}'s {s.get('sector', 'flights')} have stopped")
            break
    return out


def _before_start(item):
    """Stories published before the check went live (settings "since") do not count: the strikes of 2 Jan 2027
    had already reached phones as separate notes before this check existed."""
    since = _parse(CFG.get("since"))
    if not since:
        return False
    try:
        dt = parsedate_to_datetime(item.get("date") or "")
    except (TypeError, ValueError):
        return False
    return bool(dt and dt.tzinfo and dt < since)


def evaluate(news, internet, state, shocks, now, first_run):
    """Returns (summary for latest.json, alerts)."""
    if not CFG.get("enabled"):
        return {}, []
    cd = state.setdefault("cooldown", {})
    summary, alerts = {}, []
    for th in CFG.get("theatres") or []:
        hits, actors, outlets = [], set(), set()
        for key in th.get("news_keys") or []:
            for it in ((news or {}).get(key) or {}).get("items", []):
                if _too_old(it, now, CFG.get("news_hours", 12)) or _before_start(it):
                    continue
                a = strike_headline(it.get("title", ""), th)
                if a is None:
                    continue
                o = _outlet(it.get("title", "")) or it.get("link", "")
                if o in outlets:
                    continue
                outlets.add(o)
                actors |= a
                hits.append(_clean(it["title"]))
        signs = signs_for(th, internet, state, shocks, now) if hits else []
        lined_up = len(outlets) >= CFG.get("min_outlets", 2) and bool(signs)
        summary[th["key"]] = {"name": th["name"], "headlines": hits[:4], "outlets": len(outlets), "signs": signs,
                              "lined_up": lined_up, "alerted": cd.get(f"flash-{th['key']}")}
        if not lined_up:
            continue
        last = _parse(cd.get(f"flash-{th['key']}"))
        if last and now - last < timedelta(hours=CFG.get("cooldown_hours", 48)):
            continue
        cd[f"flash-{th['key']}"] = iso(now)
        summary[th["key"]]["alerted"] = iso(now)
        if first_run:
            continue
        named = [a for a in th["actors"] if a in actors]  # in the order the settings give them
        what = f"that {_join(named)} struck {th['name']}" if named else f"strikes on {th['name']}"
        head = hits[0] if len(hits[0]) <= 110 else hits[0][:107] + "..."
        alerts.append({
            "key": f"flash-{th['key']}", "channels": ["proactive"], "category": "geo",
            "title": f"Strikes on {th['name']} reported",
            "message": (f"{len(outlets)} news outlets report {what}: \"{head}\". "
                        f"Our own checks agree: {_join(signs)}. {th['so_what']}"),
            "priority": 4, "confirmed": True, "tags": ["rotating_light"]})
    # Any other country: the watched theatres (Iran) keep their own rule, so they are left out here
    skip = {c for th in CFG.get("theatres") or [] for c in th.get("world_skip") or []}
    summary["world"], more = evaluate_world(news, internet, state, shocks, now, first_run, skip)
    return summary, alerts + more


# ---------- Any country striking any other ----------
WORLD = CFG.get("world") or {}
COUNTRIES = json.loads((Path(__file__).resolve().parent / "conflict_countries.json").read_text())["countries"]
INTERNET_NAMES = {c["name"] for c in CONFIG.get("internet_countries") or []}
# Verbs that mean a strike on their own when both sides are countries, and weaker ones that need a weapon word too
STRONG = re.compile(r"\b(strikes?|struck|air ?strikes?|bomb(?:s|ed|ing)?|shell(?:s|ed|ing)|attack(?:s|ed)?|"
                    r"invad(?:e|es|ed|ing)|invasion of|raids?|"
                    r"fir(?:e|es|ed|ing) (?:an? )?(?:ballistic |cruise )?(?:missiles?|rockets?|drones?) (?:at|on|into|toward|towards|over))\b", re.I)
# Two sides fighting each other: "Thailand and Cambodia trade artillery fire"
CLASH = re.compile(r"\b(clash(?:es|ed)?|exchange(?:s|d)? (?:artillery |gun |rocket )?fire|trade(?:s|d)? (?:artillery |gun |rocket )?fire|"
                   r"border fighting|fighting erupts|go to war|at war)\b", re.I)
WEAK = re.compile(r"\b(hits?|pound(?:s|ed)?|target(?:s|ed)?|fir(?:e|es|ed) (?:at|on|into)|launch(?:es|ed)?)\b", re.I)
# A country named just before these words is the victims' nationality, not the attacker ("Indian sailors ... struck")
VICTIMS = re.compile(r"\b(sailors?|seafarers?|crew|tankers?|ships?|vessels?|nationals|citizens|tourists|workers|"
                     r"civilians|students|journalists|aid workers|fishermen|fishing boats?|airliner|plane|flight)\b", re.I)
WEAPON = re.compile(r"\b(missiles?|drones?|rockets?|air ?strikes?|warplanes?|fighter jets?|jets|artillery|shelling|"
                    r"ballistic|bombs?|bombing|bombers?|troops|soldiers|warships?|navy|naval|military)\b", re.I)
# Strikes by workers, sport, weather, money, cyber and words about the future or the past are not military strikes.
NOT_WAR = re.compile(r"\b(workers?|unions?|general strike|nationwide strike|walk ?outs?|pay|wages?|teachers|nurses|doctors|"
                     r"pilots strike|hunger strike|protest(?:s|ers)?|beat|beats|win|wins|won|victory|defeat|match|cup|final|"
                     r"semi-final|tests?|series|odi|t20|innings|wickets?|runs|goal|striker|league|rugby|football|soccer|"
                     r"cricket|tennis|netball|hockey|olympics?|squad|coach|fans|stadium|storm|typhoon|cyclone|hurricane|"
                     r"earthquake|quake|floods?|heatwave|wildfires?|virus|outbreak|inflation|economy|stocks?|shares|"
                     r"markets?|prices?|deal|trade (?:deal|deals|war|talks|pact|surplus|deficit)|gold|chord|lightning|ransomware|"
                     r"wiper|malware|spyware|phishing|hackers?|Sandworm|options|discuss(?:es|ing)?|meets?|meeting|"
                     r"simulat\w*)\b|\bfor \d+", re.I)
SO_WHAT = {
    "gulf": "What it could mean for us: petrol may get dearer over the coming weeks; there is no need to stock up. "
            "Anyone flying through Dubai, Doha or Abu Dhabi should check with their airline.",
    "asia": "What it could mean for us: much of Australia's fuel, medicines and electronics come through this region, "
            "so prices and supplies could be hit. Nothing needs doing yet; the next analysis will say more.",
    "europe": "What it could mean for us: expect jumpy markets, dearer fuel and more cyber attacks and scams. Nothing "
              "needs doing yet; the next analysis will say more.",
    "other": "What it could mean for us: probably little directly, but fighting can push up fuel prices and disrupt "
             "flights. Anyone travelling there should check Smartraveller.",
}
REGION_RANK = ("gulf", "asia", "europe", "other")


def _mentions(t):
    """(start, end, country) for every country named in the headline, longest names first, no overlaps."""
    found, taken = [], []
    words = sorted(((w, c) for c, v in COUNTRIES.items() for w in v["words"]), key=lambda x: -len(x[0]))
    for w, c in words:
        for m in re.finditer(_alt([w]), t, re.I if len(w) > 3 else 0):  # short names (US, UK, PLA) must be capitals
            if any(m.start() < e and s0 < m.end() for s0, e in taken):
                continue
            taken.append((m.start(), m.end()))
            found.append((m.start(), m.end(), c))
    return sorted(found)


def _joined(before, t):
    """The attackers named just before a verb, all of them when joined by "and" or a comma ("US, Israel launch")."""
    if not before:
        return []
    names = [before[-1]]
    for m in reversed(before[:-1]):
        if re.fullmatch(r"[\s,&/\-]*(?:and)?[\s,&/\-]*", t[m[1]:names[0][0]], re.I):
            names.insert(0, m)
        else:
            break
    return list(dict.fromkeys(m[2] for m in names))


def world_pairs(title):
    """[(attacker or None, target)] for a headline reporting one country striking another, else []."""
    t = _clean(title)
    if THREAT.search(t) or NOT_WAR.search(t):
        return []
    ms = _mentions(t)
    if not ms:
        return []
    weapon = bool(WEAPON.search(t))
    out = []
    for v in CLASH.finditer(t):  # both sides named before the verb, joined by "and" or a comma
        side = list(dict.fromkeys(m[2] for m in ms if m[1] <= v.start() and v.start() - m[1] <= 60))
        if len(side) >= 2 and (weapon or re.search(r"\b(border|troops|forces|military)\b", t, re.I)):
            if (side[-2], side[-1]) not in out:
                out.append((side[-2], side[-1]))
    for rx, needs_weapon in ((STRONG, False), (WEAK, True)):
        if needs_weapon and not weapon:
            continue
        for v in rx.finditer(t):
            before = [m for m in ms if m[1] <= v.start() and v.start() - m[1] <= 60
                      and not VICTIMS.search(t[m[1]:v.start()])]
            after = [m for m in ms if m[0] >= v.end() and m[0] - v.end() <= 45
                     and not re.search(r"\b(off|near|from|over|in waters)\b", t[v.end():m[0]], re.I)]
            # "Kyiv hit by Russian missiles", "drones targeted in US strikes": the attacker comes after the verb
            passive = re.match(r"\s+by\b", t[v.end():]) or (
                after and re.match(r"\s+in\b", t[v.end():])
                and re.match(r"(?:'s|’s)?\s+(?:\w+\s+)?(?:strikes?|air ?strikes?|attacks?|raids?|bombing)\b", t[after[0][1]:], re.I))
            if passive:  # "Kyiv hit by Russian missiles"
                attackers = [after[0][2]] if after else []
                b = before[-1][2] if before else None
            else:
                attackers = _joined(before, t)
                b = after[0][2] if after else None
            if b is None:
                continue
            attackers = [x for x in attackers if x != b] or [None]
            if attackers == [None] and not (weapon or re.match(r"\s+(?:on|in|against|into|across)\b", t[v.end():])):
                continue  # "strikes Taiwan" with nobody named and no weapon: too vague
            for a in attackers:
                if (a, b) not in out:
                    out.append((a, b))
    return out


def _known(pair, memory, now):
    """Has this war (either way round) been in strike headlines in the last known_days days?"""
    a, b = pair
    cut = iso(now - timedelta(days=WORLD.get("known_days", 14)))
    for k, t in memory.items():
        if t < cut:
            continue
        ka, kb = k.split(">", 1)
        if a is None and kb == b:
            return True
        if a is not None and ({ka, kb} == {a, b} or (ka == "?" and kb == b)):
            return True
    return False


def _region(*cs):
    rs = [COUNTRIES[c]["region"] for c in cs if c]
    return min(rs, key=REGION_RANK.index) if rs else "other"


def evaluate_world(news, internet, state, shocks, now, first_run, skip_targets=()):
    """Returns (summary, alerts) for strikes between any two countries."""
    if not WORLD.get("enabled"):
        return {}, []
    memory = state.setdefault("flash_pairs", {})
    started = state.setdefault("flash_world_since", iso(now))
    learning = now - _parse(started) < timedelta(hours=WORLD.get("learn_hours", 24))
    seen = {}
    for key in WORLD.get("news_keys") or []:
        for it in ((news or {}).get(key) or {}).get("items", []):
            if _too_old(it, now, CFG.get("news_hours", 12)):
                continue
            for pair in world_pairs(it.get("title", "")):
                e = seen.setdefault(pair, {"outlets": set(), "headlines": []})
                o = _outlet(it.get("title", "")) or it.get("link", "")
                if o not in e["outlets"]:
                    e["outlets"].add(o)
                    e["headlines"].append(_clean(it["title"]))
    before = dict(memory)
    for (a, b) in seen:
        memory[f"{a or '?'}>{b}"] = iso(now)
    cut = iso(now - timedelta(days=WORLD.get("known_days", 14) * 2))
    for k in [k for k, t in memory.items() if t < cut]:
        del memory[k]
    cd = state.setdefault("cooldown", {})
    alerts, rows = [], []
    for (a, b), e in sorted(seen.items(), key=lambda x: -len(x[1]["outlets"])):
        new = not _known((a, b), before, now)
        n = len(e["outlets"])
        sides = [c for c in (a, b) if c]
        theatre = {"internet": [c for c in sides if c in INTERNET_NAMES], "advisory_countries": sides,
                   "shock_countries": sides}
        signs = signs_for(theatre, internet, state, shocks, now) if new else []
        row = {"attacker": a, "target": b, "outlets": n, "new": new, "signs": signs, "headlines": e["headlines"][:2]}
        rows.append(row)
        if not new or learning or first_run or b in skip_targets:  # strikes ON Iran: its theatre's own rule
            continue
        if not ((n >= WORLD.get("min_outlets", 2) and signs) or n >= WORLD.get("news_only_outlets", 3)):
            continue
        key = f"flash-{a or '?'}-{b}"
        last = _parse(cd.get(key))
        if last and now - last < timedelta(hours=CFG.get("cooldown_hours", 48)):
            continue
        if len(alerts) >= WORLD.get("max_alerts", 2):
            row["held"] = "too many at once"
            continue
        cd[key] = iso(now)
        row["alerted"] = iso(now)
        tn, an = COUNTRIES[b]["name"], (COUNTRIES[a]["name"] if a else None)
        head = e["headlines"][0] if len(e["headlines"][0]) <= 110 else e["headlines"][0][:107] + "..."
        what = f"that {an} struck {tn}" if an else f"strikes on {tn}"
        check = f"Our own checks agree: {_join(signs)}." if signs else "Our own checks do not show it yet."
        alerts.append({
            "key": key, "channels": ["proactive"], "category": "geo",
            "title": f"Strikes on {tn} reported" if signs else f"Reports of strikes on {tn}",
            "message": f"{n} news outlets report {what}: \"{head}\". {check} {SO_WHAT[_region(b, a)]}",
            "priority": 4 if signs else 3, "confirmed": bool(signs), "tags": ["rotating_light" if signs else "warning"]})
    return {"learning": learning, "pairs": rows[:12]}, alerts
