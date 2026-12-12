"""The RAG pipeline: embed -> retrieve -> build prompt -> generate -> parse.

Each regression scenario is a small, local change in one of these steps.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from .config import Settings
from .llm_client import LLMClient
from .retrieval import VectorIndex, embed
from .telemetry import RequestStats, Telemetry

log = logging.getLogger("perflab.pipeline")

SYSTEM_PROMPT = (
    "Sen şirket içi politika asistanısın. Yalnızca verilen bağlamı kullan. "
    'Yanıtı JSON olarak ver: {"answer": "...", "source": "<belge kimliği>", "explanation": "..."}.'
)

# prompt_bloat: instructions and examples that repeat what the short prompt already says.
BLOATED_SYSTEM_PROMPT = SYSTEM_PROMPT + (
    " Lütfen her zaman nazik, profesyonel ve kurumsal bir dil kullan. Yanıtlarını açık, net ve "
    "anlaşılır biçimde yaz. Bağlamda bulunmayan bilgileri uydurma; emin olmadığın durumlarda "
    "bunu belirt. Yanıtın her zaman geçerli bir JSON nesnesi olmalıdır ve başka metin "
    "içermemelidir. Kaynak alanına yanıtın dayandığı belgenin kimliğini yaz. Açıklama alanında "
    "yanıtın bağlamdaki hangi cümleye dayandığını kısaca anlat. Kullanıcının sorusunu dikkatle "
    "oku ve yalnızca sorulan konuya odaklan. Gereksiz tekrarlardan kaçın.\n"
    "Örnek 1 - Soru: Ankara ofisinde otopark ücreti ne kadardır? "
    'Yanıt: {"answer": "Aylık 750 TL", "source": "ornek-001", "explanation": '
    '"Bağlamdaki otopark politikası belgesine göre ücret aylık 750 TL\'dir."}\n'
    "Örnek 2 - Soru: Uzaktan çalışma talepleri kime iletilir? "
    'Yanıt: {"answer": "Birim yöneticisine", "source": "ornek-002", "explanation": '
    '"Uzaktan çalışma yönergesine göre talepler birim yöneticisine iletilir."}'
)

_PADDING_SENTENCE = "Bu not yalnızca biçim amaçlıdır ve yanıtı etkilemez. "


@dataclass
class Answer:
    answer: str
    source: str | None
    retrieved: list[str]


def build_messages(question: str, hits, settings: Settings) -> list[dict]:
    system = BLOATED_SYSTEM_PROMPT if settings.has("prompt_bloat") else SYSTEM_PROMPT
    context = "\n".join(f"[{i + 1}] ({chunk.id}) {chunk.text}" for i, (chunk, _) in enumerate(hits))
    user = f"Bağlam:\n{context}\n\nSoru: {question}"
    if settings.inject_prompt_pct > 0:
        # Sensitivity experiment: pad the prompt by roughly N % of its characters.
        target_chars = int((len(system) + len(user)) * settings.inject_prompt_pct / 100)
        reps = max(1, round(target_chars / len(_PADDING_SENTENCE)))
        user = _PADDING_SENTENCE * reps + "\n" + user
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_tolerant(content: str) -> dict:
    """Accept bare JSON, JSON in markdown fences, or plain text."""
    text = _FENCE_RE.sub("", content.strip())
    for candidate in (text, *(m.group(0) for m in [_OBJECT_RE.search(text)] if m)):
        try:
            data = json.loads(candidate)
            if isinstance(data, dict) and "answer" in data:
                return data
        except json.JSONDecodeError:
            continue
    return {"answer": content.strip(), "source": None}


def parse_strict(content: str) -> dict:
    """What the strict_json_retry candidate uses: raises on anything but bare JSON."""
    data = json.loads(content)
    if not isinstance(data, dict) or "answer" not in data:
        raise ValueError("missing 'answer'")
    return data


class RagPipeline:
    def __init__(self, settings: Settings, index: VectorIndex, llm: LLMClient, telemetry: Telemetry):
        self.settings = settings
        self.index = index
        self.llm = llm
        self.telemetry = telemetry

    async def answer(self, question: str, stats: RequestStats) -> Answer:
        s, tel = self.settings, self.telemetry

        with tel.stage("embed", stats):
            query_vec = embed(question)

        with tel.stage("retrieve", stats, k=s.top_k) as span:
            hits = self.index.search(query_vec, s.top_k, fast=not s.has("slow_retrieval"))
            if tel.debug:
                for chunk, score in hits:
                    span.add_event("chunk", {"id": chunk.id, "score": score, "text": chunk.text})

        with tel.stage("build_prompt", stats) as span:
            messages = build_messages(question, hits, s)
            if tel.debug:
                span.set_attribute("prompt.messages", json.dumps(messages, ensure_ascii=False))

        with tel.stage("generate", stats) as span:
            result = await self.llm.chat(messages, stats)
            if s.has("duplicate_llm_call"):
                # The bug: a second, identical call whose output only feeds a debug log.
                preview = await self.llm.chat(messages, stats, purpose="debug-log")
                log.debug("model preview: %s", preview.content[:80])
            if s.has("strict_json_retry"):
                for _ in range(2):
                    try:
                        parse_strict(result.content)
                        break
                    except ValueError:  # json.JSONDecodeError is a ValueError
                        result = await self.llm.chat(messages, stats, purpose="json-retry")
            if tel.debug:
                span.set_attribute("completion", result.content)

        with tel.stage("parse", stats):
            data = parse_tolerant(result.content)

        return Answer(answer=str(data.get("answer", "")), source=data.get("source"),
                      retrieved=[chunk.id for chunk, _ in hits])
