"""
Unit tests for the Delosis embedding service client
(harmony_api/services/delosis_embeddings.py) and the in-process fallback in
hugging_face_embeddings.py, with a fake service and stand-in models, so no
weights are loaded and nothing is sent anywhere.

Needs numpy, requests, pydantic-settings and pytest only:

    python -m pytest tests/unit_tests
"""

import importlib
import sys
import types

import numpy as np
import pytest
import requests

MINILM = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MPNET = "sentence-transformers/paraphrase-multilingual-mpnet-base-v2"
MENTAL_HEALTH = "harmonydata/mental_health_harmonisation_1"
E5 = "intfloat/multilingual-e5-base"
DIMS = {"e5": 768, "minilm": 384}

SETTINGS = ("HARMONY_EMBEDDER_URL", "HARMONY_EMBEDDER_TOKEN", "HARMONY_EMBEDDER_MODELS",
            "HARMONY_E5_EMBEDDER_URL", "HARMONY_E5_EMBEDDER_TOKEN")


class FakeResponse:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeService:
    """The embedding service: answers a call without a model name with E5,
    as delosis-embedding-api does. `answer_as` makes it answer with another
    model whatever it was asked for (a service that predates model names);
    `down` refuses connections."""

    def __init__(self, answer_as=None, down=False):
        self.answer_as, self.down = answer_as, down
        self.posts = []

    def post(self, url, json, headers, timeout):
        self.posts.append({"url": url, "json": json, "headers": headers})
        if self.down:
            raise requests.ConnectionError("connection refused")
        name = self.answer_as or json.get("model") or "e5"
        dim = DIMS[name]
        vectors = [[dim ** -0.5] * dim for _ in json["texts"]]
        body = {"vectors": vectors, "embeddings": vectors}
        if json.get("model") or self.answer_as:
            body["model"] = name
        return FakeResponse(body)


class FakeST:
    """Stands in for SentenceTransformer."""

    loaded = []

    def __init__(self, name):
        self.name = name
        self.dim = 384 if "MiniLM" in name else 768
        self.calls = []
        FakeST.loaded.append(name)

    def encode(self, sentences, convert_to_numpy=True, normalize_embeddings=False, **_):
        self.calls.append((list(sentences), normalize_embeddings))
        scale = 1.0 if normalize_embeddings else 5.0
        return np.full((len(sentences), self.dim), scale * self.dim ** -0.5, dtype=np.float32)


@pytest.fixture
def load(monkeypatch):
    """The two modules reloaded with the given settings, a fake service and
    stand-in models."""

    def make(service=None, **env):
        for k in SETTINGS:
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        FakeST.loaded = []
        fake_st_module = types.ModuleType("sentence_transformers")
        fake_st_module.SentenceTransformer = FakeST
        monkeypatch.setitem(sys.modules, "sentence_transformers", fake_st_module)
        from harmony_api.services import delosis_embeddings
        delosis_embeddings = importlib.reload(delosis_embeddings)
        monkeypatch.setattr(delosis_embeddings.time, "sleep", lambda s: None)
        if service is not None:
            monkeypatch.setattr(delosis_embeddings, "_session", service)
        sys.modules.pop("harmony_api.services.hugging_face_embeddings", None)
        hf = importlib.import_module("harmony_api.services.hugging_face_embeddings")
        return delosis_embeddings, hf

    yield make
    sys.modules.pop("harmony_api.services.hugging_face_embeddings", None)


BOTH = {"HARMONY_EMBEDDER_URL": "http://embedder.test:8000", "HARMONY_EMBEDDER_MODELS": "e5,minilm"}


def test_nothing_configured_is_stock_harmony(load):
    d, hf = load()
    assert not d.is_configured() and not d.is_served(MINILM)
    assert FakeST.loaded == [MINILM, MPNET, MENTAL_HEALTH]
    out = hf.get_hugging_face_embeddings_minilm_l12_v2(["I feel sad"])
    assert out.shape == (1, 384)
    assert hf._models[MINILM].calls == [(["I feel sad"], False)]  # unnormalised, as before


def test_the_e5_only_settings_still_mean_e5_without_a_model_name(load):
    service = FakeService()
    d, hf = load(service, HARMONY_E5_EMBEDDER_URL="http://embedder.test:8000")
    assert d.is_configured() and not d.is_served(MINILM)
    assert MINILM in FakeST.loaded
    out = d.get_delosis_e5_embeddings(["I feel sad"])
    assert out.shape == (1, 768)
    sent = service.posts[0]
    assert sent["url"] == "http://embedder.test:8000/text/embed"
    assert sent["json"] == {"texts": ["query: I feel sad"], "prefix": ""}


