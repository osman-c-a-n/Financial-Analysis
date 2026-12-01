#!/usr/bin/env python3
"""
TEFAS (YAT) & BEFAS (EMK) Otomatik Fon Veri Çekici (v2 - GitHub Actions)
- v2/funds_config.json içindeki kurumların (İş Portföy, Garanti Portföy,
  Yapı Kredi Portföy, Allianz BES) tüm fonlarını ve özel kodları otomatik çeker.
- İlk çalışmada 2023-12'den bugüne ay sonu kapanış fiyatlarını toplar;
  sonraki çalışmalarda yalnızca eksik ayları + son işlem gününü artımlı (incremental) günceller.
- Mevcut v1 dosyalarına (index.html, data.json) kesinlikle dokunmaz.
"""

import calendar
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    from curl_cffi import requests as http_lib
    USING_CURL_CFFI = True
except ImportError:
    import requests as http_lib
    USING_CURL_CFFI = False

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT_DIR / "v2" / "funds_config.json"
OUTPUT_FILE = ROOT_DIR / "v2" / "funds_data.json"

TEFAS_HOME = "https://www.tefas.gov.tr/TarihselVeriler.aspx"
TEFAS_API = "https://www.tefas.gov.tr/api/DB/BindHistoryInfo"

TR_UPPER_MAP = str.maketrans("iıöüçşğ", "İIÖÜÇŞĞ")


def tr_upper(text: str) -> str:
    return (text or "").translate(TR_UPPER_MAP).upper()


def guess_default_stopaj(fund_type: str, title: str) -> float:
    t = tr_upper(title)
    if fund_type == "EMK":
        # BES fonları sistemde kaldıkça kesinti olmaz; emeklilik çıkışında %5, 10+ yılda %10, <10 yılda %15
        return 5.0
    # Hisse senedi yoğun yerli TL fonları %0 stopaj
    if "HİSSE SENEDİ" in t and "YABANCI" not in t and "SERBEST" not in t:
        return 0.0
    return 15.0


def build_session():
    if USING_CURL_CFFI:
        sess = http_lib.Session(impersonate="chrome124")
    else:
        sess = http_lib.Session()
    sess.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    })
    try:
        sess.get(TEFAS_HOME, timeout=25)
    except Exception as exc:
        print(f"[UYARI] TEFAS ön oturum isteği başarısız: {exc}", file=sys.stderr)
    return sess


def tefas_fetch_range(sess, fontip: str, start_d: date, end_d: date, fonkod: str = "") -> list[dict]:
    payload = {
        "fontip": fontip,
        "sfontur": "",
        "fonkod": fonkod,
        "fongrup": "",
        "bastarih": start_d.strftime("%d.%m.%Y"),
        "bittarih": end_d.strftime("%d.%m.%Y"),
        "fonturkod": "",
        "fonunvantip": "",
    }
    headers = {
        "Referer": TEFAS_HOME,
        "Origin": "https://www.tefas.gov.tr",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }

    for attempt in range(1, 4):
        try:
            resp = sess.post(TEFAS_API, data=payload, headers=headers, timeout=35)
            if resp.status_code == 200:
                text = resp.text.strip()
                if text.startswith("{"):
                    parsed = json.loads(text)
                    return parsed.get("data", []) or []
                print(f"[UYARI] TEFAS JSON dışı yanıt ({fontip} {start_d}..{end_d}, deneme {attempt}): {text[:120]}", file=sys.stderr)
            else:
                print(f"[UYARI] TEFAS HTTP {resp.status_code} ({fontip} {start_d}..{end_d}, deneme {attempt})", file=sys.stderr)
        except Exception as exc:
            print(f"[UYARI] TEFAS istek hatası ({fontip} {start_d}..{end_d}, deneme {attempt}): {exc}", file=sys.stderr)
        time.sleep(2.0 * attempt)
    return []


def parse_tefas_date(raw_val) -> date | None:
    if raw_val is None:
        return None
    s = str(raw_val).strip()
    if s.isdigit():
        ts = int(s)
        if ts > 10_000_000_000:
            ts = ts / 1000.0
        # TEFAS timestamps are midnight TRT (UTC+3)
        dt = datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=3)))
        return dt.date()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def iter_months(start_ym: str, end_d: date) -> list[tuple[int, int]]:
    sy, sm = map(int, start_ym.split("-"))
    out = []
    y, m = sy, sm
    while (y, m) <= (end_d.year, end_d.month):
        out.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


def match_group(fontip: str, code: str, title: str, institutions: list[dict], extra_map: dict[str, dict]) -> str | None:
    if code in extra_map and extra_map[code].get("type", fontip) == fontip:
        return extra_map[code].get("group", "Özel Takip")
    t_up = tr_upper(title)
    for inst in institutions:
        if inst.get("type") != fontip:
            continue
        for kw in inst.get("keywords", []):
            if tr_upper(kw) in t_up:
                return inst["label"]
    return None


def load_existing() -> dict:
    if OUTPUT_FILE.exists():
        try:
            with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"schema_version": 2, "funds": {}, "months_covered": []}


