# AgentContinuity

0.1.0a2 kaynak sürümünde durum sorgusu sahip, iş durumu ve kira durumuna göre filtrelenebilir. Filtreler sayfalamadan önce uygulanır.

[![CI](https://github.com/TosunDebug/agent-continuity/actions/workflows/ci.yml/badge.svg)](https://github.com/TosunDebug/agent-continuity/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Birinin elinde olan görevi aynı protokolü kullanan ikinci bir sürecin almasını engelleyin. [İlk kullanım adımlarından](#kurulum-ve-ilk-kullanım) sonra, 30 saniyelik örnek kira süresi içinde:

```text
# Kira worker-one üzerinde. claim-worker-two.json, examples/claim.json dosyasının şu değerlerle kopyasıdır:
# "actor": "worker-two", "request_id": "claim-3", "expected_revision": 1
$ agent-continuity --store ./example-ledger claim --input claim-worker-two.json
{"code":"LEASE_ACTIVE","message":"The task already has an active lease.","ok":false,"schema_version":1}
```

**Tek makinede birlikte çalışan süreçler için alfa koordinasyon çekirdeği.** Görevleri, süreli sahipliği, nesil tabanlı yazma kontrolünü, değiştirilmeyen kontrol noktası beyanlarını ve tekrar isteği kayıtlarını tek SQLite veritabanında tutar.

Python dağıtım adı **tosundebug-agent-continuity**, sürüm **0.1.0a1**, GitHub etiketi **v0.1.0-alpha.1**. Uygulama Python 3.12 veya üstünü gerektirir. Üçüncü taraf çalışma zamanı bağımlılığı yoktur.

[İngilizce kullanım örnekleri](README.md) · [API/CLI sözleşmesi](docs/contract.md) · [Depolama sınırları](docs/storage.md)

## Kurulum ve ilk kullanım

Paket PyPI'de yok ve GitHub sürümüne wheel eklenmedi. Etiketli kaynağı pip ve Git ile kurun (sanal ortam önerilir). Klon yalnız örnek JSON dosyaları için gerekir.

~~~sh
python -m pip install "git+https://github.com/TosunDebug/agent-continuity@v0.1.0-alpha.1"
git clone --depth 1 --branch v0.1.0-alpha.1 https://github.com/TosunDebug/agent-continuity.git
cd agent-continuity
agent-continuity --version
agent-continuity --store ./example-ledger init
agent-continuity --store ./example-ledger create --input examples/create.json
agent-continuity --store ./example-ledger claim --input examples/claim.json
agent-continuity --store ./example-ledger status
~~~

v0.1.0-alpha.2 etiketi yayımlandıktan sonra bu sürümü kurmak için:

~~~sh
python -m pip install "git+https://github.com/TosunDebug/agent-continuity@v0.1.0-alpha.2"
~~~

0.1.0a2 sürümünde süresi dolmuş kiraları Python API ile bulun:

~~~python
from agent_continuity import Ledger
ledger = Ledger("./example-ledger")
expired = ledger.execute("status", {"owner": "worker-one", "state": "claimed",
                                    "lease_state": "expired", "limit": 50})
print(expired["data"])
~~~

Aynı filtreyi komut satırında standart girdiden kullanın:

~~~sh
python -c "import json; print(json.dumps({'lease_state':'expired','limit':50}))" | agent-continuity --store ./example-ledger status --input -
~~~

Kira durumları unowned, active, expired ve clock_unknown değerleridir. Her okumada tek bir saat gözlemi kullanılır. Süre sonu anı expired sayılır. Saat geri giderse sahipli görevler clock_unknown, sahipsiz görevler unowned kalır. Sahip beyanı aktif kira kanıtı değildir. Ayrı sayfa çağrıları arasında zaman ve görevler değişebilir, sayfalar ortak bir anlık görüntü değildir.

## Davranış

Bir işlem başarılı olduğunda görev, olay ve tekrar isteği makbuzu aynı SQLite işlemi içinde kaydedilir. Sahipliğin değişmesi nesli artırır. Mevcut sahibin yazımı için depo/görev/nesil/sahip belirteci, beklenen revizyon, beyan edilen talimat özeti ve geçerli kira gerekir.

Heartbeat revizyonu artırır. Checkpoint yalnız üstveri kaydeder. Release ilerlemeyi koruyup sahipliği bırakır. Sürenin dolması işi tamamlamaz. Reclaim için dolmuş kira, gerekçe, görülen son kontrol noktası ve mevcut işi koruma beyanı gerekir.

Aynı sahip/istek anahtarının aynı içerikle tekrarı geçmiş makbuzunu döndürür; sahipliği yenilemez. Aynı anahtarla farklı içerik IDEMPOTENCY_CONFLICT hatasıdır.

İşlem çıktısı stdout üzerinde tek UTF-8 JSON belgesidir. --json zaten varsayılandır. --help ve --version metin döndürür. Çıkış 0 başarı veya açık geçmiş makbuzudur; 1 koordinasyon önkoşulu hatasıdır; 2 geçersiz girdi, depolama, BUSY, saat veya desteklenmeyen şema hatasıdır.

## Sınırlar

- Nesil kontrolü yalnız bu veritabanı protokolünü kullanan yazıcıları korur. Eski bir sürecin dosya yazmasını veya harici API çağırmasını durduramaz.
- Aktör, talimat özeti, test kanıtı ve Git referansları çağıranın beyanıdır. Araç bunları doğrulamaz; insan onayı veya test başarısı üretmez.
- Depo UUID'si, kanonik gerçek yol, gerçek dosya kimliği ve şema denetlenir. Normal kopya, taşıma, dosya değiştirme ve sembolik/reparse yol kabul edilmez.
- **Eski veritabanının aynı inode/dosya kimliği üzerine yazılması veya tüm dosya sisteminin geri alınması desteklenmez ve algılanacağı garanti edilmez.** Sayaçlar tekrar edebilir. Otomatik geri yükleme, onarım veya taşıma yoktur.
- Saat geriye giderse yeni yazımlar CLOCK_ROLLBACK ile reddedilir. Salt okunur durum ve geçmiş tekrar clock_unknown gösterir. İleri saat sıçraması kirayı erken sonlandırabilir.
- Yerel, SQLite kilitlerini doğru uygulayan dosya sistemi gerekir. Ağ/paylaşımlı depolama desteklenmez. DELETE günlüğü ve FULL senkronizasyon kullanılır; WAL kabul edilmez.

İlk dilim yalnız planned, claimed ve in_progress durumlarını içerir. Tamamlandı/insan onayı iş akışı, bağımlılık yönetimi, Git temizliği, MCP/UI veya gerçek ajan yönetimi içermez.

Yerel alfa doğrulama ortamı Windows 11 / Python 3.12.10 / SQLite 3.49.1'dir. Depodaki Linux/Windows ve Python 3.12/3.15 CI matrisi hedef test kapsamıdır; çalışmış yayın kanıtı olmadan platform desteği iddiası değildir.
