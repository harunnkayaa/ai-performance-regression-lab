# AI Performance Regression Lab

**Bir LLM uygulamasındaki gecikme ve maliyet gerilemelerini production'a çıkmadan yakalamak.**

🇬🇧 [English README](README.md)

> Yeni sürüm her soruya hâlâ doğru cevap veriyor, bütün fonksiyonel testler geçiyor.
> Ama sistem artık iki kat yavaş, ya da her istekte %50 daha fazla token harcıyor. Bunu kim, ne zaman fark eder?

Bu repo küçük bir RAG servisi kuruyor. Ardından bu servisin, **tek bir cevabı bile değiştirmeyen altı gerçekçi performans hatası** içeren ikinci bir sürümünü üretiyor. Son olarak, bu hataları merge'den önce yakalaması gereken **istatistiksel bir regresyon kapısı** (gate) kuruyor. Kapının yanlış alarm vermemesi de en az yakalaması kadar önemli.

![her regresyonun etkisi](results/chart_scenarios.png)

## Problem tek bir testte

`tests/test_functional.py`, 200 sorunun tamamını hem baseline'a hem de altı bozuk sürümün her birine gönderir. Ardından cevapların ve gösterilen kaynakların birebir aynı olduğunu doğrular. **Altı sürümün altısı da testi geçer.** Klasik bir test paketi bu hataların hepsini canlıya gönderirdi.

