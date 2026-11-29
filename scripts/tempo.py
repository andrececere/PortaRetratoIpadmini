#!/usr/bin/env python3
"""Gera weather.json para o porta-retrato (lido pelo iPad mini 1 / iOS 9).

Conteúdo:
- previsão atual, por hora (36 h) e por dia: Open-Meteo; se falhar, MET Norway
- avisos oficiais do INMET para a cidade e a região (mesorregião)
- cotação do dólar e do euro (AwesomeAPI; se falhar, open.er-api.com)

Cada parte é independente: se uma fonte cair, as outras continuam.
"""
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

CIDADE = os.environ.get("CIDADE", "Pelotas")
LAT = float(os.environ.get("LAT", "-31.7654"))
LON = float(os.environ.get("LON", "-52.3376"))
TZ_OFFSET = int(os.environ.get("TZ_OFFSET", "-3"))  # Brasília
# regiões do INMET que interessam (separadas por ;). Pelotas fica no "Sudeste Rio-grandense".
REGIOES = os.environ.get("REGIOES", "Sudeste Rio-grandense;Pelotas")
TZ = timezone(timedelta(hours=TZ_OFFSET))
UA = "PortaRetratoIpadmini/1.1 (github.com/andrececere/PortaRetratoIpadmini)"


def log(*a):
    print(*a, file=sys.stderr)


def get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def get_json(url, timeout=25):
    return json.loads(get(url, timeout))


def retry(fn, tries=2):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            log("%s falhou (tentativa %d): %s" % (fn.__name__, i + 1, e))
            time.sleep(3)
    return None


# ---------------------------------------------------------------- previsão
def open_meteo():
    url = (
        "https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
        "&current=temperature_2m,weather_code,is_day"
        "&hourly=precipitation_probability,precipitation,weather_code,wind_gusts_10m&forecast_hours=36"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum"
        "&timezone=America%%2FSao_Paulo&forecast_days=5" % (LAT, LON)
    )
    j = get_json(url)
    return {
        "current": {k: j["current"][k] for k in ("temperature_2m", "weather_code", "is_day")},
        "hourly": j.get("hourly"),
        "daily": j["daily"],
        "source": "open-meteo",
    }


def met_to_wmo(sym):
    s = (sym or "").split("_")[0]
    if "thunder" in s:
        return 95
    table = {"clearsky": 0, "fair": 1, "partlycloudy": 2, "cloudy": 3, "fog": 45}
    if s in table:
        return table[s]
    if "snow" in s or "sleet" in s:
        return 73
    for pre, code in (("heavyrainshowers", 82), ("lightrainshowers", 80), ("rainshowers", 81),
                      ("heavyrain", 65), ("lightrain", 61), ("rain", 63)):
        if s.startswith(pre):
            return code
    return 3


SEVERITY = [0, 1, 2, 3, 45, 61, 80, 63, 81, 65, 82, 73, 95]


