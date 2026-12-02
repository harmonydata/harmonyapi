"""
Topic labelling of questionnaire items (POST /text/topics).

Each item gets one of a fixed list of common topics (depression, anxiety,
sleep, ...) from its nearest neighbours in a reference corpus of items that
were labelled one by one. A caller shows the suggestions and lets its user
change the label.

The topics in /text/match work at the questionnaire level: each item takes
the tags of its nearest Mental Health Catalogue item, and the catalogue tags
whole questionnaires, so every item of a questionnaire with several subscales
gets the same topics. This labels each item on its own.

No language model runs at request time: the corpus was labelled offline, and
a request costs one embedding per item with the requested model, the same as
matching. The corpus is embedded once per model and kept in memory: in the
background at start-up for the default model, and on first use for any other.

The topic list and corpus are in harmony_api/resources/topics/:

  topics.csv  topic_id, name, description
  corpus.csv  text, topic, construct, source

The corpus holds items from the Mental Health Catalogue (source "catalogue"),
labelled item by item by a language model, and example items written by a
language model for the thinner topics (source "example"). Duplicates are
removed.

Labelling: the item and the corpus are stripped of their question stems
(strip_stem), embedded, and centred on the corpus mean. The 10 nearest
corpus items vote, and a tie goes to the topic with the larger summed
similarity. The winner's share of the vote is the agreement, and at 0.8 or
more the label is marked "auto". Further suggestions are the next distinct
topics in order of nearness.
"""

import csv
import os
import re
import threading
from collections import Counter, defaultdict
from typing import Callable, Dict, List, Optional

import numpy as np

K = 10            # neighbours that vote
POOL = 25         # neighbours searched for further suggestions
CHUNK = 256       # texts per call to the vectorisation function

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "resources", "topics")

# ---------------------------------------------------------------- question stems
#
# Items share wording that says nothing about their topic: a time frame ("In the
# past 4 weeks,"), a frequency lead ("how often did you feel"), a question lead
# ("Have you ever"), and who answers ("I", "My child", "He/she"). Embedding
# models weigh that wording heavily, so "In the past 4 weeks, how often did you
# feel nervous?" sits nearer other 4-week frequency items than nervousness
# items, and parent-report items gather together whatever they ask. Both the
# corpus and the items to label are stripped of these before embedding;
# responses keep the original text.

_WHO = r"(?:you|your\s+(?:child|son|daughter|teen(?:ager)?)|my\s+(?:child|son|daughter|teen(?:ager)?)|" \
       r"the\s+child|this\s+child|he/she|he\s+or\s+she|s/he|he|she|they)"
_SPAN = r"(?:\d+|one|two|three|four|five|six|seven|eight|ten|twelve|few|several)"
_PERIOD = r"(?:days?|weeks?|months?|years?|fortnight)"
_TIME = rf"(?:in|over|during|for|within)\s+(?:the\s+)?(?:past|last|previous)\s+(?:{_SPAN}\s+)?{_PERIOD}"
_AUX = r"(?:do|did|does|have|has|had|are|were|is|was|will|would|could|can)"
_LEADS = [
    re.compile(r"^\(?\d{1,3}[a-z]?[.):]\s+", re.I),                       # item numbers: "3.", "(12)"
    re.compile(r"^\(?[a-z]\)\s+", re.I),                                  # "a)", "(b)"
    re.compile(rf"^{_TIME}\s*[,:\-–]?\s*", re.I),                         # "In the past 4 weeks,"
    re.compile(r"^(?:recently|lately|nowadays|currently|these\s+days|at\s+the\s+moment)\s*,?\s+", re.I),
    re.compile(rf"^(?:about\s+|roughly\s+|on\s+average,?\s+)?how\s+(?:often|frequently|much\s+of\s+the\s+time)"
               rf"(?:\s*,?\s+{_TIME}\s*,?)?\s+{_AUX}\s+{_WHO}\s+(?:been\s+)?", re.I),
    re.compile(rf"^{_AUX}\s+{_WHO}\s+(?:ever\s+|recently\s+|often\s+|usually\s+)?(?:been\s+)?", re.I),
    re.compile(rf"^(?:i|i'm|i've|i'd|{_WHO})\s+(?=[a-z])", re.I),           # who answers
]
_TRAILING_TIME = re.compile(rf"\s*,?\s*{_TIME}\s*[?.!]*\s*$", re.I)
_TRAILING_PUNCT = re.compile(r"[\s?.!:;,]+$")


def strip_stem(text: str) -> str:
    """
    The item's content without its time frame, frequency or question lead, or
    who answers. Falls back to the original when fewer than two words would be
    left. English only: other languages pass through unchanged.
    """
    out = (text or "").strip()
    for _ in range(6):
        before = out
        for pat in _LEADS:
            out = pat.sub("", out, count=1)
        out = _TRAILING_TIME.sub("", out)
        if out == before:
            break
    out = _TRAILING_PUNCT.sub("", out).strip()
    return out if len(out.split()) >= 2 else (text or "").strip()


# ---------------------------------------------------------------- data

def read_topics(path: str) -> List[Dict[str, str]]:
    with open(path, encoding="utf-8", newline="") as f:
        return [r for r in csv.DictReader(f) if (r.get("topic_id") or "").strip()]


