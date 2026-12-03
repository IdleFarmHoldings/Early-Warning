import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collector"))
import family  # noqa: E402

# Sunday 29 Nov 2026, 5:10 pm in Adelaide (UTC+10:30)
EVENING = datetime(2026, 11, 29, 6, 40, tzinfo=timezone.utc)
MORNING = datetime(2026, 11, 28, 22, 0, tzinfo=timezone.utc)  # 8:30 am Sunday
DATE = "Sun, 29 Nov 2026 03:00:00 GMT"


def news(key, *titles, date=DATE):
    return {key: {"items": [{"title": t, "date": date} for t in titles]}}


def test_breach_names_only_companies_the_family_uses():
    n = news("breach_au",
             "Flight Centre says hackers took customer passports in cyber incident - ABC News",
             "Optus outage leaves thousands without 000 - 9News",  # not a hack
             "Medibank hack: class action settlement approved - AFR",  # old story
             "Woolworths investigating cyber attack on supplier - The Guardian")
    out = family.breach_alerts(n, ["Flight Centre", "Optus", "Medibank", "Telstra"], {}, EVENING, False)
    assert [a["title"] for a in out] == ["Hack reported at Flight Centre, which you use"]
    assert "Flight Centre says hackers" in out[0]["message"] and len(out[0]["message"]) < 390
    state = {}
    family.breach_alerts(n, ["Flight Centre"], state, EVENING, False)
    assert family.breach_alerts(n, ["Flight Centre"], state, EVENING, False) == []  # once a week
    assert family.breach_alerts(n, [], {}, EVENING, False) == []
    # a short name must match as a word, not inside another word
    n2 = news("cyber_au", "Coalesce Labs breach exposes data - iTnews")
    assert family.breach_alerts(n2, ["Coles"], {}, EVENING, False) == []


def test_heatwave_and_hot_night_in_the_evening_only():
    days = [{"date": "2026-11-29", "tmax": 30}, {"date": "2026-11-30", "tmax": 37, "tmin": 20},
            {"date": "2026-12-01", "tmax": 39, "tmin": 24}, {"date": "2026-12-02", "tmax": 36, "tmin": 22}]
    out = family.heat_alerts({"days": days}, {}, EVENING, False)
    assert [a["title"] for a in out] == ["Heatwave coming: 3 days of 35 C or more"] and "39 C" in out[0]["message"]
    assert family.heat_alerts({"days": days}, {}, MORNING, False) == []
    night = [{"date": "2026-11-30", "tmax": 33, "tmin": 27}, {"date": "2026-12-01", "tmax": 28}]
    out = family.heat_alerts({"days": night}, {}, EVENING, False)
    assert [a["title"] for a in out] == ["Hot night ahead (27 C overnight)"]
    assert family.heat_alerts({"days": [{"date": "2026-11-30", "tmax": 30, "tmin": 15}]}, {}, EVENING, False) == []


def test_school_closures_the_day_before_catastrophic():
    fd = {"Mount Lofty Ranges": {"ratings": ["High", "Catastrophic"]}, "Adelaide Metropolitan": {"ratings": ["High", "Extreme"]}}
    out = family.school_alerts(fd, {}, EVENING, False)
    assert len(out) == 1 and out[0]["priority"] == 4 and "Mount Lofty Ranges" in out[0]["message"]
    assert family.school_alerts({"Mount Lofty Ranges": {"ratings": ["Catastrophic", "Extreme"]}}, {}, EVENING, False) == []
    assert family.school_alerts(fd, {}, MORNING, False) == []


def test_sa_health_alerts():
    n = news("sahealth",
             "SA Health issues measles alert for Adelaide Airport and Westfield Marion - InDaily",
             "Measles cases rise in Victoria - The Age",  # not SA
             "Murray Valley encephalitis detected in mosquitoes along River Murray, SA Health warns - ABC",
             "Measles outbreak in South Australia in 2019 remembered - Advertiser")  # old
    out = family.health_alerts(n, {}, EVENING, False)
    assert [a["message"][:30] for a in out] == ["SA Health issues measles alert", "Murray Valley encephalitis det"]
    assert "repellent" in out[1]["message"]


def test_medicine_shortage():
    med = {"salbutamol": [{"title": "Pharmacists warn of Salbutamol shortage until March - news.com.au", "date": DATE},
                          {"title": "Salbutamol inhaler prices to fall - SBS", "date": DATE}],
           "insulin": [{"title": "Diabetes Australia welcomes new insulin pump subsidy - ABC", "date": DATE}]}
    out = family.medicine_alerts(med, {}, EVENING, False)
    assert [a["title"] for a in out] == ["Medicine shortage: salbutamol"]


