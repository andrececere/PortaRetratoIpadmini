#!/usr/bin/env python3
"""Gera weather.json para o porta-retrato.

Tenta o Open-Meteo; se falhar, usa o MET Norway (api.met.no) e converte
para o mesmo formato (códigos WMO), que é o que o index.html entende.
"""
import json
import os
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

CIDADE = os.environ.get("CIDADE", "Pelotas")
LAT = float(os.environ.get("LAT", "-31.7654"))
LON = float(os.environ.get("LON", "-52.3376"))
TZ_OFFSET = int(os.environ.get("TZ_OFFSET", "-3"))  # Brasília
UA = "PortaRetratoIpadmini/1.0 github.com/andrececere/PortaRetratoIpadmini"


def get_json(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def open_meteo():
    url = (
        "https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
        "&current=temperature_2m,weather_code,is_day"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min"
        "&timezone=America%%2FSao_Paulo&forecast_days=5" % (LAT, LON)
    )
    j = get_json(url)
    return {
        "current": {
            "temperature_2m": j["current"]["temperature_2m"],
            "weather_code": j["current"]["weather_code"],
            "is_day": j["current"]["is_day"],
        },
        "daily": j["daily"],
        "source": "open-meteo",
    }


# símbolos do MET Norway -> códigos WMO usados no app
def met_to_wmo(sym):
    s = (sym or "").split("_")[0]
    if "thunder" in s:
        return 95
    if s == "clearsky":
        return 0
    if s == "fair":
        return 1
    if s == "partlycloudy":
        return 2
    if s == "cloudy":
        return 3
    if s == "fog":
        return 45
    if "snow" in s or "sleet" in s:
        return 73
    if s.startswith("heavyrainshowers"):
        return 82
    if s.startswith("lightrainshowers"):
        return 80
    if s.startswith("rainshowers"):
        return 81
    if s.startswith("heavyrain"):
        return 65
    if s.startswith("lightrain"):
        return 61
    if s.startswith("rain"):
        return 63
    return 3


SEVERITY = [0, 1, 2, 3, 45, 61, 80, 63, 81, 65, 82, 73, 95]


def met_norway():
    url = "https://api.met.no/weatherapi/locationforecast/2.0/compact?lat=%.4f&lon=%.4f" % (LAT, LON)
    j = get_json(url)
    ts = j["properties"]["timeseries"]
    tz = timezone(timedelta(hours=TZ_OFFSET))

    first = ts[0]["data"]
    sym_now = (first.get("next_1_hours") or first.get("next_6_hours") or {}).get("summary", {}).get("symbol_code", "")
    current = {
        "temperature_2m": first["instant"]["details"]["air_temperature"],
        "weather_code": met_to_wmo(sym_now),
        "is_day": 0 if sym_now.endswith("_night") else 1,
    }

    temps = defaultdict(list)
    codes = defaultdict(list)
    for t in ts:
        dt = datetime.strptime(t["time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(tz)
        day = dt.strftime("%Y-%m-%d")
        temps[day].append(t["data"]["instant"]["details"]["air_temperature"])
        nxt = t["data"].get("next_1_hours") or t["data"].get("next_6_hours")
        if nxt and 7 <= dt.hour <= 20:
            codes[day].append(met_to_wmo(nxt["summary"]["symbol_code"]))

    days = sorted(temps)[:5]
    daily = {"time": [], "weather_code": [], "temperature_2m_max": [], "temperature_2m_min": []}
    for d in days:
        c = codes.get(d) or [3]
        # usa o tempo mais frequente; empate -> o mais "forte" (chuva ganha de nuvem)
        cnt = Counter(c)
        top = max(cnt.values())
        code = max((k for k, v in cnt.items() if v == top), key=lambda k: SEVERITY.index(k) if k in SEVERITY else 0)
        daily["time"].append(d)
        daily["weather_code"].append(code)
        daily["temperature_2m_max"].append(round(max(temps[d]), 1))
        daily["temperature_2m_min"].append(round(min(temps[d]), 1))
    return {"current": current, "daily": daily, "source": "met.no"}


def main():
    data = None
    for fn in (open_meteo, met_norway):
        for attempt in range(2):
            try:
                data = fn()
                break
            except Exception as e:  # noqa: BLE001
                print("%s falhou (tentativa %d): %s" % (fn.__name__, attempt + 1, e), file=sys.stderr)
                time.sleep(3)
        if data:
            break
    if not data:
        print("Nenhuma fonte respondeu; mantendo o weather.json anterior.", file=sys.stderr)
        return 0
    data["city"] = CIDADE
    data["updated"] = int(time.time())
    with open("weather.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print(json.dumps(data, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
