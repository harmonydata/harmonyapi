"""
Tests for topic labelling (harmony_api/services/topics.py).

These need no model and no server. TopicIndex works on vectors, so each fake
topic is a direction in a small space and its reference items are noisy copies
of it. The end-to-end tests pass a fake vectorisation function. The last tests
check the shipped topic list and reference corpus.

Run with `pytest tests/unit_tests`.
"""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from harmony_api.services import topics  # noqa: E402

DIM = 16


def corpus(per_topic, seed=0, noise=0.1):
    """Reference items around one axis per topic, in insertion order of per_topic."""
    rng = np.random.default_rng(seed)
    vecs, items = [], []
    for axis_no, (topic, n) in enumerate(per_topic.items()):
        for i in range(n):
            v = np.zeros(DIM)
            v[axis_no] = 1
            vecs.append(v + rng.normal(0, noise, DIM))
            items.append({"text": f"{topic} {i}", "topic": topic, "construct": f"{topic}_c{i % 2}"})
    return np.array(vecs), items


def axis(*weights):
    v = np.zeros(DIM)
    v[:len(weights)] = weights
    return v


def test_an_item_near_one_topic_gets_it_with_full_agreement():
    index = topics.TopicIndex(*corpus({"sleep": 12, "anxiety": 12, "depression": 12}))
    (r,) = index.label(np.array([axis(0, 1, 0)]))
    assert r["topic"] == "anxiety"
    assert r["agreement"] == 1.0 and r["auto"] is True
    assert r["suggestions"][0] == {"topic": "anxiety", "share": 1.0}


def test_suggestions_are_distinct_and_best_first():
    index = topics.TopicIndex(*corpus({"sleep": 12, "anxiety": 12, "depression": 12}))
    (r,) = index.label(np.array([axis(1, 0.9, 0)]), suggestions=3)
    names = [s["topic"] for s in r["suggestions"]]
    assert len(names) == len(set(names)) == 3
    assert names[0] == r["topic"]
    assert set(names[:2]) == {"sleep", "anxiety"}


def test_a_split_vote_is_not_auto():
    index = topics.TopicIndex(*corpus({"sleep": 12, "anxiety": 12, "depression": 12}, noise=0.3))
    (r,) = index.label(np.array([axis(1, 1, 0)]), auto_threshold=0.8)
    assert r["agreement"] < 0.8
    assert r["auto"] is False


def test_centring_lets_a_small_topic_win_near_its_items():
    # A shared offset in every vector makes raw cosines all high; centring on the
    # corpus mean removes it, so the nearest topic still wins.
    vecs, items = corpus({"big": 30, "small": 12})
    offset = np.full(DIM, 3.0)
    index = topics.TopicIndex(vecs + offset, items)
    (r,) = index.label(np.array([axis(0, 1) + offset]))
    assert r["topic"] == "small"


def test_construct_sub_tag_comes_from_the_winning_topic():
    index = topics.TopicIndex(*corpus({"sleep": 12, "anxiety": 12}))
    (r,) = index.label(np.array([axis(1, 0)]))
    assert r["construct"] in {"sleep_c0", "sleep_c1"}


def test_neighbours_are_returned_only_when_asked():
    index = topics.TopicIndex(*corpus({"sleep": 12, "anxiety": 12}))
    (plain,) = index.label(np.array([axis(1, 0)]))
    (rich,) = index.label(np.array([axis(1, 0)]), neighbours=4)
    assert plain["neighbours"] == []
    assert len(rich["neighbours"]) == 4
    assert all(n["topic"] == "sleep" for n in rich["neighbours"])
    assert all(-1.0 <= n["similarity"] <= 1.0 for n in rich["neighbours"])


def test_a_corpus_smaller_than_the_vote_still_labels():
    index = topics.TopicIndex(*corpus({"sleep": 2, "anxiety": 2}))
    (r,) = index.label(np.array([axis(1, 0)]), neighbours=25)
    assert r["topic"] == "sleep"
    assert len(r["neighbours"]) == 4


def test_no_texts_no_labels():
    index = topics.TopicIndex(*corpus({"sleep": 3}))
    assert index.label(np.zeros((0, DIM))) == []


def test_vectors_and_items_must_match():
    vecs, items = corpus({"sleep": 3})
    with pytest.raises(ValueError):
        topics.TopicIndex(vecs[:2], items)