| Enjekte edilen regresyon | Hata (tek küçük kod değişikliği) | Fonksiyonel test ne görür? |
|---|---|---|
| `duplicate_llm_call` | Cevap iki kez üretiliyor; ikinci çağrı yalnızca bir debug log satırını besliyor | aynı cevap |
| `prompt_bloat` | Hiçbir şeyi değiştirmeyen uzun bir sistem prompt'u ve örnekler | aynı cevap |
| `slow_retrieval` | Önceden normalize edilmiş embedding matrisi önbellekten çıkarılmış; her arama 20 bin vektörü float64'te yeniden normalize ediyor | aynı cevap |
| `blocking_llm_client` | `async` handler içinde senkron bir HTTP istemcisi çağrılıyor ve event loop'u kilitliyor | aynı cevap |
| `strict_json_retry` | Katı bir JSON parser, ```` ```json ```` içine alınmış cevabı reddediyor ve modeli iki kez daha çağırıyor | aynı cevap |
| `debug_telemetry` | Span'ler senkron gönderiliyor (span başına bir HTTP çağrısı) ve prompt'un tamamını taşıyor | aynı cevap |

Altı hatanın her biri tek bir ortam değişkeniyle açılır (`PERFLAB_REGRESSIONS=...`). Hepsi normal kod yollarının içindedir: [`pipeline.py`](src/perflab/pipeline.py), [`llm_client.py`](src/perflab/llm_client.py), [`retrieval.py`](src/perflab/retrieval.py), [`telemetry.py`](src/perflab/telemetry.py).

## Sonuçlar

Ölçümler bir MacBook'ta (Apple Silicon, 16 GB) yapıldı. Servisler, mock LLM ve yük üreteci aynı bilgisayarda çalıştı. Tüm tablolar [`results/RESULTS.md`](results/RESULTS.md) dosyasında, her isteğin ham ölçümü [`results/raw/`](results/raw/) klasöründe.

| Başarı kriteri (ölçümden önce belirlendi) | Sonuç |
|---|---|
| 6 regresyonun en az 5'ini yakalamak | **6 / 6**, her biri tüm geçerli koşularda (senaryo başına 5 koşu) |
| Değişmeyen sürümde 20 koşuda en fazla 1 yanlış alarm | **0 / 20** (iki özdeş sürüm arasındaki P95 farkı: −%6,0 … +%3,0) |
| %20 ve üzeri P95 artışlarını yakalamak | Ölçülen P95 artışı %20 ve üzeri olan koşuların **7 / 7**'si (yakalanan en küçük artış: +%15,1; kaçan en büyük artış: +%18,3; +%10 hiç yakalanmıyor: 0/5) |
| %15 ve üzeri token artışlarını yakalamak | %15 ve üzeri token artışı olan koşuların **10 / 10**'u; +%8 bile 5/5 yakalanıyor (+%3,3: 0/5) |
| Telemetri maliyeti %10'un altında | 8 istemcide **+%0,5 P95**, 1 istemcide +%2,6 (gürültü sınırında); model çağrısı dışındaki sunucu süresi (medyan): 1,86 → 1,74 ms (8 istemci), 3,05 → 3,20 ms (1 istemci) |
| Benchmark başarısızsa CI pipeline'ı durdurmak | ✅ çıkış kodu 1 job'ı düşürür; paketleme job'ı ona bağlı |
| Tekrarlanabilir komutlar | ✅ `make experiments` ve `make report` |

| Senaryo | Yakalandı (8 istemci) | P95 gecikme | İstek başına token | İstek başına model çağrısı | Tek istemciyle yakalandı mı? |
|---|---:|---:|---:|---:|---:|
| `duplicate_llm_call` | 5/5 | +%94,9 | +%100 | +%100 | evet |
| `prompt_bloat` | 5/5 | +%4,7 | **+%49,7** | 0 | evet |
| `slow_retrieval` | 4/4 (+1 kararsız) | +%198 | 0 | 0 | evet, **yalnızca retrieval aşaması kontrolüyle** |
| `blocking_llm_client` | 5/5 | **+%949** | 0 | 0 | **hayır** (−%2,7) |
| `strict_json_retry` | 5/5 | +%34 | +%9,9 | +%10 | evet |
| `debug_telemetry` | 5/5 | +%31 | 0 | 0 | hayır (+%10,8) |

### Sayıların anlattığı hikâye

En çarpıcı sonuçla başlayalım. **Event loop'u kilitleyen senkron HTTP istemcisi, tek istemciyle ölçüldüğünde hiçbir şey değiştirmiyor** (−%2,7). Aynı hata 8 eş zamanlı istemcide saniyede ~54 olan işlem kapasitesini 7'ye düşürüyor ve P95'i on katına çıkarıyor. İstekleri tek tek ölçen bir benchmark bu değişikliği onaylardı. Bu yüzden kapı, ölçümleri eş zamanlı yük altında yapar.

İkinci ders, **uçtan uca gecikmenin aşama gerilemelerini saklaması**. Tek istemcide, 15 kat yavaşlamış bir retrieval adımı uçtan uca P95'i yalnızca +%14,6 artırdı. Bu, uçtan uca kontrolü geçmeye yetmedi, çünkü 150 ms'lik model çağrısı toplam sürenin büyük kısmını oluşturuyor. Hatayı, `Server-Timing` başlığından okunan retrieval aşamasının kendi P95 kontrolü yakaladı. Yük altında aynı hata event loop'u da kilitlediği için diğer istekleri de yavaşlatıyor ve etkisi +%198'e çıkıyor.

Üçüncü ders, **maliyetin kendi bütçesine ihtiyaç duyması**. Prompt şişmesi token'ı +%49,7 artırdı ama gecikmeyi yalnızca +%4,7. Bunun nedeni, prompt'u okumanın (prefill) cevap üretmeye (decode) göre çok ucuz olması. Yalnızca gecikmeye bakan bir kapı bu değişikliği geçirirdi; token bütçesi durdurdu.

Dördüncü ders, **ortalamanın kuyruğu (yavaş istekleri) gizleyebilmesi**. Katı JSON parser yalnızca soruların %5'ini etkiliyor ama o istekler üç kat uzun sürüyor. P95 tam bu kuyruğun sınırına denk geldiği için gecikme kontrolü bu senaryoda kararsız. Model çağrısı ve token sayıları ise kesin değerler; hatayı her seferinde yakaladılar.

Son ders, **tek koşunun ölçüm sayılmaması**. Tekrarlı deneylerden önce yaptığım tek bir gürültülü koşu `debug_telemetry`'yi kaçırmıştı. Daha sonra dizüstü bilgisayar deney sırasında uykuya geçtiğinde, tek tek koşular hiç yokken +%55 ve −%43 "değişimler" üretti. Kapı artık böyle verilerle karar vermeyi reddediyor (aşağıda *Ölçüm geçerliliği*).

Kapının sınırları da ölçüldü. Bu dizüstü bilgisayarda, 200 soru ve iki turla gecikme kontrolü yaklaşık +%15'ten büyük P95 artışlarını yakalıyor, +%10'u ise hiç yakalamıyor ([hassasiyet grafiği](results/chart_sensitivity.png)). Token sayıları kesin ölçüldüğü için +%8 bile her seferinde yakalanıyor. Yani gürültü tabanı gecikme tarafında: %15'in altındaki artışları yakalamak için daha fazla tur ya da daha sakin bir makine gerekiyor.

Son olarak telemetrinin kendi maliyeti. Toplu (batch) OpenTelemetry gönderimi ve Prometheus metrikleri ölçülebilir bir maliyet getirmiyor (+%0,5 P95). Aynı span'ler prompt'la birlikte senkron gönderildiğinde ise yük altında P95 +%31 artıyor. Aradaki fark tek satır: `BatchSpanProcessor` yerine `SimpleSpanProcessor`.

## Kapı nasıl karar veriyor?

```mermaid
flowchart LR
    Q[200 Türkçe soru] --> L[kapalı döngü yük üreteci<br/>8 eş zamanlı istemci]
    L -->|A B / B A blokları| A[baseline servis]
    L -->|A B / B A blokları| B[aday servis]
    A & B --> M[mock LLM<br/>OpenAI uyumlu]
    A & B -. OTLP .-> T[(Jaeger / OTLP alıcısı)]
    A & B -. /metrics .-> P[(Prometheus → Grafana)]
    A & B -->|istek başına: gecikme, aşama süreleri, token, model çağrısı| D[dedektör<br/>eşleştirilmiş bootstrap + bütçeler]
    D --> G{kapı}
    G -->|geçti| OK[çıkış 0]
    G -->|regresyon| FAIL[çıkış 1: pipeline durur]
    G -->|ortam kararsız| INC[çıkış 3: tekrar koş]
