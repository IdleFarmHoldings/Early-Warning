"""Conflict flash: one plain alert when strikes on a country we watch are reported AND something measured or
official agrees (user's choice, 2 Jan 2027). On 2 Jan 2027 the US and Israel struck Iran about five hours after the
morning analysis. Phones got seven separate notes in an hour (Iran's internet blackout, "UNCONFIRMED: possible
flights grounded", six US "Do Not Travel" changes), but none said plainly what had happened, what it meant for us
or what to do.

The rule: 2+ outlets in the last 12 h report strikes ON the country (not threats, not the country striking
someone else), and at least one of: the country's internet is down (our own measurement), the US raised a country
in the region to Do Not Travel, or a national shock there shows in air traffic or an official source. News alone
never sends it. One alert per country per 48 h, Warning level (priority 4, no emergency alarm)."""
import re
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
    return summary, alerts