def test_minilm_is_not_loaded_in_process_when_the_service_serves_it(load):
    d, hf = load(FakeService(), **BOTH)
    assert d.is_served(MINILM) and d.is_configured()
    assert FakeST.loaded == [MPNET, MENTAL_HEALTH]


def test_minilm_goes_to_the_service_by_name_without_a_prefix(load):
    service = FakeService()
    d, hf = load(service, **BOTH)
    out = hf.get_hugging_face_embeddings_minilm_l12_v2(["I feel sad", "I worry"])
    assert out.shape == (2, 384)
    assert service.posts[0]["json"] == {"texts": ["I feel sad", "I worry"], "prefix": "", "model": "minilm"}
    assert MINILM not in FakeST.loaded


def test_e5_is_asked_for_by_name_with_its_prefix(load):
    service = FakeService()
    d, hf = load(service, **BOTH)
    d.get_delosis_e5_embeddings(["x"])
    assert service.posts[0]["json"] == {"texts": ["query: x"], "prefix": "", "model": "e5"}


def test_a_token_is_sent_as_a_bearer(load):
    service = FakeService()
    d, hf = load(service, HARMONY_EMBEDDER_TOKEN="secret", **BOTH)
    d.get_delosis_e5_embeddings(["x"])
    assert service.posts[0]["headers"] == {"Authorization": "Bearer secret"}


def test_big_batches_are_split(load):
    service = FakeService()
    d, hf = load(service, **BOTH)
    out = hf.get_hugging_face_embeddings_minilm_l12_v2([f"item {i}" for i in range(600)])
    assert out.shape == (600, 384)
    assert [len(p["json"]["texts"]) for p in service.posts] == [256, 256, 88]


def test_a_reply_from_another_model_is_never_taken_for_minilm(load):
    # A service that predates model names answers with E5 whatever it is asked.
    service = FakeService(answer_as="e5")
    d, hf = load(service, **BOTH)
    with pytest.raises(RuntimeError, match="answered with e5"):
        d.get_embeddings(["x"], MINILM)


def test_minilm_falls_back_in_process_normalised_when_the_service_is_down(load):
    service = FakeService(down=True)
    d, hf = load(service, **BOTH)
    out = hf.get_hugging_face_embeddings_minilm_l12_v2(["x", "y"])
    assert out.shape == (2, 384)
    assert np.allclose(np.linalg.norm(out, axis=1), 1.0)  # same scale as the service's
    assert len(service.posts) == d.RETRIES
    # For the next minute requests stay in-process without trying the service.
    hf.get_hugging_face_embeddings_minilm_l12_v2(["z"])
    assert len(service.posts) == d.RETRIES
    assert FakeST.loaded.count(MINILM) == 1


def test_the_service_is_tried_again_after_the_pause(load, monkeypatch):
    service = FakeService(down=True)
    d, hf = load(service, **BOTH)
    hf.get_hugging_face_embeddings_minilm_l12_v2(["x"])
    service.down = False
    monkeypatch.setitem(hf._remote_down_until, MINILM, 0.0)
    hf.get_hugging_face_embeddings_minilm_l12_v2(["y"])
    assert service.posts[-1]["json"]["model"] == "minilm"


def test_e5_has_no_in_process_fallback(load):
    d, hf = load(FakeService(down=True), **BOTH)
    with pytest.raises(requests.ConnectionError):
        d.get_delosis_e5_embeddings(["x"])


def test_wrong_dimensions_are_refused(load, monkeypatch):
    service = FakeService()
    d, hf = load(service, **BOTH)
    monkeypatch.setitem(DIMS, "minilm", 768)
    with pytest.raises(RuntimeError, match="not 384-d"):
        d.get_embeddings(["x"], MINILM)


def test_an_unknown_model_name_in_the_settings_is_an_error(load):
    with pytest.raises(ValueError, match="gemma"):
        load(FakeService(), HARMONY_EMBEDDER_URL="http://embedder.test:8000",
             HARMONY_EMBEDDER_MODELS="e5,gemma")


def test_minilm_only(load):
    d, hf = load(FakeService(), HARMONY_EMBEDDER_URL="http://embedder.test:8000",
                 HARMONY_EMBEDDER_MODELS="minilm")
    assert d.is_served(MINILM) and not d.is_configured()


def test_no_texts(load):
    service = FakeService()
    d, hf = load(service, **BOTH)
    assert len(hf.get_hugging_face_embeddings_minilm_l12_v2([])) == 0
    assert service.posts == []