```

- **Eşleştirilmiş, iç içe ölçüm.** İki sürüm de aynı 200 soruyu cevaplar. Ölçüm blokları A B / B A sırasıyla dönüşümlü koşar; böylece makinedeki yavaş değişimler iki sürümü eşit etkiler. İki sürüm de aynı mock LLM sürecini kullanır; yani "sağlayıcı" sabit tutulur, yalnızca uygulama değişir.
- **"Bütçeden daha kötü, %99 güvenle".** Bir metrik, ancak göreli değişiminin tek yönlü %99 alt güven sınırı bütçeyi aşarsa başarısız sayılır ([`perf-budgets.json`](perf-budgets.json)). Ölçülen değerin bütçeyi aşması tek başına yetmez.
- **İki farklı yeniden örnekleme.** Gecikme *soru bazında* yeniden örneklenir. Bu muhafazakâr bir seçim: iki turla, tek bir sorunun zamanlama gürültüsü kendi başına tahmin edilemez. Token ve model çağrısı ise *sayılan* değerlerdir, zamanlanmaz. Bu yüzden soru seti sabit iş yükü kabul edilir ve yalnızca turlar yeniden örneklenir. Tamamı soruların %5'inden gelen +%10'luk bir token artışı, "belki gürültüdür" değil, faturada +%10'luk bir artıştır. `strict_json_retry`'yi yakalanabilir yapan değişiklik bu oldu.
- **Aşama bazında bütçeler ve mutlak eşikler.** Her pipeline aşamasının (`embed`, `retrieve`, `build_prompt`, `generate`, `parse`) kendi P95 kontrolü vardır. 2 ms'lik mutlak eşik sayesinde milisaniyenin altındaki oynamalar "+%66" diye raporlanmaz.
- **Ölçüm geçerliliği.** Bir sürümün kendi blokları arasında işlem kapasitesi %10'dan fazla oynuyorsa, makine ölçüm sırasında rahatsız edilmiş demektir: başka bir yük, ısınma ya da uyku. Bu durumda sonuç PASS ya da FAIL değil, **INCONCLUSIVE** olur (çıkış kodu 3). CI üç kereye kadar yeniden koşar; sonuç hâlâ kararsızsa pipeline yine durur. 20 temiz A/A koşusunda bu oynama en fazla ~%7 idi. Uykunun bozduğu koşuların hepsi bu kontrole takıldı.

| Bütçe (yerel) | Değer | CI ([`perf-budgets.ci.json`](perf-budgets.ci.json)) |
|---|---|---|
| Uçtan uca P95 gecikme | alt sınır > +%10 | > +%25 (paylaşımlı runner'lar gürültülü) |
| Aşama P95 | alt sınır > +%25 ve ≥ 2 ms | > +%50 ve ≥ 5 ms |
| İstek başına token | alt sınır > +%5 | aynı (sayımlar zamanlamaya bağlı değil) |
| İstek başına model çağrısı | alt sınır > +%5 | aynı |
| Hata oranı / doğruluk | +2 puan / −2 puan | aynı |
| Blok işlem kapasitesi oynaması | ≤ %10 | ≤ %20 |

## Test edilen sistem

- **RAG servisi** ([`api.py`](src/perflab/api.py)). FastAPI'de tek uç nokta, `POST /ask`: embed → retrieve (20.000 parça üzerinde birebir kosinüs araması) → prompt oluşturma → üretim → parse. Her cevap kendi token kullanımını, model çağrılarını ve aşama sürelerini bildirir; aşama süreleri standart `Server-Timing` başlığında da yer alır.
- **Mock LLM** ([`mock_llm.py`](src/perflab/mock_llm.py)). OpenAI uyumlu `/v1/chat/completions` uç noktası. Getirilen bağlamdan deterministik cevap üretir. Gecikmesi `15 ms + 0,03 ms × prompt token + 1 ms × cevap token` formülüne log-normal gürültü eklenerek hesaplanır. Cevapların %10'unu markdown bloğu içinde döndürür, çağrıların %1'inde HTTP 503 hatası verir. API maliyeti sıfırdır ve aynı prompt her zaman aynı token'ları üretir.
- **Veri.** 200 sentetik Türkçe politika sorusu (izin günleri, şifre yenileme, onay limitleri, iade süreleri…). Her sorunun tek bir kaynak belgesi var; bunlara 19.800 deterministik yanıltıcı parça eklenmiş. Baseline 200 sorunun 199'unu doğru cevaplıyor. Tek hata bir retrieval kaçırması; bilerek bırakıldı.
- **Telemetri** ([`telemetry.py`](src/perflab/telemetry.py)). Her aşama için OpenTelemetry span'leri (BatchSpanProcessor → OTLP/HTTP → Jaeger), Prometheus histogramları ve sayaçları, Grafana dashboard'u. `PERFLAB_TELEMETRY=off` ikisini de kapatır; böylece telemetrinin kendi maliyeti ölçülebilir.

## Hızlı başlangıç

```bash
make venv                     # Python ≥ 3.11
make test                     # birim, fonksiyonel eşdeğerlik ve kapı testleri (~1,5 dk)
make bench                    # baseline vs. değişmemiş aday → PASS
make bench-scenario SCENARIO=blocking_llm_client   # → REGRESSION, çıkış kodu 1
```

İki kaynak ağacını karşılaştırmak için, örneğin main dalını çalışma kopyanla:

```bash
git worktree add ../base main
.venv/bin/perflab compare --baseline-src ../base
```

Trace'ler ve dashboard'larla canlı demo (Docker):

```bash
make obs-up                                   # Jaeger :16686, Prometheus :9095, Grafana :3300
make demo SCENARIO=slow_retrieval             # Locust yükü altında baseline :8090 vs aday :8091
```

Mock yerine gerçek bir modelle (Ollama'nın OpenAI uyumlu uç noktası):

```bash
.venv/bin/perflab compare --llm-base-url http://localhost:11434/v1 --llm-model qwen2.5:3b \
    --candidate-regressions prompt_bloat --questions 50
