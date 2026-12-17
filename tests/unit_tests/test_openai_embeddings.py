"""
Unit tests for the start-up model check in
harmony_api/services/openai_embeddings.py: when OpenAI is unreachable or
rejects the key, importing the module must not fail. The OpenAI models are
then reported as unavailable, as they are with no key, and the log says why.

The openai.OpenAI client is stubbed, so no network is used and no key is
needed:

    python -m pytest tests/unit_tests
"""

import importlib
import sys
import types

import openai
import pytest

BOTH = ["text-embedding-3-large", "text-embedding-ada-002"]


class FakeResponse:
    request = None
    headers = {}
    status_code = 401


def connection_error():
    return openai.APIConnectionError(request=None)


def authentication_error():
    return openai.AuthenticationError(
        "Incorrect API key provided: sk-dummy.", response=FakeResponse(), body=None
    )


class FakeModels:
    def __init__(self, ids=(), error=None):
        self.ids, self.error = list(ids), error

    def list(self):
        if self.error is not None:
            raise self.error
        return [types.SimpleNamespace(id=i) for i in self.ids]


def fake_openai(ids=(), error=None):
    """Stand-in for openai.OpenAI: models.list() answers with ids, or raises
    error. `created` records how the client was constructed."""
    created = []

    class FakeOpenAI:
        def __init__(self, **kwargs):
            created.append(kwargs)
            self.models = FakeModels(ids, error)

    FakeOpenAI.created = created
    return FakeOpenAI


@pytest.fixture
def load(monkeypatch):
    """The module reloaded with the given settings and a stubbed client."""

    def make(client=None, **env):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(openai, "OpenAI", client or fake_openai())
        # The module sets openai.api_key on import: put it back afterwards.
        monkeypatch.setattr(openai, "api_key", None)
        sys.modules.pop("harmony_api.services.openai_embeddings", None)
        return importlib.import_module("harmony_api.services.openai_embeddings")

    yield make
    sys.modules.pop("harmony_api.services.openai_embeddings", None)


def test_a_reachable_service_lists_the_models(load, capsys):
    m = load(fake_openai(ids=BOTH), OPENAI_API_KEY="sk-test")
    assert m.HARMONY_API_AVAILABLE_OPENAI_MODELS_LIST == BOTH
    assert "Checking OpenAI models" in capsys.readouterr().out


def test_a_service_that_lists_only_one_model_filters(load):
    m = load(fake_openai(ids=["text-embedding-3-large"]), OPENAI_API_KEY="sk-test")
    assert m.HARMONY_API_AVAILABLE_OPENAI_MODELS_LIST == ["text-embedding-3-large"]


def test_a_connection_error_leaves_the_models_unavailable(load, capsys):
    m = load(fake_openai(error=connection_error()), OPENAI_API_KEY="sk-test")
    assert m.HARMONY_API_AVAILABLE_OPENAI_MODELS_LIST == []
    out = capsys.readouterr().out
    assert "unavailable" in out
    assert "Connection error." in out


def test_a_rejected_key_leaves_the_models_unavailable(load, capsys):
    m = load(fake_openai(error=authentication_error()), OPENAI_API_KEY="sk-test")
    assert m.HARMONY_API_AVAILABLE_OPENAI_MODELS_LIST == []
    out = capsys.readouterr().out
    assert "unavailable" in out
    assert "Incorrect API key" in out


def test_no_key_never_builds_a_client(load, capsys):
    client = fake_openai(ids=BOTH)
    m = load(client)
    assert m.HARMONY_API_AVAILABLE_OPENAI_MODELS_LIST == []
    assert client.created == []
    assert "Checking OpenAI models" not in capsys.readouterr().out
