import pytest

from perflab.config import SCENARIOS, Settings, _flag_list
from perflab.corpus import build_corpus, load_questions
from perflab.mock_llm import generate
from perflab.pipeline import build_messages, parse_strict, parse_tolerant
from perflab.tokens import count_message_tokens, count_tokens


def test_token_counter_is_deterministic_and_monotonic():
    assert count_tokens("") == 0
    assert count_tokens("merhaba dünya.") == count_tokens("merhaba dünya.")
    assert count_tokens("kısa") < count_tokens("kısa ama biraz daha uzun bir cümle")


def test_dataset_has_200_questions_with_unique_ids():
    qs = load_questions()
    assert len(qs) == 200
    assert len({q["id"] for q in qs}) == 200


def test_corpus_is_identical_across_builds():
    a, b = build_corpus(50), build_corpus(50)
    assert [c.text for c in a] == [c.text for c in b]
    assert len(a) == 250


def test_unknown_scenario_is_rejected():
    with pytest.raises(ValueError):
        _flag_list("prompt_bloat,not_a_scenario")
    assert _flag_list("prompt_bloat, slow_retrieval") == {"prompt_bloat", "slow_retrieval"}


def test_six_scenarios_are_defined():
    assert len(SCENARIOS) == 6


@pytest.mark.parametrize("content", [
    '{"answer": "22 iş günü", "source": "izin-000"}',
    '```json\n{"answer": "22 iş günü", "source": "izin-000"}\n```',
    'Yanıt şöyle: {"answer": "22 iş günü", "source": "izin-000"} umarım yardımcı olur',
])
def test_tolerant_parser_accepts_common_model_outputs(content):
    assert parse_tolerant(content)["answer"] == "22 iş günü"


def test_strict_parser_rejects_fenced_json():
    with pytest.raises(ValueError):
        parse_strict('```json\n{"answer": "x"}\n```')


def test_prompt_bloat_adds_tokens_but_not_information():
    hits = [(c, 1.0) for c in build_corpus(0)[:4]]
    q = "İnsan Kaynakları biriminde çalışanların yıllık izin hakkı kaç iş günüdür?"
    lean = build_messages(q, hits, Settings())
    bloated = build_messages(q, hits, Settings(regressions=frozenset({"prompt_bloat"})))
    assert count_message_tokens(bloated) > 1.3 * count_message_tokens(lean)
    assert lean[1] == bloated[1]  # same context and question
    assert parse_tolerant(generate(lean)) == parse_tolerant(generate(bloated))


def test_mock_llm_is_deterministic():
    hits = [(c, 1.0) for c in build_corpus(0)[:4]]
    msgs = build_messages("Finans biriminde çalışanların yıllık izin hakkı kaç iş günüdür?", hits, Settings())
    assert generate(msgs) == generate(msgs)
    assert "19 iş günü" in parse_tolerant(generate(msgs))["answer"]