```

Bu README'deki her sayıyı yeniden üretmek için (bilgisayar şarjda, uyanık ve boşta olmalı, ~50 dk):

```bash
make experiments && make report
```

## CI/CD

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) önce testleri çalıştırır. Ardından pull request'in base commit'ini bir `git worktree` olarak açar ve head commit'iyle karşılaştırır. Regresyon varsa `perf-gate` job'ı düşer ve ona bağlı `package` job'ı hiç çalışmaz. Paylaşımlı runner'lar gürültülü olduğu için CI'da gecikme bütçeleri daha geniştir. Token ve çağrı bütçeleri ise aynıdır, çünkü zamanlamaya bağlı değiller. Ayrıntılı gecikme ölçümleri kontrollü bir makinede yapılmalıdır.

[`.github/workflows/regression-demo.yml`](.github/workflows/regression-demo.yml) elle tetiklenen bir workflow'dur: altı senaryodan birini seçersin ve kapının `release` job'ını nasıl durdurduğunu izlersin.

## Sınırlar

- **Mock LLM modeli değil, uygulamayı ölçer.** Bu bilinçli bir tercih: gerçek bir modelle gecikmenin büyük kısmı çıkarım süresi olur ve uygulama regresyonlarını gizler. Ama cevap kalitesi, gerçek token sayıları ve gerçek model gecikmesi için Ollama yolu gerekir.
- **Token sayıları yaklaşık bir tokenizer'dan gelir.** Uygulama ve mock aynı tokenizer'ı kullanır. Göreli değişimler kesindir; mutlak sayılar ise hiçbir gerçek modelinkiyle aynı değildir.
- **Tek dizüstü bilgisayar, tek yük üreteci.** İstemci, servisler ve mock aynı CPU'yu paylaşır. Sayılar büyüklük mertebesini ve tespit davranışını gösterir; bir kapasite benchmark'ı değildir.
- **Eşikleri ölçümden önce ben seçtim.** Sektör standardı değiller. %10'luk kararlılık sınırı ise uykunun bozduğu koşular görüldükten sonra eklendi ve 20 temiz A/A koşusuyla kontrol edildi. Yani ölçümden sonra yapılmış bir seçim ve öyle etiketlendi.

## Yol haritası: "regresyon var"dan "bu regresyon kabul edilebilir mi?"ye

Her yavaşlama bir hata değildir. Doğruluğu %85'ten %96'ya çıkaran bir reranker +400 ms'ye değebilir. Bir sonraki sürüm, **ölçümü** **karardan** ayırıyor:

- **PASS / WARN / FAIL.** Mutlak SLO'lar ve kalite tabanı hiçbir onayla aşılamaz (FAIL). Bu sınırların içinde kalan göreli gerilemeler WARN olur ve ancak onayla geçer.
- **Repoda dosya olarak tutulan, kapsamı sınırlı onaylar** (`perf-waivers/*.json`). Onay, hangi metrik ve aşamanın ne kadar kötüleşebileceğini, hangi kalite artışının gösterilmesi gerektiğini ve onayın ne zaman sona erdiğini belirtir. CODEOWNERS üzerinden yazar dışında biri onaylar; denetim kaydı git geçmişidir. Yavaşlayan bir `rerank` aşaması için verilmiş onay, aynı PR'a gizlice girmiş bir event loop kilidini örtmez.
- **Mock'la bile gerçek olan kalite metrikleri:** retrieval recall@k, kaynak doğruluğu, format geçerliliği. Cevap doğruluğu eşleştirilmiş McNemar testiyle karşılaştırılır ve tespit edilebilecek en küçük fark raporlanır (200 soruda ≈ 4–5 puan). Gerçek cevap kalitesi her gece Ollama ile ölçülür.
- **Üç yeni senaryo:** kasıtlı bir kalite/gecikme trade-off'u (WARN, onayla PASS), aynı trade-off'a gizli bir hata eklenmiş hali (onaya rağmen FAIL) ve daha hızlı ama daha az doğru bir değişiklik (FAIL).

## Repo yapısı

```
src/perflab/            servis, mock LLM, telemetri, regresyon senaryoları
src/perflab/bench/      yük üreteci, süreç yönetimi, dedektör, CLI
experiments/            tekrarlı deneyler ve rapor üretici
results/                RESULTS.md, grafikler, tüm koşular (experiments/*.jsonl, raw/*.json.gz)
observability/          Jaeger, Prometheus, Grafana için docker-compose (+ dashboard)
load/locustfile.py      canlı demo için yük profili
tests/                  birim, fonksiyonel eşdeğerlik, dedektör ve kapı testleri
```

## Lisans

MIT
