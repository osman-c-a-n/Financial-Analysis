#!/usr/bin/env python3
"""
TEFAS & BEFAS Yeni API Otomatik Fon Veri Çekici (v2 - GitHub Actions & Yerel)
- Yeni TEFAS JSON uç noktalarını kullanır:
  * POST https://www.tefas.gov.tr/api/statistics/tefas/getFplFonList
  * POST https://www.tefas.gov.tr/api/funds/fonFiyatBilgiGetir
- v2/funds_config.json içindeki kurumların (İş Portföy, Garanti Portföy,
  Yapı Kredi Portföy, Allianz BES) tüm aktif fonlarını ve özel kodları otomatik çeker.
- Her fon için ay sonu kapanış fiyatlarını ve en güncel günlük fiyatı v2/funds_data.json'a yazar.
- Erken çıkış (circuit breaker) ve anlık log çıktısı (flush=True) içerir; boşa beklemez.
"""

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    import requests as req_lib
    HAS_REQUESTS = True
except ImportError:
    req_lib = None
    HAS_REQUESTS = False

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT_DIR / "v2" / "funds_config.json"
OUTPUT_FILE = ROOT_DIR / "v2" / "funds_data.json"

LIST_URL = "https://www.tefas.gov.tr/api/statistics/tefas/getFplFonList"
PRICE_URL = "https://www.tefas.gov.tr/api/funds/fonFiyatBilgiGetir"
DEFAULT_TOKEN = "ST-tefaswebwse3irfmSBj4iRAzGPbAlS94Se"

TR_UPPER_MAP = str.maketrans("iıöüçşğ", "İIÖÜÇŞĞ")


def log(msg: str, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    print(msg, file=stream, flush=True)


def tr_upper(text: str) -> str:
    return (text or "").translate(TR_UPPER_MAP).upper()


def detect_fund_type(title: str, founder: str, fallback: str = "YAT") -> str:
    combined = tr_upper(f"{title} {founder}")
    if "EMEKLİLİK" in combined or "EMEKLILIK" in combined or "YAŞAM VE EMEKLİLİK" in combined or "YASAM VE EMEKLILIK" in combined:
        return "EMK"
    return fallback


def guess_default_stopaj(fund_type: str, title: str) -> float:
    t = tr_upper(title)
    if fund_type == "EMK":
        return 5.0
    if "HİSSE SENEDİ" in t and "YABANCI" not in t and "SERBEST" not in t:
        return 0.0
    return 15.0


def build_headers(token: str, referer_code: str = "TI1") -> dict[str, str]:
    return {
        "Accept": "*/*",
        "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Origin": "https://www.tefas.gov.tr",
        "Referer": f"https://www.tefas.gov.tr/tr/fon-detayli-analiz/{referer_code}",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    }


def post_json(url: str, payload: dict, headers: dict, session=None, timeout: int = 20) -> tuple[int, dict | None, str]:
    """HTTP status, parsed JSON dict (veya None), hata metni döner."""
    body_bytes = json.dumps(payload).encode("utf-8")
    for attempt in range(1, 3):
        try:
            if session is not None:
                resp = session.post(url, data=body_bytes, headers=headers, timeout=timeout)
                status = resp.status_code
                text = resp.text.strip()
            else:
                req = Request(url, data=body_bytes, headers=headers, method="POST")
                with urlopen(req, timeout=timeout) as resp:
                    status = resp.status
                    text = resp.read().decode("utf-8", errors="ignore").strip()

            if status == 200 and text.startswith("{"):
                return status, json.loads(text), ""
            if status in (401, 403, 404):
                # Yetki veya uç nokta hatasında tekrar deneme yapmadan erken dön
                return status, None, f"HTTP {status}: {text[:120]}"
            err_msg = f"HTTP {status}: {text[:120]}"
        except HTTPError as e:
            if e.code in (401, 403, 404):
                return e.code, None, f"HTTP {e.code}: {e.reason}"
            err_msg = f"HTTP {e.code}: {e.reason}"
        except (URLError, TimeoutError, json.JSONDecodeError, Exception) as e:
            err_msg = str(e)

        if attempt < 2:
            time.sleep(1.2)
    return 0, None, err_msg


def match_institution(title: str, founder: str, institutions: list[dict]) -> tuple[str | None, str]:
    haystack = tr_upper(f"{founder} {title}")
    for inst in institutions:
        for kw in inst.get("keywords", []):
            if tr_upper(kw) in haystack:
                return inst["label"], inst.get("type", "YAT")
    return None, "YAT"


def load_existing() -> dict:
    if OUTPUT_FILE.exists():
        try:
            with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"schema_version": 2, "funds": {}, "months_covered": []}


