import threading
import time

import numpy as np
from sentence_transformers import SentenceTransformer

from harmony_api.constants import HUGGINGFACE_MINILM_L12_V2, HUGGINGFACE_MPNET_BASE_V2, \
    HUGGINGFACE_MENTAL_HEALTH_HARMONISATION_1
from harmony_api.services import delosis_embeddings

HUGGING_FACE_MODEL_NAMES = [
    HUGGINGFACE_MINILM_L12_V2["model"],
    HUGGINGFACE_MPNET_BASE_V2["model"],
    HUGGINGFACE_MENTAL_HEALTH_HARMONISATION_1["model"],
]

# After the Delosis embedding service fails, embed in-process for this long
# before trying it again, so requests don't each wait for its retries.
REMOTE_RETRY_AFTER_SECONDS = 60

_models: dict[str, SentenceTransformer] = {}
_load_lock = threading.Lock()
_remote_down_until: dict[str, float] = {}


def _get_model(model_name: str) -> SentenceTransformer:
    """The in-process model, loaded on first use."""
    model = _models.get(model_name)
    if model is None:
        with _load_lock:
            model = _models.get(model_name)
            if model is None:
                print(f"INFO:\t  Loading Hugging Face model {model_name}...")
                model = SentenceTransformer(model_name)
                _models[model_name] = model
    return model


# Load Hugging Face sentence transformers at start-up, except the ones the
# Delosis embedding service serves (see delosis_embeddings.py): those are only
# loaded here if the service fails.
print("INFO:\t  Checking Hugging Face models...")
for _model_name in HUGGING_FACE_MODEL_NAMES:
    if delosis_embeddings.is_served(_model_name):
        print(f"INFO:\t  {_model_name} is served by the Delosis embedding service")
    else:
        _get_model(_model_name)


def __get_hugging_face_embeddings(texts: list[str], model_name: str) -> np.ndarray:
    """
    :param texts: List of texts.
    :param model_name: The model name.

    Get Hugging Face embeddings.
    """

    if not texts:
        return np.array([])

    if model_name not in HUGGING_FACE_MODEL_NAMES:
        return []

    served = delosis_embeddings.is_served(model_name)
    if served and time.monotonic() >= _remote_down_until.get(model_name, 0.0):
        try:
            return delosis_embeddings.get_embeddings(texts, model_name)
        except Exception as e:
            _remote_down_until[model_name] = time.monotonic() + REMOTE_RETRY_AFTER_SECONDS
            print(
                f"WARNING:\t  Delosis embedding service failed for {model_name} ({e}); "
                f"embedding in-process for {REMOTE_RETRY_AFTER_SECONDS} s"
            )

    # The service's vectors are unit length. When it serves this model, the
    # in-process fallback normalises too, so every vector for it in this process
    # has the same scale (k-means and HDBSCAN clustering use raw vectors).
    return _get_model(model_name).encode(
        sentences=texts, convert_to_numpy=True, normalize_embeddings=served
    )


def get_hugging_face_embeddings_mpnet_base_v2(texts: list[str]) -> np.ndarray:
    """
    :param texts: List of texts.

    Get Hugging Face embeddings.
    """

    return __get_hugging_face_embeddings(
        texts=texts, model_name=HUGGINGFACE_MPNET_BASE_V2["model"]
    )


def get_hugging_face_embeddings_minilm_l12_v2(texts: list[str]) -> np.ndarray:
    """
    :param texts: List of texts.

    Get Hugging Face embeddings.
    """

    return __get_hugging_face_embeddings(
        texts=texts, model_name=HUGGINGFACE_MINILM_L12_V2["model"]
    )


def get_hugging_face_embeddings_harmonydata_mental_health_harmonisation_1(texts: list[str]) -> np.ndarray:
    """
    :param texts: List of texts.

    Get Hugging Face embeddings.
    """

    return __get_hugging_face_embeddings(
        texts=texts, model_name=HUGGINGFACE_MENTAL_HEALTH_HARMONISATION_1["model"]
    )
