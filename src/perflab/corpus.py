"""Knowledge base: 200 fact documents + deterministic distractor chunks.

Distractors are generated from a seeded RNG every time the service starts, so
the corpus is identical across processes and machines without committing a
large file.
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

from .config import DATA_DIR

_DISTRACTOR_TEMPLATES = [
    "{e} ile ilgili toplantı notları ekip sitesinde paylaşılmıştır.",
    "{e} konusundaki eğitim videoları önümüzdeki çeyrekte güncellenecektir.",
    "{e} için hazırlanan sunum taslağı yorumlara açıktır.",
    "{e} kapsamındaki proje takvimi bir hafta ertelenmiştir.",
    "{e} hakkında gelen öneriler değerlendirme komitesine iletilmiştir.",
    "{e} sürecinde kullanılan form şablonu yenilenmiştir.",
    "{e} ekibinin aylık bülteni yayımlanmıştır.",
    "{e} ile ilgili anket sonuçları iç portalda görülebilir.",
    "{e} konusunda sık sorulan sorular sayfası hazırlanmaktadır.",
    "{e} birimiyle ortak çalışma grubu kurulmuştur.",
    "{e} için yeni bir pilot uygulama başlatılmıştır.",
    "{e} süreçlerine ilişkin iyileştirme önerileri toplanmaktadır.",
    "{e} hakkındaki duyuru metni kurumsal iletişim tarafından onaylanmıştır.",
    "{e} ile ilgili tedarikçi görüşmeleri devam etmektedir.",
    "{e} konusunda ekiplere bilgilendirme e-postası gönderilmiştir.",
    "{e} kapsamında yapılan harcamalar çeyrek sonunda raporlanır.",
]


@dataclass(frozen=True)
class Chunk:
    id: str
    text: str


def load_documents(data_dir: Path = DATA_DIR) -> list[Chunk]:
    with open(data_dir / "documents.jsonl", encoding="utf-8") as f:
        return [Chunk(d["id"], d["text"]) for d in map(json.loads, f)]


def load_questions(data_dir: Path = DATA_DIR) -> list[dict]:
    with open(data_dir / "questions.jsonl", encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def _entities(documents: list[Chunk]) -> list[str]:
    # The first sentence of every document is "<entity> – <domain> politikası."
    return sorted({d.text.split(" – ", 1)[0] for d in documents})


def build_corpus(distractors: int, data_dir: Path = DATA_DIR, seed: int = 7) -> list[Chunk]:
    documents = load_documents(data_dir)
    entities = _entities(documents)
    rng = random.Random(seed)
    chunks = list(documents)
    for i in range(distractors):
        sentences = [t.format(e=rng.choice(entities))
                     for t in rng.sample(_DISTRACTOR_TEMPLATES, rng.randint(3, 5))]
        chunks.append(Chunk(f"noise-{i:05d}", " ".join(sentences)))
    return chunks
