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
OBI = "https://www.sahealth.sa.gov.au/wps/themes/html/Portal/js/OBI_DATA/"
CANDIDATES = [
    ("amb", OBI + "json/ED001.json"),
    ("amb", OBI + "EDDashboard_rwd.html"),
    ("amb", "https://www.sahealth.sa.gov.au/wps/wcm/connect/public+content/sa+health+internet/about+us/our+performance/our+hospital+dashboards/about+the+ambulance+service+dashboard/ambulance+service+dashboard"),
    ("amb", OBI + "AmbulanceDashboard_rwd.html"),
    ("amb", OBI + "json/AMB001.json"),
    ("amb", OBI + "json/ED002.json"),
    ("amb", OBI + "json/ED003.json"),
    ("amb", OBI + "ramping_p1_response_times.html"),
    ("amb", OBI + "ramping_p2_response_times.html"),
    ("amb", OBI + "ramping_lost_hours_ttl.html"),
]

for group, url in CANDIDATES:
    for ua_name, ua in (("collector", COLLECTOR_UA), ("browser", BROWSER_UA)):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=40) as r:
                n = 6000 if group == "amb" else 400
                body = r.read(n)
                res = f"{r.status} {r.headers.get('Content-Type')} | {body[:n - 100]!r}"
        except Exception as e:  # noqa: BLE001
            body = getattr(e, "read", lambda *a: b"")(300) if hasattr(e, "read") else b""
            res = f"{type(e).__name__}: {e} | {body[:200]!r}"
        print(f"[{group}] {ua_name:9} {time.time() - t0:5.1f}s {url[:110]}\n    -> {res}", flush=True)
