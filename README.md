# TCMB Enflasyon, Maaş Erimesi & Stopajlı Portföy Analiz Paneli

Tamamen ücretsiz, sunucusuz, **GitHub Actions + GitHub Pages** üzerinde kendi kendine güncellenen kişisel finans ve reel getiri analiz uygulaması.

## Mimari Nasıl Çalışır?

1. **GitHub Actions (`update-data.yml`)** her ayın 3–6'sında (TÜİK açıklamasını takiben) ve her Pazartesi otomatik çalışır.
2. **`scripts/fetch_data.py`** dosyası `EVDS_API_KEY` gizli anahtarını HTTP Header olarak gönderip **TCMB EVDS 3**'ten (`evds3.tcmb.gov.tr/igmevdsms-dis`) şu verileri çeker:
   - `TP.FG.J0` (2003=100 TÜFE) + `TP.TUKFIY2025.GENEL` (2025=100 TÜFE) zincirlenmiş aylık enflasyon oranları
   - `TP.DK.USD.S.YTL` ve `TP.DK.EUR.S.YTL` aylık ortalama döviz kurları
3. Güncel veriler `data.json` dosyasına commit edilir.
4. **`index.html`** açıldığında `./data.json` dosyasını otomatik indirir (yeni aylar kendiliğinden listeye eklenir).

## 3 Dakikada Kurulum

1. GitHub'da yeni bir **Public** (veya Pro hesabınız varsa Private) repo oluşturun ve bu klasördeki tüm dosyaları (`.github` klasörü dahil) yükleyin.
2. **TCMB EVDS 3 API Anahtarı alın:**
   - [evds3.tcmb.gov.tr](https://evds3.tcmb.gov.tr/) adresinden giriş yapıp profilinizden ücretsiz API anahtarınızı kopyalayın.
3. **GitHub Secret ekleyin:**
   - Repo → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**
   - Name: `EVDS_API_KEY`
   - Secret: Kopyaladığınız EVDS anahtarı
4. **GitHub Pages açın:**
   - Repo → **Settings** → **Pages** → Source: **Deploy from a branch** → Branch: `main` / `(root)` → **Save**.
5. **İlk veriyi hemen çekin:**
   - Repo → **Actions** → **TCMB EVDS3 Veri Güncelleme** → **Run workflow**.

Artık `https://<kullanici-adin>.github.io/<repo-adin>/` adresini telefon veya bilgisayarda açtığınızda her zaman en güncel aylarla çalışır. İsterseniz yerel diskinizdeki `index.html` içinden **Ayarlar → Uzak JSON URL** kısmına kendi GitHub Raw `data.json` linkinizi girerek lokalde de otomatik güncel tutabilirsiniz.
