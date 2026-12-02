"""
MIT License

Copyright (c) 2023 Ulster University (https://www.ulster.ac.uk).
Project: Harmony (https://harmonydata.ac.uk)
Maintainer: Thomas Wood (https://fastdatascience.com)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import bz2
import json
import os
import pickle as pkl
import re
import requests
import uuid
from collections import OrderedDict
from typing import List, Callable
from io import BytesIO

import numpy as np

from harmony.matching.negator import negate
from harmony.schemas.requests.text import Instrument, Question
from harmony_api.constants import (
    GOOGLE_GECKO_MULTILINGUAL,
    GOOGLE_GECKO_003,
    OPENAI_3_LARGE,
    OPENAI_ADA_02,
    HUGGINGFACE_MPNET_BASE_V2,
    HUGGINGFACE_MINILM_L12_V2,
    AZURE_OPENAI_ADA_02,
    AZURE_OPENAI_3_LARGE, HUGGINGFACE_MENTAL_HEALTH_HARMONISATION_1,
    DELOSIS_E5_BASE,
)
from harmony_api.core.settings import get_settings
from harmony_api.services import azure_openai_embeddings
from harmony_api.services import delosis_embeddings
from harmony_api.services import google_embeddings
from harmony_api.services import hugging_face_embeddings
from harmony_api.services import openai_embeddings
from harmony_api.services.azure_openai_embeddings import (
    HARMONY_API_AVAILABLE_AZURE_OPENAI_MODELS_LIST,
)
from harmony_api.services.google_embeddings import (
    HARMONY_API_AVAILABLE_GOOGLE_MODELS_LIST,
)
from harmony_api.services.openai_embeddings import (
    HARMONY_API_AVAILABLE_OPENAI_MODELS_LIST,
)
from harmony_api.services.vectors_cache import VectorsCache

settings = get_settings()

dir_path = os.path.dirname(os.path.realpath(__file__))

# Cache
vectors_cache = VectorsCache()


def get_example_instruments() -> List[Instrument]:
    """Get example instruments"""

    example_instruments = []

    with open(
            str(os.getcwd()) + "/example_questionnaires.json", "r", encoding="utf-8"
    ) as file:
        for line in file:
            instrument = Instrument.model_validate_json(line)
            example_instruments.append(instrument)

    return example_instruments


def get_mhc_embeddings(model_name: str) -> tuple:
    """
    Get mhc embeddings.
    """

    mhc_questions = []
    mhc_all_metadata = []
    mhc_embeddings = np.zeros((0, 0))

    # Only return the MHC embeddings for the Hugging Face models
    if model_name not in [
        HUGGINGFACE_MPNET_BASE_V2["model"],
        HUGGINGFACE_MINILM_L12_V2["model"],
    ]:
        return mhc_questions, mhc_all_metadata, mhc_embeddings

    try:
        data_path = os.path.join(dir_path, "../mhc_embeddings")  # submodule

        with open(
                os.path.join(data_path, "mhc_questions.txt"), "r", encoding="utf-8"
        ) as file:
            for line in file:
                mhc_question = Question(question_text=line)
                mhc_questions.append(mhc_question)

        with open(
                os.path.join(data_path, "mhc_all_metadatas.json"), "r", encoding="utf-8"
        ) as file:
            for line in file:
                mhc_meta = json.loads(line)
                mhc_all_metadata.append(mhc_meta)

        with open(
                os.path.join(
                    data_path, f"mhc_embeddings_{model_name.replace('/', '-')}.npy"
                ),
                "rb",
        ) as file:
            mhc_embeddings = np.load(file, allow_pickle=True)
    except (Exception,) as e:
        print(f"Could not load MHC embeddings {str(e)}")

    return mhc_questions, mhc_all_metadata, mhc_embeddings


def check_model_availability(model: dict) -> bool:
    """
    Check model availability.
    """

    # E5 is served over HTTP, so it is only available when the
    # Delosis embedding service is configured to serve it. Checked before the generic Hugging Face
    # branch because it shares that framework name.
    if model["model"] == DELOSIS_E5_BASE["model"]:
        return delosis_embeddings.is_configured()

    # Hugging Face
    if model["framework"] == "huggingface":
        # No checks required, always return True at the end of this function
        pass

    # OpenAI
    elif model["framework"] == "openai":
        if not settings.OPENAI_API_KEY:
            return False

        # Check model
        if model["model"] not in HARMONY_API_AVAILABLE_OPENAI_MODELS_LIST:
            return False

    # Azure OpenAI
    elif model["framework"] == "azure_openai":
        # Check model
        if model["model"] not in HARMONY_API_AVAILABLE_AZURE_OPENAI_MODELS_LIST:
            return False

    # Google
    elif model["framework"] == "google":
        if not google_embeddings.GOOGLE_APPLICATION_CREDENTIALS_DICT:
            return False

        # Check model
        if model["model"] not in HARMONY_API_AVAILABLE_GOOGLE_MODELS_LIST:
            return False

    return True


def get_cached_text_vectors(
        instruments: List[Instrument], model: dict, query: str | None = None
) -> dict[str, List[float]]:
    """
    Get cached text vectors.

    :param instruments: The instruments.
    :param query: The query.
    :param model: The model.
    """

    cached_text_vectors_dict: dict[str, List[float]] = {}
    for instrument in instruments:
        for question in instrument.questions:
            # Text
            question_text = question.question_text
            question_text_key = vectors_cache.generate_key(
                text=question_text,
                model_framework=model["framework"],
                model_name=model["model"],
            )
            if vectors_cache.has(question_text_key):
                cached_vector = vectors_cache.get(question_text_key)
                cached_text_vectors_dict[question_text] = cached_vector[question_text]

            # Negated text
            negated_text = negate(question_text, instrument.language)
            negated_text_key = vectors_cache.generate_key(
                text=negated_text,
                model_framework=model["framework"],
                model_name=model["model"],
            )
            if vectors_cache.has(negated_text_key):
                cached_vector = vectors_cache.get(negated_text_key)
                cached_text_vectors_dict[negated_text] = cached_vector[negated_text]

    # Get cached vector of query
    if query:
        query_key = vectors_cache.generate_key(
            text=query, model_framework=model["framework"], model_name=model["model"]
        )
        if vectors_cache.has(query_key):
            cached_vector = vectors_cache.get(query_key)
            cached_text_vectors_dict[query] = cached_vector[query]

    return cached_text_vectors_dict


def get_vectorisation_function_for_model(model: dict) -> Callable | None:
    """
    Get vectorisation function for model.

    :param model: The model.
    """

    vectorisation_function: Callable | None = None

    if (
            model["framework"] == HUGGINGFACE_MINILM_L12_V2["framework"]
            and model["model"] == HUGGINGFACE_MINILM_L12_V2["model"]
    ):
        vectorisation_function = (
            hugging_face_embeddings.get_hugging_face_embeddings_minilm_l12_v2
        )

    elif (
            model["framework"] == HUGGINGFACE_MPNET_BASE_V2["framework"]
            and model["model"] == HUGGINGFACE_MPNET_BASE_V2["model"]
    ):
        vectorisation_function = (
            hugging_face_embeddings.get_hugging_face_embeddings_mpnet_base_v2
        )

    elif (
            model["framework"] == HUGGINGFACE_MPNET_BASE_V2["framework"]
            and model["model"] == HUGGINGFACE_MENTAL_HEALTH_HARMONISATION_1["model"]
    ):
        vectorisation_function = (
            hugging_face_embeddings.get_hugging_face_embeddings_harmonydata_mental_health_harmonisation_1
        )

    elif (
            model["framework"] == DELOSIS_E5_BASE["framework"]
            and model["model"] == DELOSIS_E5_BASE["model"]
    ):
        vectorisation_function = delosis_embeddings.get_delosis_e5_embeddings

    elif (
            model["framework"] == OPENAI_ADA_02["framework"]
            and model["model"] == OPENAI_ADA_02["model"]
    ):
        vectorisation_function = openai_embeddings.get_openai_embeddings_ada_02
    elif (
            model["framework"] == OPENAI_3_LARGE["framework"]
            and model["model"] == OPENAI_3_LARGE["model"]
    ):
        vectorisation_function = openai_embeddings.get_openai_embeddings_3_large
    elif (
            model["framework"] == AZURE_OPENAI_3_LARGE["framework"]
            and model["model"] == AZURE_OPENAI_3_LARGE["model"]
    ):
        vectorisation_function = (
            azure_openai_embeddings.get_azure_openai_embeddings_3_large
        )
    elif (
            model["framework"] == AZURE_OPENAI_ADA_02["framework"]
            and model["model"] == AZURE_OPENAI_ADA_02["model"]
    ):
        vectorisation_function = (
            azure_openai_embeddings.get_azure_openai_embeddings_ada_02
        )
    elif (
            model["framework"] == GOOGLE_GECKO_MULTILINGUAL["framework"]
            and model["model"] == GOOGLE_GECKO_MULTILINGUAL["model"]
    ):
        vectorisation_function = (
            google_embeddings.get_google_embeddings_gecko_multilingual
        )
    elif (
            model["framework"] == GOOGLE_GECKO_003["framework"]
            and model["model"] == GOOGLE_GECKO_003["model"]
    ):
        vectorisation_function = google_embeddings.get_google_embeddings_gecko_003

    return vectorisation_function


def assign_missing_ids_to_instruments(
        instruments: List[Instrument],
) -> List[Instrument]:
    """
    Assign missing IDs to instruments.
    """

    # Assign any missing IDs to instruments
    for instrument in instruments:
        if instrument.file_id is None:
            instrument.file_id = uuid.uuid4().hex
        if instrument.instrument_id is None:
            instrument.instrument_id = uuid.uuid4().hex

    return instruments


def create_embeddings_filename_for_model(model: dict) -> str:
    """
    This function will create the embeddings filename for a model.

    :param model: The model.
    """

    filename = f"{model['framework']}_{model['model']}"
    filename = filename.replace("-", "_")
    filename = filename.replace("/", "_")
    filename = f"{filename}_embeddings_all_float16.pkl.bz2"

    return filename