def met_norway():
    url = "https://api.met.no/weatherapi/locationforecast/2.0/compact?lat=%.4f&lon=%.4f" % (LAT, LON)
    ts = get_json(url)["properties"]["timeseries"]
    first = ts[0]["data"]
    sym_now = (first.get("next_1_hours") or first.get("next_6_hours") or {}).get("summary", {}).get("symbol_code", "")
    current = {
        "temperature_2m": first["instant"]["details"]["air_temperature"],
        "weather_code": met_to_wmo(sym_now),
        "is_day": 0 if sym_now.endswith("_night") else 1,
    }
    temps, codes, rain = defaultdict(list), defaultdict(list), defaultdict(float)
    hourly = {"time": [], "precipitation_probability": [], "precipitation": [], "weather_code": [], "wind_gusts_10m": []}
    for t in ts:
        dt = datetime.strptime(t["time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(TZ)
        day = dt.strftime("%Y-%m-%d")
        temps[day].append(t["data"]["instant"]["details"]["air_temperature"])
        n1 = t["data"].get("next_1_hours")
        nxt = n1 or t["data"].get("next_6_hours")
        if n1:
            rain[day] += n1.get("details", {}).get("precipitation_amount", 0) or 0
            if len(hourly["time"]) < 36:
                hourly["time"].append(dt.strftime("%Y-%m-%dT%H:00"))
                hourly["precipitation_probability"].append(None)
                hourly["precipitation"].append(n1.get("details", {}).get("precipitation_amount"))
                hourly["weather_code"].append(met_to_wmo(n1["summary"]["symbol_code"]))
                hourly["wind_gusts_10m"].append(None)
        if nxt and 7 <= dt.hour <= 20:
            codes[day].append(met_to_wmo(nxt["summary"]["symbol_code"]))
    daily = {"time": [], "weather_code": [], "temperature_2m_max": [], "temperature_2m_min": [],
             "precipitation_probability_max": [], "precipitation_sum": []}
    for d in sorted(temps)[:5]:
        cnt = Counter(codes.get(d) or [3])
        top = max(cnt.values())
        code = max((k for k, v in cnt.items() if v == top), key=lambda k: SEVERITY.index(k) if k in SEVERITY else 0)
        daily["time"].append(d)
        daily["weather_code"].append(code)
        daily["temperature_2m_max"].append(round(max(temps[d]), 1))
        daily["temperature_2m_min"].append(round(min(temps[d]), 1))
        daily["precipitation_probability_max"].append(None)
        daily["precipitation_sum"].append(round(rain[d], 1))
    return {"current": current, "hourly": hourly, "daily": daily, "source": "met.no"}


# ---------------------------------------------------------------- avisos do INMET
DIRECOES = {"norte", "sul", "leste", "oeste", "noroeste", "nordeste", "sudoeste", "sudeste",
            "centro", "central", "oriental", "ocidental", "centro-oeste", "centro-sul", "centro-norte"}


def norm(s):
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower().strip()


def expand_areas(txt):
    """'Noroeste, Sudeste, Centro Oriental Rio-grandense' -> nomes completos de cada região."""
    txt = re.sub(r"^\s*Aviso para as [ÁA]reas:\s*", "", txt or "", flags=re.I)
    parts = [p.strip() for p in re.split(r",|\se\s", txt) if p.strip()]
    out, suffix = [], ""
    for p in reversed(parts):
        words = p.split()
        i = 0
        while i < len(words) and norm(words[i]) in DIRECOES:
            i += 1
        if i == len(words):          # só direções: herda o estado do item seguinte
            out.append((p + " " + suffix).strip())
        else:
            out.append(p)
            if i > 0:                # "Sudeste Rio-grandense" -> sufixo "Rio-grandense"
                suffix = " ".join(words[i:])
    return [norm(a) for a in out]


def parse_dt(s):
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", s or "")
    if m:
        y, mo, d, h, mi = map(int, m.groups())
    else:
        m = re.search(r"(\d{2})/(\d{2})/(\d{4})(?:\D+(\d{1,2}):(\d{2}))?", s or "")
        if not m:
            return None
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        h, mi = int(m.group(4) or 0), int(m.group(5) or 0)
    return int(datetime(y, mo, d, h, mi, tzinfo=TZ).timestamp())


def nivel(sev):
    s = norm(sev)
    if "grande perigo" in s:
        return 3
    if "potencial" in s:
        return 1
    if "perigo" in s:
        return 2
    return 1


def alertas_inmet():
    xml = get("https://apiprevmet3.inmet.gov.br/avisos/rss", timeout=40)
    alvos = [norm(r) for r in REGIOES.split(";") if r.strip()]
    now = int(time.time())
    items = re.findall(r"<item>(.*?)</item>", xml, re.S)
    found = {}
    for it in items:
        title = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(r"<title>(.*?)</title>", it, re.S) or [None, ""])[1])).strip()
        desc = (re.search(r"<description>(.*?)</description>", it, re.S) or [None, ""])[1]
        desc = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", desc))
        link = (re.search(r"<guid[^>]*>(.*?)</guid>", it, re.S) or [None, ""])[1]
        f = {}
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", desc, re.S | re.I):
            cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S | re.I)]
            if len(cells) >= 2:
                f[norm(cells[0])] = cells[1]
        if "cancel" in norm(f.get("status", "")):
            continue
        areas = expand_areas(f.get("area", ""))
        if not any(a == alvo or alvo in a for a in areas for alvo in alvos):
            continue
        ini, fim = parse_dt(f.get("inicio")), parse_dt(f.get("fim"))
        if fim and fim < now:
            continue
        if ini and ini > now + 3 * 86400:
            continue
        evento = f.get("evento") or re.sub(r"^Aviso de\s*|\.\s*Severidade.*$", "", title)
        sev = f.get("severidade") or ""
        idm = re.search(r"(\d+)\s*$", link or "")
        a = {"evento": evento, "severidade": sev, "nivel": nivel(sev), "inicio": ini, "fim": fim,
             "link": "https://avisos.inmet.gov.br/" + idm.group(1) if idm else ""}
        k = norm(evento)
        if k not in found or a["nivel"] > found[k]["nivel"] or (a["nivel"] == found[k]["nivel"] and (a["fim"] or 0) > (found[k]["fim"] or 0)):
            found[k] = a
    res = sorted(found.values(), key=lambda a: (-a["nivel"], a["inicio"] or 0))
    log("INMET: %d avisos no feed, %d para %s" % (len(items), len(res), REGIOES))
    return res


