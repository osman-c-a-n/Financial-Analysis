#!/usr/bin/env python3
"""
TCMB EVDS 3 Otomatik Veri Çekici (GitHub Actions için)
- TÜFE 2003=100 (TP.FG.J0) ve 2025=100 (TP.TUKFIY2025.GENEL) serilerini otomatik zincirler.
- Aylık ortalama USD/TRY (TP.DK.USD.S.YTL) ve EUR/TRY (TP.DK.EUR.S.YTL) kurlarını çeker.
- Mevcut data.json dosyasını bozmadan günceller ve sıralar.
"""

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

EVDS_BASE = "https://evds3.tcmb.gov.tr/igmevdsms-dis"
DATA_FILE = Path(__file__).resolve().parent.parent / "data.json"

MONTH_NAMES = [
    "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"
]


def format_month_label(ym: str) -> str:
    year, month = ym.split("-")
    m_idx = int(month) - 1
    return f"{month}-{year} ({MONTH_NAMES[m_idx]})"


def normalize_ym(tarih_str: str) -> str | None:
    """EVDS Tarih alanını (YYYY-M veya YYYY-MM veya DD-MM-YYYY) YYYY-MM formatına çevirir."""
    if not tarih_str:
        return None
    parts = tarih_str.strip().split("-")
    if len(parts) == 2:
        year, month = int(parts[0]), int(parts[1])
        return f"{year:04d}-{month:02d}"
    if len(parts) == 3:
        # DD-MM-YYYY
        if len(parts[2]) == 4:
            year, month = int(parts[2]), int(parts[1])
            return f"{year:04d}-{month:02d}"
        # YYYY-MM-DD
        year, month = int(parts[0]), int(parts[1])
        return f"{year:04d}-{month:02d}"
    return None