def test_trips_advice_departures_and_news():
    trips = [{"who": "Sam", "where": "Japan", "from": "2026-12-01", "to": "2026-12-20"},
             {"who": "Jo", "where": "Fiji", "from": "2027-02-01", "to": "2027-02-10"},  # not yet
             {"where": "Bali", "from": "bad"}]
    act = family.active_trips(trips, EVENING)
    assert [t["where"] for t in act] == ["Japan"]
    state = {"trip_levels": {family._hid("Japan"): 1}}
    adv = {"Japan": {"level": 3, "departure": False}}
    tn = {"Japan": [{"title": "Magnitude 7.4 earthquake strikes off Japan, tsunami warning issued - Reuters", "date": DATE},
                    {"title": "Japan earthquake: tsunami warning for Pacific coast - ABC News", "date": DATE},
                    {"title": "Strong earthquake shakes northern Japan - BBC", "date": DATE},
                    {"title": "Japan cherry blossom forecast - Time Out", "date": DATE}]}
    out = family.travel_alerts(act, tn, adv, state, EVENING, False)
    assert [a["title"] for a in out] == ["Travel advice raised: Japan", "News where Sam is: Japan"]
    assert state["trip_levels"] == {family._hid("Japan"): 3} and "Japan" not in str(state)
    # two outlets only: not enough
    out = family.travel_alerts(act, {"Japan": tn["Japan"][:2]}, {}, {}, EVENING, False)
    assert out == []


def test_space_weather():
    d = {"-1": {"G": {"Scale": "1"}}, "0": {"DateStamp": "2026-11-29", "TimeStamp": "06:00:00", "G": {"Scale": "2"},
                                            "R": {"Scale": "0"}, "S": {"Scale": None}},
         "1": {"DateStamp": "2026-11-29", "G": {"Scale": "1"}, "S": {"Prob": "1"}},
         "2": {"DateStamp": "2026-11-30", "G": {"Scale": "4"}, "S": {"Prob": "10"}},
         "3": {"DateStamp": "2026-12-01", "G": {"Scale": "4"}}}
    sw = family.parse_space_weather(d)
    assert sw["g_now"] == 2 and sw["g_forecast"] == 4 and sw["s_now"] == 0
    assert sw["g_forecast_date"] == "2026-11-30" and sw["s_forecast_prob"] == 10
    out = family.space_alerts(sw, {}, EVENING, False)
    assert len(out) == 1 and out[0]["title"] == "Solar storm expected tomorrow (level 4 of 5)" and out[0]["priority"] == 3
    msg = out[0]["message"]
    assert "Starlink" in msg and "power grid" in msg and msg.endswith("somewhere new."), "message fits uncut"
    # a storm forecast for a later day names the day
    later = family.space_alerts({**sw, "g_forecast_date": "2026-12-02"}, {}, EVENING, False)
    assert "around Wednesday" in later[0]["title"]
    # weaker storms stay off the phones
    assert family.space_alerts({"g_now": 3, "g_forecast": 3}, {}, EVENING, False) == []
    # extreme, happening now: higher priority
    now5 = family.space_alerts({"g_now": 5, "g_forecast": 0}, {}, EVENING, False)
    assert now5[0]["priority"] == 4 and "happening now" in now5[0]["title"] and now5[0]["message"].startswith("An extreme")
    assert len(now5[0]["message"]) <= 390


def test_space_weather_only_pushes_what_can_hit_starlink_or_the_grid():
    # severe radiation storm: satellites (Starlink, GPS) affected
    s4 = family.space_alerts({"g_now": 0, "g_forecast": 0, "s_now": 4}, {}, EVENING, False)
    assert [a["title"] for a in s4] == ["Radiation storm from the sun (level 4 of 5)"]
    assert "Starlink" in s4[0]["message"] and s4[0]["message"].endswith("if the internet drops.")
    assert family.space_alerts({"g_now": 0, "g_forecast": 0, "s_now": 3}, {}, EVENING, False) == []
    # radio blackouts (short-wave radio only) never push, however strong
    assert family.space_alerts({"g_now": 0, "g_forecast": 0, "s_now": 0, "r_now": 5}, {}, EVENING, False) == []
    # the same storm is not re-sent within 48 h; a stronger one is
    state = {}
    assert family.space_alerts({"g_now": 0, "g_forecast": 4, "g_forecast_date": "2026-11-30"}, state, EVENING, False)
    assert family.space_alerts({"g_now": 4, "g_forecast": 4}, state, EVENING, False) == []
    assert family.space_alerts({"g_now": 5, "g_forecast": 5}, state, EVENING, False)[0]["priority"] == 4


def test_biosecurity_only_if_family_keeps_animals_or_fruit():
    n = {**news("avian_au", "H5N1 bird flu detected at Victorian poultry farm, Agriculture Victoria confirms - ABC"),
         **news("fruitfly_sa", "Queensland fruit fly outbreak detected in Adelaide's eastern suburbs, PIRSA says - InDaily")}
    assert family.biosecurity_alerts(n, {}, {}, EVENING, False) == []
    out = family.biosecurity_alerts(n, {"animals": True, "fruit_trees": True}, {}, EVENING, False)
    assert [a["title"] for a in out] == ["Bird flu found in Australian birds", "Fruit fly outbreak in SA"]
    assert "1800 675 888" in out[0]["message"]


def test_run_isolates_failures(monkeypatch):
    monkeypatch.setattr(family, "fetch_space_weather", lambda: (_ for _ in ()).throw(TimeoutError("slow")))
    health = {}
    alerts, summary = family.run({}, {}, {}, {}, {}, EVENING, False, health)
    assert alerts == [] and summary == {} and health["family_space"]["ok"] is False