def read_corpus(path: str) -> List[Dict[str, str]]:
    with open(path, encoding="utf-8", newline="") as f:
        return [r for r in csv.DictReader(f) if (r.get("text") or "").strip() and (r.get("topic") or "").strip()]


_topics: Optional[List[Dict[str, str]]] = None
_corpus: Optional[List[Dict[str, str]]] = None


def topic_list() -> List[Dict[str, str]]:
    global _topics
    if _topics is None:
        _topics = read_topics(os.path.join(DATA_DIR, "topics.csv"))
    return _topics


def corpus() -> List[Dict[str, str]]:
    global _corpus
    if _corpus is None:
        items = read_corpus(os.path.join(DATA_DIR, "corpus.csv"))
        known = {t["topic_id"] for t in topic_list()}
        unknown = sorted({it["topic"] for it in items} - known)
        if unknown:
            raise ValueError(f"corpus.csv uses topics missing from topics.csv: {unknown}")
        _corpus = items
    return _corpus


# ---------------------------------------------------------------- labelling

def _unit(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=-1, keepdims=True)
    return m / np.where(n == 0, 1, n)


class TopicIndex:
    """
    Nearest-neighbour topic labeller over a labelled corpus of vectors.

    Pure numpy, so it can be tested without a model.
    """

    def __init__(self, vectors: np.ndarray, items: List[Dict[str, str]]):
        if len(vectors) != len(items) or not len(items):
            raise ValueError("need one vector per corpus item, and at least one item")
        raw = _unit(np.asarray(vectors, dtype=np.float32))
        self.mean = raw.mean(axis=0)
        self.raw = raw
        self.centred = _unit(raw - self.mean)
        self.items = items
        self.topics = [it["topic"] for it in items]

    def label(self, vectors: np.ndarray, suggestions: int = 3, auto_threshold: float = 0.8,
              neighbours: int = 0) -> List[dict]:
        if not len(vectors):
            return []
        raw_q = _unit(np.asarray(vectors, dtype=np.float32))
        sims = _unit(raw_q - self.mean) @ self.centred.T
        pool = min(max(POOL, neighbours, K), len(self.items))
        top = np.argpartition(-sims, pool - 1, axis=1)[:, :pool]
        out = []
        for q, row, idx in zip(raw_q, sims, top, strict=True):
            idx = idx[np.argsort(-row[idx])]
            voters = idx[:K]
            votes, weight = Counter(), defaultdict(float)
            for j in voters:
                votes[self.topics[j]] += 1
                weight[self.topics[j]] += float(row[j])
            best = max(votes, key=lambda t: (votes[t], weight[t]))
            ranked = [best]
            for j in idx:
                if len(ranked) >= suggestions:
                    break
                if self.topics[j] not in ranked:
                    ranked.append(self.topics[j])
            subs = Counter(self.items[j].get("construct") for j in voters
                           if self.topics[j] == best and self.items[j].get("construct"))
            agreement = votes[best] / len(voters)
            out.append({
                "topic": best,
                "construct": subs.most_common(1)[0][0] if subs else None,
                "agreement": round(agreement, 3),
                "auto": agreement >= auto_threshold,
                "suggestions": [{"topic": t, "share": round(votes[t] / len(voters), 3)} for t in ranked],
                "neighbours": [{"text": self.items[j]["text"], "topic": self.topics[j],
                                "construct": self.items[j].get("construct") or None,
                                "similarity": round(float(q @ self.raw[j]), 4)}
                               for j in idx[:neighbours]],
            })
        return out


def _embed(texts: List[str], vectorisation_function: Callable) -> np.ndarray:
    parts = [np.asarray(vectorisation_function(texts[i:i + CHUNK]), dtype=np.float32)
             for i in range(0, len(texts), CHUNK)]
    return np.concatenate(parts) if parts else np.zeros((0, 0), dtype=np.float32)


# ---------------------------------------------------------------- one index per model

_locks_lock = threading.Lock()
_locks: Dict[str, threading.Lock] = {}
_indexes: Dict[str, TopicIndex] = {}


def _lock_for(key: str) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(key, threading.Lock())


def model_key(model: dict) -> str:
    return f"{model['framework']}/{model['model']}"


def ready_models() -> List[str]:
    return sorted(_indexes)


def get_index(model: dict, vectorisation_function: Callable) -> TopicIndex:
    """
    The labeller for a model, embedding the corpus with that model on first use
    (or at start-up, for the default model: see warm_up_topics in main.py). A
    request that arrives while a model's corpus is being embedded waits for it.
    """
    key = model_key(model)
    index = _indexes.get(key)
    if index is not None:
        return index
    with _lock_for(key):
        index = _indexes.get(key)
        if index is None:
            items = corpus()
            vectors = _embed([strip_stem(it["text"]) for it in items], vectorisation_function)
            index = TopicIndex(vectors, items)
            _indexes[key] = index
        return index


def label_texts(texts: List[str], model: dict, vectorisation_function: Callable, suggestions: int = 3,
                auto_threshold: float = 0.8, neighbours: int = 0) -> List[dict]:
    index = get_index(model, vectorisation_function)
    if not texts:
        return []
    vectors = _embed([strip_stem(t) for t in texts], vectorisation_function)
    return index.label(vectors, suggestions=suggestions, auto_threshold=auto_threshold, neighbours=neighbours)