# ---------------------------------------------------------------- cotação
def awesome():
    j = get_json("https://economia.awesomeapi.com.br/json/last/USD-BRL,EUR-BRL")
    out = {}
    for k, nome in (("USDBRL", "usd"), ("EURBRL", "eur")):
        out[nome] = {"bid": round(float(j[k]["bid"]), 4), "pct": round(float(j[k].get("pctChange") or 0), 2)}
    return out


def erapi():
    j = get_json("https://open.er-api.com/v6/latest/USD")
    brl, eur = float(j["rates"]["BRL"]), float(j["rates"]["EUR"])
    return {"usd": {"bid": round(brl, 4), "pct": None}, "eur": {"bid": round(brl / eur, 4), "pct": None}}


# ---------------------------------------------------------------- principal
def main():
    try:
        with open("weather.json", encoding="utf-8") as fh:
            old = json.load(fh)
    except Exception:  # noqa: BLE001
        old = {}

    data = retry(open_meteo) or retry(met_norway)
    if not data:
        if not old:
            log("Nenhuma fonte de previsão respondeu e não há arquivo anterior.")
            return 0
        log("Previsão indisponível; mantendo a anterior.")
        data = {k: old[k] for k in ("current", "hourly", "daily", "source") if k in old}
        data["updated"] = old.get("updated")
    else:
        data["updated"] = int(time.time())

    al = retry(alertas_inmet)
    if al is not None:
        data["alerts"], data["alerts_updated"] = al, int(time.time())
    elif old.get("alerts") is not None:  # mantém os anteriores, sem os que já venceram
        now = int(time.time())
        data["alerts"] = [a for a in old["alerts"] if not a.get("fim") or a["fim"] > now]
        data["alerts_updated"] = old.get("alerts_updated")

    fx = retry(awesome) or retry(erapi)
    # referência para a variação do dia: último valor de ontem (quando a fonte não informa)
    hoje = datetime.now(TZ).strftime("%Y-%m-%d")
    ref = old.get("fx_ref")
    if not ref or ref.get("day") != hoje:
        base = old.get("fx") or fx or {}
        ref = {"day": hoje, "usd": (base.get("usd") or {}).get("bid"), "eur": (base.get("eur") or {}).get("bid")}
    data["fx_ref"] = ref
    if fx:
        for k in ("usd", "eur"):
            if fx.get(k) and fx[k].get("pct") is None and ref.get(k):
                fx[k]["pct"] = round((fx[k]["bid"] - ref[k]) / ref[k] * 100, 2)
        fx["updated"] = int(time.time())
        data["fx"] = fx
    elif old.get("fx"):
        data["fx"] = old["fx"]

    data["city"] = CIDADE
    with open("weather.json", "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    print(json.dumps({k: data.get(k) for k in ("city", "source", "current", "alerts", "fx")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