def main() -> int:
    if not CONFIG_FILE.exists():
        print(f"[HATA] {CONFIG_FILE} bulunamadı.", file=sys.stderr)
        return 1

    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    institutions = cfg.get("institutions", [])
    extra_map = {item["code"].upper(): item for item in cfg.get("extra_codes", [])}
    start_ym = cfg.get("start_month", "2023-12")

    tr_tz = timezone(timedelta(hours=3))
    now_tr = datetime.now(tr_tz)
    today = now_tr.date()

    existing = load_existing()
    funds_store: dict[str, dict] = existing.get("funds", {}) or {}
    covered_set: set[str] = set(existing.get("months_covered", []) or [])

    all_months = iter_months(start_ym, today)
    current_ym = f"{today.year:04d}-{today.month:02d}"
    prev_month_date = today.replace(day=1) - timedelta(days=1)
    prev_ym = f"{prev_month_date.year:04d}-{prev_month_date.month:02d}"

    # Hangi ayları çekeceğiz?
    # - Daha önce tamamlanmamış tüm geçmiş aylar
    # - Her zaman içinde bulunduğumuz ay ve bir önceki ay (ay sonu kapanışının kesinleşmesi için)
    months_to_fetch = [
        (y, m) for (y, m) in all_months
        if f"{y:04d}-{m:02d}" not in covered_set
        or f"{y:04d}-{m:02d}" in (current_ym, prev_ym)
    ]

    print(f"[BİLGİ] TEFAS/BEFAS senkronizasyonu başlıyor (curl_cffi={USING_CURL_CFFI})...")
    print(f"[BİLGİ] Kontrol edilecek ay sayısı: {len(months_to_fetch)} / {len(all_months)}")

    sess = build_session()
    total_rows_ingested = 0

    for (y, m) in months_to_fetch:
        ym = f"{y:04d}-{m:02d}"
        last_dom = calendar.monthrange(y, m)[1]
        end_d = min(date(y, m, last_dom), today)
        # Son 6 takvim günü (hafta sonu / resmi tatil kayması için)
        start_d = max(date(y, m, 1), end_d - timedelta(days=6))

        month_got_any = False

        for fontip in ("YAT", "EMK"):
            rows = tefas_fetch_range(sess, fontip, start_d, end_d, fonkod="")
            # Eğer 9 günlük bayram tatiline denk geldiyse pencereyi ayın 15'ine kadar genişlet
            if not rows and start_d.day > 15:
                wider_start = date(y, m, 15)
                rows = tefas_fetch_range(sess, fontip, wider_start, end_d, fonkod="")

            if not rows:
                continue

            month_got_any = True
            # Her fon için bu aydaki EN SON işlem günü fiyatını bul
            best_for_month: dict[str, tuple[date, float, str, str]] = {}
            for row in rows:
                code = str(row.get("FONKODU") or "").strip().upper()
                title = str(row.get("FONUNVAN") or "").strip()
                price_raw = row.get("FIYAT")
                dt = parse_tefas_date(row.get("TARIH"))
                if not code or dt is None or price_raw in (None, "", 0):
                    continue
                try:
                    price = float(price_raw)
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue

                group = match_group(fontip, code, title, institutions, extra_map)
                if not group:
                    continue

                prev_best = best_for_month.get(code)
                if prev_best is None or dt >= prev_best[0]:
                    best_for_month[code] = (dt, price, title, group)

            for code, (dt, price, title, group) in best_for_month.items():
                entry = funds_store.get(code)
                if entry is None:
                    entry = {
                        "code": code,
                        "name": title,
                        "group": group,
                        "type": fontip,
                        "default_stopaj": guess_default_stopaj(fontip, title),
                        "latest_date": dt.isoformat(),
                        "latest_price": round(price, 6),
                        "monthly": {},
                    }
                    funds_store[code] = entry
                else:
                    if title:
                        entry["name"] = title
                    entry["group"] = group

                entry["monthly"][ym] = round(price, 6)
                if not entry.get("latest_date") or dt.isoformat() >= entry["latest_date"]:
                    entry["latest_date"] = dt.isoformat()
                    entry["latest_price"] = round(price, 6)
                total_rows_ingested += 1

            time.sleep(0.45)

        if month_got_any and ym < current_ym:
            covered_set.add(ym)
        print(f"[BİLGİ] {ym} işlendi (toplam fon havuzu: {len(funds_store)})")

    if total_rows_ingested == 0 and len(funds_store) == 0:
        print("[UYARI] TEFAS/BEFAS'tan veri alınamadı (geçici erişim engeli olabilir). Mevcut dosya korunuyor.", file=sys.stderr)
        return 0

    # Fonları kod sırasına ve içindeki ayları tarih sırasına göre düzenle
    sorted_funds = {}
    for code in sorted(funds_store.keys()):
        item = funds_store[code]
        item["monthly"] = dict(sorted(item.get("monthly", {}).items()))
        sorted_funds[code] = item

    output = {
        "schema_version": 2,
        "source": "TEFAS (YAT) & BEFAS (EMK) Otomatik Senkronizasyon",
        "updated_at": now_tr.isoformat(timespec="seconds"),
        "fund_count": len(sorted_funds),
        "months_covered": sorted(covered_set),
        "funds": sorted_funds,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, separators=(",", ":"))

    print(f"[BAŞARILI] v2/funds_data.json güncellendi. Toplam {len(sorted_funds)} fon, {len(covered_set)} tamamlanmış ay.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
