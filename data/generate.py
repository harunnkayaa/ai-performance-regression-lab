"""Generate the synthetic Turkish knowledge base and the 200 benchmark questions.

Every question has exactly one source document that contains the fact it asks
about, so functional correctness can be checked with a substring match.

    python data/generate.py          # writes data/documents.jsonl, data/questions.jsonl

Distractor chunks (to make vector search realistically large) are not stored:
they are generated deterministically at service start-up (see perflab.corpus).
"""
from __future__ import annotations

import json
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent
SEED = 20261212

DEPARTMENTS = [
    "İnsan Kaynakları", "Finans", "Pazarlama", "Satış", "Hukuk", "Bilgi Teknolojileri",
    "Lojistik", "Üretim", "Kalite Güvence", "Ar-Ge", "Müşteri Hizmetleri", "Satın Alma",
    "Kurumsal İletişim", "İç Denetim", "Tesis Yönetimi", "Veri Bilimi", "Ürün Yönetimi",
    "Bilgi Güvenliği", "Eğitim", "Strateji",
]
SYSTEMS = [
    "VPN", "e-posta", "ERP", "CRM", "muhasebe yazılımı", "bordro sistemi", "dosya sunucusu",
    "kod deposu", "müşteri portalı", "raporlama aracı", "stok yönetim sistemi", "intranet",
    "video konferans sistemi", "yedekleme sunucusu", "test ortamı", "üretim veritabanı",
    "insan kaynakları portalı", "satın alma portalı", "bulut konsolu", "yazıcı sunucusu",
]
CATEGORIES = [
    "bilgisayar", "ofis mobilyası", "yazılım lisansı", "kırtasiye", "sunucu donanımı",
    "danışmanlık hizmeti", "eğitim hizmeti", "araç kiralama", "temizlik malzemesi",
    "reklam hizmeti", "ağ ekipmanı", "telefon", "monitör", "etkinlik organizasyonu",
    "tercüme hizmeti", "güvenlik kamerası", "laboratuvar malzemesi", "ambalaj malzemesi",
    "yedek parça", "bulut hizmeti",
]
PRODUCTS = [
    "Atlas X1", "Atlas X2", "Boreas Pro", "Boreas Mini", "Ceres 300", "Ceres 500",
    "Delta Akıllı Saat", "Delta Kulaklık", "Ege Tablet", "Ege Tablet Plus", "Fırtına Router",
    "Fırtına Mesh", "Gök Dron", "Gök Dron Max", "Hazar Kamera", "Hazar Kamera 4K",
    "İnci Hoparlör", "İnci Soundbar", "Jale Yazıcı", "Jale Tarayıcı",
]
CITIES = [
    "İstanbul", "Ankara", "İzmir", "Bursa", "Antalya", "Adana", "Konya", "Gaziantep",
    "Kayseri", "Eskişehir", "Trabzon", "Samsun", "Diyarbakır", "Erzurum", "Mersin",
    "Denizli", "Sakarya", "Malatya", "Van", "Edirne",
]

FILLER = [
    "Bu kural tüm çalışanlar için bağlayıcıdır ve yıllık olarak gözden geçirilir.",
    "Sorularınız için ilgili birimin iç portal sayfasındaki iletişim formunu kullanabilirsiniz.",
    "Politika, yönetim kurulu kararıyla yürürlüğe girmiştir.",
    "İstisnai durumlarda birim yöneticisinin yazılı onayı aranır.",
    "Değişiklikler kurumsal e-posta ile duyurulur ve intranette yayımlanır.",
    "Uygulama sırasında oluşan sorunlar iç denetim ekibine raporlanmalıdır.",
    "Bu düzenleme önceki tüm yazılı ve sözlü uygulamaların yerine geçer.",
    "Kayıtlar beş yıl boyunca arşivde saklanır.",
]

TEMPLATES = [
    # (domain, entity list, fact template, question template, answer template, number range)
    ("izin", DEPARTMENTS,
     "{e} biriminde çalışanların yıllık izin hakkı {n} iş günüdür.",
     "{e} biriminde çalışanların yıllık izin hakkı kaç iş günüdür?",
     "{n} iş günü", (14, 30)),
    ("bt-guvenlik", SYSTEMS,
     "{e} şifresi en geç {n} günde bir değiştirilmelidir.",
     "{e} şifresi kaç günde bir değiştirilmelidir?",
     "{n} gün", (30, 180)),
    ("satin-alma", CATEGORIES,
     "{e} alımlarında {n} bin TL üzerindeki talepler için genel müdür onayı gerekir.",
     "{e} alımlarında hangi tutarın üzerindeki talepler genel müdür onayı gerektirir?",
     "{n} bin TL", (10, 900)),
    ("iade", PRODUCTS,
     "{e} ürünü için iade süresi teslimattan itibaren {n} gündür.",
     "{e} ürünü için iade süresi kaç gündür?",
     "{n} gün", (7, 60)),
    ("garanti", PRODUCTS,
     "{e} modelinin garanti süresi {n} aydır.",
     "{e} modelinin garanti süresi ne kadardır?",
     "{n} ay", (12, 60)),
    ("harcirah", CITIES,
     "{e} şehrine yapılan iş seyahatlerinde günlük harcırah {n} TL olarak uygulanır.",
     "{e} şehrine yapılan iş seyahatlerinde günlük harcırah ne kadardır?",
     "{n} TL", (900, 4500)),
    ("egitim", DEPARTMENTS,
     "{e} birimi için kişi başı yıllık eğitim bütçesi {n} bin TL olarak belirlenmiştir.",
     "{e} birimi için kişi başı yıllık eğitim bütçesi ne kadardır?",
     "{n} bin TL", (5, 80)),
    ("destek-sla", SYSTEMS,
     "{e} ile ilgili kritik destek taleplerine en geç {n} dakika içinde yanıt verilir.",
     "{e} ile ilgili kritik destek taleplerine en geç kaç dakika içinde yanıt verilir?",
     "{n} dakika", (10, 240)),
    ("kargo", CITIES,
     "{e} adreslerine standart kargo teslim süresi {n} iş günüdür.",
     "{e} adreslerine standart kargo teslim süresi kaç iş günüdür?",
     "{n} iş günü", (1, 9)),
    ("servis", PRODUCTS,
     "{e} cihazının yetkili servis onarım süresi en fazla {n} iş günüdür.",
     "{e} cihazının yetkili servis onarım süresi en fazla kaç iş günüdür?",
     "{n} iş günü", (3, 25)),
]


def main() -> None:
    rng = random.Random(SEED)
    documents, questions = [], []
    for domain, entities, fact_t, q_t, a_t, (lo, hi) in TEMPLATES:
        for entity in entities:
            n = rng.randint(lo, hi)
            doc_id = f"{domain}-{len(documents):03d}"
            filler = rng.sample(FILLER, 3)
            text = " ".join([f"{entity} – {domain} politikası.", fact_t.format(e=entity, n=n), *filler])
            documents.append({"id": doc_id, "domain": domain, "text": text})
            questions.append({
                "id": f"q{len(questions):03d}",
                "question": q_t.format(e=entity),
                "expected": a_t.format(n=n),
                "doc_id": doc_id,
            })
    assert len(questions) == 200, len(questions)
    for name, rows in (("documents.jsonl", documents), ("questions.jsonl", questions)):
        with open(OUT / name, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"wrote {len(documents)} documents and {len(questions)} questions to {OUT}")


if __name__ == "__main__":
    main()
