"""One-off check of the feeds that keep failing, run from GitHub's servers (where the collector runs).
Prints what each candidate URL returns. Reads nothing private, writes nothing, sends no alerts."""
import time
import urllib.request

COLLECTOR_UA = "EarlyWarningCollector/1.0 (+https://github.com/IdleFarmHoldings/early-warning)"
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
now = int(time.time())
frm = now - 24 * 3600
CANDIDATES = [
    ("acsc", "https://www.cyber.gov.au/rss/alerts"),
    ("acsc", "https://www.cyber.gov.au/rss/publications"),
    ("acsc", "https://news.google.com/rss/search?q=site:cyber.gov.au+when:7d&hl=en-AU&gl=AU&ceid=AU:en"),
    ("navwarn", "https://msi.nga.mil/api/publications/broadcast-warn?status=A&output=json"),
    ("navwarn", "https://msi.nga.mil/NavWarnings"),
    ("navwarn", "https://msi.om.east.paas.nga.mil/api/publications/broadcast-warn?output=json"),
    ("ioda", f"https://api.ioda.inetintel.cc.gatech.edu/v2/signals/raw/asn/1221?from={frm}&until={now}&datasource=bgp"),
    ("ioda", f"https://api.ioda.inetintel.cc.gatech.edu/v2/signals/raw/country/IR?from={frm}&until={now}&datasource=bgp"),
    ("ioda", f"https://api.ioda.inetintel.cc.gatech.edu/v2/signals/raw/country/IR?from={frm}&until={now}"),
    ("ioda", f"https://api.ioda.inetintel.cc.gatech.edu/v2/outages/summary?from={frm}&until={now}&entityType=country&entityCode=AU"),
    ("ioda", "https://api.ioda.inetintel.cc.gatech.edu/v2/datasources/"),
    ("ioda", "https://ioda.inetintel.cc.gatech.edu/"),
    ("cfs", "https://data.eso.sa.gov.au/prod/cfs/criimson/cfs_current_incidents.json"),
    ("cfs", "https://data.eso.sa.gov.au/prod/cfs/criimson/cfs_current_incidents.xml"),
    ("cfs", "https://cfs.geohub.sa.gov.au/server/rest/services/CFS_Incident_Read/CFS_Incidents/MapServer/layers?f=json"),
    ("cfs", "https://cfs.geohub.sa.gov.au/server/rest/services/CFS_Incident_Read/CFS_Incidents/MapServer/0/query?where=1%3D1&outFields=*&f=json&resultRecordCount=2"),
]
# Ambulance (Dec 2026): what SA Health publishes about ambulance delays, to pick a feed for the family page.
# For pages, print the data files they load; for JSON files, print the first record.
OBI = "https://www.sahealth.sa.gov.au/wps/themes/html/Portal/js/OBI_DATA/"
AMB_PAGE = ("https://www.sahealth.sa.gov.au/wps/wcm/connect/public+content/sa+health+internet/about+us/our+performance/"
            "our+hospital+dashboards/about+the+ambulance+service+dashboard/ambulance+service+dashboard")
CANDIDATES = [("amb", OBI + f"json/MHS{n:03d}.json") for n in range(1, 7)]
# Apple (Dec 2026): Apple's own system status data, Australian page first, to confirm Apple Pay / iCloud outages.
CANDIDATES = [("apple", "https://www.apple.com/support/systemstatus/data/system_status_en_AU.js"),
              ("apple", "https://www.apple.com/au/support/systemstatus/data/system_status_en_AU.js"),
              ("apple", "https://www.apple.com/support/systemstatus/data/system_status_en_US.js")]

# Australian hacks (Dec 2026): sources that report small breaches the main news misses.
CANDIDATES = [("cyberdaily", "https://www.cyberdaily.au/rss"),
              ("cyberdaily", "https://www.cyberdaily.au/feed"),
              ("cyberdaily", "https://www.cyberdaily.au/security?format=feed&type=rss"),
              ("itnews", "https://www.itnews.com.au/RSS/rss.ashx?type=Category&ID=31"),
              ("itnews", "https://www.itnews.com.au/rss/rss.ashx"),
              ("ransomware", "https://api.ransomware.live/v2/countryvictims/AU"),
              ("ransomware", "https://api.ransomware.live/v2/recentvictims"),
              ("ransomware", "https://www.ransomware.live/rss.xml"),
              ("asx", "https://www.asx.com.au/asx/1/company/WES/announcements?count=5&market_sensitive=false"),
              ("asx", "https://asx.api.markitdigital.com/asx-research/1.0/markets/announcements?itemsPerPage=5"),
              ("asx", "https://www.asx.com.au/markets/trade-our-cash-market/todays-announcements"),
              ("hibp", "https://haveibeenpwned.com/api/v3/latestbreach"),
              ("gnews", "https://news.google.com/rss/search?q=%22cyber+incident%22+ASX+announcement+when:7d&hl=en-AU&gl=AU&ceid=AU:en"),
              ("gnews", "https://news.google.com/rss/search?q=site:cyberdaily.au+when:3d&hl=en-AU&gl=AU&ceid=AU:en")]

# WA family (Dec 2026): Emergency WA (DFES) feeds, FuelWatch and the Bureau's WA warnings, as GitHub sees them.
CANDIDATES = [("dfes", "https://api.emergency.wa.gov.au/v1/warnings"),
              ("dfes", "https://api.emergency.wa.gov.au/v1/incidents"),
              ("dfes", "https://api.emergency.wa.gov.au/v1/fire-danger-ratings"),
              ("dfes", "https://api.emergency.wa.gov.au/v1/total-fire-bans"),
              ("fuelwatch", "https://www.fuelwatch.wa.gov.au/fuelwatch/fuelWatchRSS?Product=1&Suburb=Northbridge"),
              ("bom", "ftp://ftp.bom.gov.au/anon/gen/fwo/IDZ00067.warnings_wa.xml")]

for group, url in CANDIDATES:
    for ua_name, ua in (("collector", COLLECTOR_UA),):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=40) as r:
                body = r.read(1200 if group not in ("amb", "apple") else 3_000_000)
                res = f"{r.status} {r.headers.get('Content-Type')} | {body[:1200]!r}"
                if group == "apple":
                    res = f"{r.status} {r.headers.get('Content-Type')} {len(body)} bytes | {body[:2500]!r}"
                if group == "amb":
                    import re
                    txt = body.decode("utf-8", "replace")
                    if txt.lstrip("\ufeff \r\n").startswith("["):
                        res = f"{r.status} {len(txt)} chars | {txt[:1500]!r} ... {txt[-400:]!r}"
                    else:
                        refs = sorted(set(re.findall(r"""[\w./-]+\.(?:json|csv|xml|html)\b|iframe[^>]+src=["'][^"']+""", txt)))
                        res = f"{r.status} {len(txt)} chars | refs: {refs[:40]}"
        except Exception as e:  # noqa: BLE001
            body = getattr(e, "read", lambda *a: b"")(300) if hasattr(e, "read") else b""
            res = f"{type(e).__name__}: {e} | {body[:200]!r}"
        print(f"[{group}] {ua_name:9} {time.time() - t0:5.1f}s {url[:110]}\n    -> {res}", flush=True)