def fetch_fund_prices(code: str, token: str, periods_to_try: list[int], session=None) -> tuple[list[dict], int, str]:
    headers = build_headers(token, referer_code=code)
    last_status = 0
    last_err = ""
    for per in periods_to_try:
        status, data, err = post_json(
            PRICE_URL,
            {"fonKodu": code, "dil": "TR", "periyod": per},
            headers,
            session=session,
            timeout=20,
        )
        last_status = status
        last_err = err
        if data and isinstance(data.get("resultList"), list) and len(data["resultList"]) > 0:
            return data["resultList"], status, ""
        if status in (401, 403, 404):
            return [], status, err
    return [], last_status, last_err


def main() -> int:
    if not CONFIG_FILE.exists():
        log(f"[HATA] {CONFIG_FILE} bulunamadı.", err=True)
        return 1

    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    institutions = cfg.get("institutions", [])
    extra_codes = cfg.get("extra_codes", [])
    start_ym = cfg.get("start_month", "2023-12")
    token = os.environ.get("TEFAS_BEARER_TOKEN", "").strip() or DEFAULT_TOKEN

    tr_tz = timezone(timedelta(hours=3))
    now_tr = datetime.now(tr_tz)

    log(f"[BİLGİ] TEFAS/BEFAS yeni API senkronizasyonu başlıyor ({now_tr.isoformat(timespec='seconds')})...")

    session = req_lib.Session() if HAS_REQUESTS else None

    # 1. Tüm fon listesini tek istekle çek
    status, list_json, err = post_json(LIST_URL, {}, build_headers(token), session=session, timeout=25)
    if not list_json or not isinstance(list_json.get("data"), list):
        log(f"[HATA] getFplFonList başarısız oldu ({err}). Erken çıkış yapılıyor.", err=True)
        return 1

    raw_list = list_json["data"]
    log(f"[BİLGİ] TEFAS havuzunda toplam {len(raw_list)} kayıt bulundu. Kurum filtresi uygulanıyor...")

    # Hedef fon adaylarını topla: code -> {code, name, group, type}
    targets: dict[str, dict] = {}
    for row in raw_list:
        durum = tr_upper(row.get("durum", ""))
        if durum and "AKT" not in durum:
            continue
        code = str(row.get("fonKod") or "").strip().upper()
        title = str(row.get("unvan") or "").strip()
        founder = str(row.get("kurucuAd") or "").strip()
        if not code:
            continue

        group, inst_type = match_institution(title, founder, institutions)
        if group:
            ftype = detect_fund_type(title, founder, fallback=inst_type)
            targets[code] = {
                "code": code,
                "name": title,
                "group": group,
                "type": ftype,
            }

    # extra_codes her durumda listeye eklenir (kurum listesinde farklı isimle geçse bile)
    for item in extra_codes:
        c = str(item.get("code") or "").strip().upper()
        if not c:
            continue
        if c not in targets:
            targets[c] = {
                "code": c,
                "name": c,
                "group": item.get("group", "Özel Takip"),
                "type": item.get("type", "YAT"),
            }

    log(f"[BİLGİ] Hedeflenen aktif fon sayısı: {len(targets)}")

    if not targets:
        log("[UYARI] Eşleşen fon bulunamadı.", err=True)
        return 0

    existing = load_existing()
    funds_store: dict[str, dict] = existing.get("funds", {}) or {}

    # 2. Önce tek bir pilot fon (TI1 veya ilk fon) ile desteklenen maksimum periyodu tespit et (36 ay -> 12 ay)
    pilot_code = "TI1" if "TI1" in targets else next(iter(targets.keys()))
    supported_long_period = 12
    for candidate_per in (36, 24, 12):
        rows_test, st_test, err_test = fetch_fund_prices(pilot_code, token, [candidate_per], session=session)
        if rows_test:
            supported_long_period = candidate_per
            log(f"[BİLGİ] Pilot fon ({pilot_code}) periyod={candidate_per} ile {len(rows_test)} gün fiyat döndü.")
            break
        if st_test in (401, 403, 404):
            log(f"[HATA] fonFiyatBilgiGetir pilot isteği reddedildi ({err_test}). Erken çıkış.", err=True)
            return 1
    else:
        log(f"[HATA] Pilot fon ({pilot_code}) için fiyat verisi alınamadı. Erken çıkış.", err=True)
        return 1

    # 3. Paralel ancak nazik hızda (6 iş parçacığı) tüm hedef fonların fiyatlarını çek
    target_list = list(targets.values())
    ok_count = 0
    empty_count = 0
    fail_streak = 0
    aborted = False

    def worker(meta: dict):
        code = meta["code"]
        prev_entry = funds_store.get(code)
        # Eğer bu fonun zaten 12+ aylık geçmişi kayıtlıysa yalnızca son 3 ayı çek (günlük güncelleme çok hızlı olur)
        has_history = bool(prev_entry and len(prev_entry.get("monthly", {})) >= 12)
        periods = [3, 12] if has_history else [supported_long_period, 12]
        local_sess = req_lib.Session() if HAS_REQUESTS else None
        rows, st, err_msg = fetch_fund_prices(code, token, periods, session=local_sess)
        if local_sess is not None:
            local_sess.close()
        return meta, rows, st, err_msg

    max_workers = 6
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(worker, meta) for meta in target_list]
        for idx, fut in enumerate(as_completed(futures), 1):
            meta, rows, st, err_msg = fut.result()
            code = meta["code"]

            if not rows:
                if st in (401, 403, 404):
                    fail_streak += 1
                    if fail_streak >= 8 and ok_count == 0:
                        log(f"[HATA] Ardışık erişim hatası ({err_msg}), işlem durduruluyor.", err=True)
                        aborted = True
                        break
                empty_count += 1
            else:
                fail_streak = 0
                ok_count += 1

                # Her ay için en son işlem gününü seç
                best_per_month: dict[str, tuple[str, float]] = {}
                latest_date = ""
                latest_price = None
                api_title = meta["name"]

                for r in rows:
                    t_str = str(r.get("tarih") or "").strip()[:10]
                    fiyat_raw = r.get("fiyat")
                    if not t_str or len(t_str) < 10 or fiyat_raw in (None, "", 0):
                        continue
                    try:
                        price = float(fiyat_raw)
                    except (TypeError, ValueError):
                        continue
                    if price <= 0:
                        continue
                    if r.get("fonUnvan"):
                        api_title = str(r["fonUnvan"]).strip()

                    ym = t_str[:7]
                    if ym >= start_ym:
                        prev_b = best_per_month.get(ym)
                        if prev_b is None or t_str >= prev_b[0]:
                            best_per_month[ym] = (t_str, price)
                    if t_str >= latest_date:
                        latest_date = t_str
                        latest_price = price

                if best_per_month and latest_price is not None:
                    entry = funds_store.get(code)
                    if entry is None:
                        entry = {
                            "code": code,
                            "name": api_title,
                            "group": meta["group"],
                            "type": meta["type"],
                            "default_stopaj": guess_default_stopaj(meta["type"], api_title),
                            "latest_date": latest_date,
                            "latest_price": round(latest_price, 6),
                            "monthly": {},
                        }
                        funds_store[code] = entry
                    else:
                        if api_title:
                            entry["name"] = api_title
                        entry["group"] = meta["group"]
                        entry["type"] = meta["type"]

                    for ym, (_, p_val) in best_per_month.items():
                        entry["monthly"][ym] = round(p_val, 6)
                    if not entry.get("latest_date") or latest_date >= entry["latest_date"]:
                        entry["latest_date"] = latest_date
                        entry["latest_price"] = round(latest_price, 6)

            if idx % 40 == 0 or idx == len(target_list):
                log(f"[BİLGİ] İlerleme: {idx}/{len(target_list)} (Başarılı: {ok_count}, Boş/Verisiz: {empty_count})")

    if session is not None:
        session.close()

    if aborted and ok_count == 0:
        return 1

    # Tüm fonların kapsadığı ayları ve sıralamayı düzenle
    all_months_set = set()
    sorted_funds = {}
    for code in sorted(funds_store.keys()):
        item = funds_store[code]
        item["monthly"] = dict(sorted(item.get("monthly", {}).items()))
        all_months_set.update(item["monthly"].keys())
        sorted_funds[code] = item

    output = {
        "schema_version": 2,
        "source": "TEFAS & BEFAS Yeni API Canlı Senkronizasyon",
        "updated_at": now_tr.isoformat(timespec="seconds"),
        "fund_count": len(sorted_funds),
        "months_covered": sorted(all_months_set),
        "funds": sorted_funds,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, separators=(",", ":"))

    log(f"[BAŞARILI] v2/funds_data.json güncellendi. Toplam {len(sorted_funds)} fon, {len(all_months_set)} ay verisi.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