def evds_get(api_key: str, series: str, start_date: str, end_date: str, frequency: int | None = None, aggregation: str | None = None) -> list[dict]:
    params = f"series={series}&startDate={start_date}&endDate={end_date}&type=json"
    if frequency is not None:
        params += f"&frequency={frequency}"
    if aggregation is not None:
        params += f"&aggregationTypes={aggregation}"

    url = f"{EVDS_BASE}/{params}"
    req = Request(
        url,
        headers={
            "key": api_key,
            "Accept": "application/json",
            "User-Agent": "FinansAnaliz-GitHubActions/2.0",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            payload = json.loads(raw)
            return payload.get("items", [])
    except HTTPError as e:
        print(f"[UYARI] EVDS HTTP {e.code} ({series}): {e.reason}", file=sys.stderr)
        return []
    except (URLError, json.JSONDecodeError) as e:
        print(f"[UYARI] EVDS bağlantı/parse hatası ({series}): {e}", file=sys.stderr)
        return []


def compute_monthly_rates_from_index(items: list[dict], field_name: str) -> dict[str, float]:
    """Endeks serisinden aylık yüzde değişim sözlüğü (YYYY-MM -> rate) üretir."""
    parsed: list[tuple[str, float]] = []
    for row in items:
        ym = normalize_ym(row.get("Tarih", ""))
        val = row.get(field_name)
        if ym and val not in (None, "", "ND"):
            try:
                parsed.append((ym, float(val)))
            except ValueError:
                continue

    parsed.sort(key=lambda x: x[0])
    rates: dict[str, float] = {}
    for i in range(1, len(parsed)):
        prev_ym, prev_val = parsed[i - 1]
        curr_ym, curr_val = parsed[i]
        if prev_val > 0:
            # Sadece ardışık ayları oranla (1 ay fark kontrolü)
            py, pm = map(int, prev_ym.split("-"))
            cy, cm = map(int, curr_ym.split("-"))
            if (cy - py) * 12 + (cm - pm) == 1:
                pct = ((curr_val / prev_val) - 1.0) * 100.0
                rates[curr_ym] = round(pct, 2)
    return rates


def extract_monthly_fx(items: list[dict], field_name: str) -> dict[str, float]:
    result: dict[str, float] = {}
    for row in items:
        ym = normalize_ym(row.get("Tarih", ""))
        val = row.get(field_name)
        if ym and val not in (None, "", "ND"):
            try:
                result[ym] = round(float(val), 4)
            except ValueError:
                continue
    return result


def load_existing() -> dict:
    if DATA_FILE.exists():
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"schema_version": 2, "months": []}


def main() -> int:
    api_key = os.environ.get("EVDS_API_KEY", "").strip()
    if not api_key:
        print("[HATA] EVDS_API_KEY ortam değişkeni tanımlı değil. GitHub Repo > Settings > Secrets > Actions altına ekleyin.", file=sys.stderr)
        return 1

    tr_tz = timezone(timedelta(hours=3))
    now_tr = datetime.now(tr_tz)
    end_date = now_tr.strftime("31-12-%Y")
    # 2023 Aralık dahil çekiyoruz ki Ocak 2024 aylık değişimi kaybolmasın
    start_date_old = "01-12-2023"
    start_date_new = "01-01-2025"

    print(f"[BİLGİ] EVDS3 senkronizasyonu başlıyor ({now_tr.isoformat(timespec='seconds')})...")

    # 1. Eski baz TÜFE (2003=100) -> 2024 ve 2025 ayları
    old_items = evds_get(api_key, "TP.FG.J0", start_date_old, end_date)
    old_rates = compute_monthly_rates_from_index(old_items, "TP_FG_J0")
    print(f"[BİLGİ] TP.FG.J0 (2003=100): {len(old_rates)} ay hesaplandı.")

    # 2. Yeni baz TÜFE (2025=100) -> 2025+ ve güncel aylar (öncelikli)
    new_items = evds_get(api_key, "TP.TUKFIY2025.GENEL", start_date_new, end_date)
    new_rates = compute_monthly_rates_from_index(new_items, "TP_TUKFIY2025_GENEL")
    print(f"[BİLGİ] TP.TUKFIY2025.GENEL (2025=100): {len(new_rates)} ay hesaplandı.")

    merged_rates = {}
    merged_rates.update(old_rates)
    merged_rates.update(new_rates)  # 2025=100 yeni resmi seri eski serinin üzerine yazar

    if not merged_rates:
        print("[UYARI] EVDS3'ten TÜFE verisi alınamadı, mevcut data.json korunuyor.", file=sys.stderr)
        return 0

    # 3. Aylık ortalama USD/TRY ve EUR/TRY kurları (frequency=5 -> Aylık, avg)
    fx_items = evds_get(
        api_key,
        "TP.DK.USD.S.YTL-TP.DK.EUR.S.YTL",
        "01-01-2024",
        end_date,
        frequency=5,
        aggregation="avg-avg",
    )
    usd_map = extract_monthly_fx(fx_items, "TP_DK_USD_S_YTL")
    eur_map = extract_monthly_fx(fx_items, "TP_DK_EUR_S_YTL")
    print(f"[BİLGİ] Döviz kurları: USD={len(usd_map)} ay, EUR={len(eur_map)} ay.")

    # 4. Mevcut veri ile birleştir (2024-01 ve sonrası)
    existing = load_existing()
    existing_by_code = {m["code"]: m for m in existing.get("months", [])}

    all_codes = sorted(set(existing_by_code.keys()) | {c for c in merged_rates.keys() if c >= "2024-01"})

    final_months = []
    for code in all_codes:
        prev = existing_by_code.get(code, {})
        rate = merged_rates.get(code, prev.get("rate"))
        if rate is None:
            continue
        usd = usd_map.get(code, prev.get("usd"))
        eur = eur_map.get(code, prev.get("eur"))
        final_months.append({
            "code": code,
            "label": format_month_label(code),
            "rate": round(float(rate), 2),
            "usd": usd,
            "eur": eur,
        })

    output = {
        "schema_version": 2,
        "source": "TCMB EVDS3 Canlı Senkronizasyon (TP.TUKFIY2025.GENEL + TP.FG.J0 + FX)",
        "updated_at": now_tr.isoformat(timespec="seconds"),
        "latest_month": final_months[-1]["code"] if final_months else None,
        "months": final_months,
    }

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"[BAŞARILI] data.json güncellendi. Toplam {len(final_months)} ay, son ay: {output['latest_month']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
