"""
Unit tests for the start-up model check in
harmony_api/services/azure_openai_embeddings.py: when the Azure OpenAI
service is unreachable or rejects the key, importing the module must not
fail. The models are then reported as unavailable and the log says why.

The openai.AzureOpenAI client is stubbed, so no network is used and no key
is needed:

    python -m pytest tests/unit_tests
"""

import importlib
import sys
import types

import openai
import pytest

BOTH = ["fds-text-embedding-ada-002", "fds-text-embedding-3-large"]
ENV = {"AZURE_OPENAI_API_KEY": "test-key", "AZURE_OPENAI_ENDPOINT": "https://endpoint.test"}


def connection_error():
    return openai.APIConnectionError(request=None)


def not_found_error():
    response = types.SimpleNamespace(request=None, headers={}, status_code=404)
    return openai.NotFoundError("The deployment does not exist.", response=response, body=None)


def fake_azure_openai(error=None):
    """Stand-in for openai.AzureOpenAI: embeddings.create() answers with one
    vector, or raises error. `created` records how each client was built."""
    created = []

    class FakeEmbeddings:
        def create(self, model, input):
            if error is not None:
                raise error
            return types.SimpleNamespace(data=[types.SimpleNamespace(embedding=[0.1])])

    class FakeAzureOpenAI:
        def __init__(self, **kwargs):
            created.append(kwargs)
            self.embeddings = FakeEmbeddings()

    FakeAzureOpenAI.created = created
    return FakeAzureOpenAI


@pytest.fixture
def load(monkeypatch):
    """The module reloaded with the given settings and a stubbed client."""

    def make(client=None, **env):
        for k, v in {**ENV, **env}.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        monkeypatch.setattr(openai, "AzureOpenAI", client or fake_azure_openai())
        sys.modules.pop("harmony_api.services.azure_openai_embeddings", None)
        return importlib.import_module("harmony_api.services.azure_openai_embeddings")

    yield make
    sys.modules.pop("harmony_api.services.azure_openai_embeddings", None)


def test_a_reachable_service_lists_the_models(load, capsys):
    client = fake_azure_openai()
    m = load(client)
    assert m.HARMONY_API_AVAILABLE_AZURE_OPENAI_MODELS_LIST == BOTH
    assert len(client.created) == len(BOTH)
    assert "Checking Azure OpenAI models" in capsys.readouterr().out


def test_a_connection_error_leaves_the_models_unavailable(load, capsys):
    m = load(fake_azure_openai(error=connection_error()))
    assert m.HARMONY_API_AVAILABLE_AZURE_OPENAI_MODELS_LIST == []
    out = capsys.readouterr().out
    assert "unavailable" in out
    assert "Connection error." in out


def test_a_missing_deployment_is_still_silently_skipped(load, capsys):
    m = load(fake_azure_openai(error=not_found_error()))
    assert m.HARMONY_API_AVAILABLE_AZURE_OPENAI_MODELS_LIST == []
    assert "unavailable" not in capsys.readouterr().out


def test_no_key_or_endpoint_never_builds_a_client(load):
    client = fake_azure_openai()
    m = load(client, AZURE_OPENAI_API_KEY=None, AZURE_OPENAI_ENDPOINT=None)
    assert m.HARMONY_API_AVAILABLE_AZURE_OPENAI_MODELS_LIST == []
    assert client.created == []