# ---------------------------------------------------------------- question stems

@pytest.mark.parametrize("item, content", [
    ("In the past 4 weeks, about how often did you feel nervous?", "feel nervous"),
    ("How much of the time during the past 4 weeks have you felt calm and peaceful?", "felt calm and peaceful"),
    ("Over the last 2 weeks, how often have you been bothered by little interest or pleasure in doing things?",
     "bothered by little interest or pleasure in doing things"),
    ("How often do you feel restless or fidgety?", "feel restless or fidgety"),
    ("Have you ever felt annoyed by criticism of your drinking?", "felt annoyed by criticism of your drinking"),
    ("3. Does he/she often lose things?", "lose things"),
    ("My child is a worrier", "is a worrier"),
    ("I worry a lot", "worry a lot"),
    ("Felt nervous in the past week?", "Felt nervous"),
])
def test_strip_stem_keeps_only_the_content(item, content):
    assert topics.strip_stem(item) == content


@pytest.mark.parametrize("item", ["Feeling nervous, anxious or on edge", "Happy", "I worry"])
def test_strip_stem_leaves_content_and_very_short_items_alone(item):
    # nothing to strip, or stripping would leave fewer than two words
    assert topics.strip_stem(item) == item


# ---------------------------------------------------------------- end to end, with a fake model

class FakeModel:
    """Bag-of-words vectors from a fixed vocabulary; records every text it embeds."""

    def __init__(self, vocabulary):
        self.vocabulary = vocabulary
        self.seen = []

    def __call__(self, texts):
        self.seen.extend(texts)
        out = np.zeros((len(texts), len(self.vocabulary)))
        for i, t in enumerate(texts):
            for word in t.lower().split():
                if word in self.vocabulary:
                    out[i, self.vocabulary.index(word)] = 1
        return out


@pytest.fixture
def small_corpus(monkeypatch):
    items = [{"text": f"I feel {w} {n}", "topic": topic, "construct": "", "source": "example"}
             for topic, words in {"sleep": ["sleepless", "tired"], "anxiety": ["nervous", "worried"]}.items()
             for w in words for n in range(6)]
    monkeypatch.setattr(topics, "_corpus", items)
    monkeypatch.setattr(topics, "_topics", [{"topic_id": "sleep", "name": "Sleep", "description": "x"},
                                           {"topic_id": "anxiety", "name": "Anxiety", "description": "x"}])
    monkeypatch.setattr(topics, "_indexes", {})
    return items


def test_label_texts_strips_stems_and_labels_each_item(small_corpus):
    model = FakeModel(["sleepless", "tired", "nervous", "worried", "feel"])
    out = topics.label_texts(["In the past week, how often did you feel nervous?", "Tired all day"],
                             model={"framework": "fake", "model": "bow"}, vectorisation_function=model)
    assert [r["topic"] for r in out] == ["anxiety", "sleep"]
    assert "feel nervous" in model.seen                 # the item was embedded without its stem
    assert "feel sleepless 0" in model.seen             # and so was the corpus ("I" removed)


def test_the_corpus_is_embedded_once_per_model(small_corpus):
    model = FakeModel(["sleepless", "tired", "nervous", "worried"])
    key = {"framework": "fake", "model": "bow"}
    topics.label_texts(["nervous"], model=key, vectorisation_function=model)
    after_first = len(model.seen)
    topics.label_texts(["tired"], model=key, vectorisation_function=model)
    assert len(model.seen) == after_first + 1
    assert topics.ready_models() == ["fake/bow"]


# ---------------------------------------------------------------- shipped data

def test_shipped_topics_have_names_and_descriptions():
    rows = topics.read_topics(os.path.join(topics.DATA_DIR, "topics.csv"))
    assert len(rows) >= 10
    assert len({r["topic_id"] for r in rows}) == len(rows)
    assert all(r["name"].strip() and r["description"].strip() for r in rows)


def test_shipped_corpus_covers_every_topic_with_known_ids():
    known = {r["topic_id"] for r in topics.read_topics(os.path.join(topics.DATA_DIR, "topics.csv"))}
    items = topics.read_corpus(os.path.join(topics.DATA_DIR, "corpus.csv"))
    used = {it["topic"] for it in items}
    assert used == known, f"topics with no reference items: {sorted(known - used)}"
    assert all(it["source"] in {"catalogue", "example"} for it in items)
