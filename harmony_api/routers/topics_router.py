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


from collections import Counter
from typing import List, Optional

from fastapi import APIRouter, status
from harmony.schemas.requests.text import DEFAULT_MATCH_PARAMETERS, MatchParameters
from pydantic import BaseModel, Field

from harmony_api import dependencies, helpers, http_exceptions
from harmony_api.services import topics

router = APIRouter(prefix="/text")


class TopicsBody(BaseModel):
    texts: List[str] = Field(description="Questionnaire items to label, e.g. every item of an uploaded instrument",
                             max_length=2000)
    parameters: MatchParameters = Field(DEFAULT_MATCH_PARAMETERS, description="The model to embed the items with, "
                                                                              "as in /text/match")
    suggestions: int = Field(3, ge=1, le=10, description="How many distinct topics to suggest per item, best first")
    auto_threshold: float = Field(0.8, ge=0.0, le=1.0,
                                  description="Mark the label 'auto' when at least this share of the 10 nearest "
                                              "reference items agree")
    neighbours: int = Field(0, ge=0, le=25,
                            description="Return this many nearest reference items per item, as evidence for the label")
    model_config = {
        "json_schema_extra": {
            "example": {
                "texts": [
                    "Feeling nervous, anxious or on edge",
                    "Over the last 2 weeks, how often have you been bothered by trouble falling or staying asleep?",
                    "Restless, overactive, cannot stay still for long",
                ],
            }
        }
    }


class TopicSuggestion(BaseModel):
    topic: str = Field(description="Topic id, from GET /text/topics")
    name: str = Field(description="Display name of the topic")
    share: float = Field(description="Share of the 10 nearest reference items with this topic")


class TopicNeighbour(BaseModel):
    text: str = Field(description="A reference item")
    topic: str = Field(description="Its topic")
    # "construct" is also a BaseModel method, so the field takes the name through an alias
    construct_: Optional[str] = Field(None, alias="construct", description="Its finer construct, under the topic")
    similarity: float = Field(description="Cosine similarity to the item")


class ItemTopics(BaseModel):
    text: str = Field(description="The item, as sent")
    topic: str = Field(description="Best topic id")
    name: str = Field(description="Display name of the best topic")
    construct_: Optional[str] = Field(None, alias="construct",
                                      description="Finer construct under the best topic, e.g. sleep_problems or worry. "
                                                  "Optional detail: less reliable than the topic.")
    agreement: float = Field(description="Share of the 10 nearest reference items that have the best topic")
    auto: bool = Field(description="agreement >= auto_threshold: safe to apply without asking. Otherwise show the "
                                   "suggestions and let the user choose.")
    suggestions: List[TopicSuggestion] = Field(description="Distinct topics, best first")
    neighbours: Optional[List[TopicNeighbour]] = Field(None, description="Nearest reference items, if asked for")


class TopicsResponse(BaseModel):
    items: List[ItemTopics] = Field(description="One entry per text, in the order sent")


class TopicInfo(BaseModel):
    topic: str = Field(description="Topic id")
    name: str = Field(description="Display name")
    description: str = Field(description="What the topic covers")
    reference_items: int = Field(description="Reference items with this topic")


class TopicListResponse(BaseModel):
    topics: List[TopicInfo] = Field(description="Every topic an item can be labelled with")
    reference_items: int = Field(description="Reference items in all")
    ready_models: List[str] = Field(description="Models whose reference vectors are already computed. The first "
                                                "POST /text/topics with any other model computes them first.")


def warm_up_topics():
    """
    Embed the reference items with the default model, so the first request does not wait for it. Runs in a
    background thread at start-up; a failure is logged and leaves the model to be embedded on first use.
    """

    model_dict = DEFAULT_MATCH_PARAMETERS.model_dump(mode="json")
    try:
        if not helpers.check_model_availability(model_dict):
            return
        vectorisation_function = helpers.get_vectorisation_function_for_model(model=model_dict)
        if vectorisation_function:
            topics.get_index(model_dict, vectorisation_function)
            print(f"INFO:\t  Topic labelling ready for {topics.model_key(model_dict)}")
    except Exception as e:
        print(f"WARNING:\t  Could not prepare topic labelling at start-up: {e}")


@router.get(path="/topics", response_model=TopicListResponse, status_code=status.HTTP_200_OK)
def list_topics() -> TopicListResponse:
    """
    The topics that POST /text/topics labels items with.
    """

    counts = Counter(item["topic"] for item in topics.corpus())
    return TopicListResponse(
        topics=[TopicInfo(topic=t["topic_id"], name=t["name"], description=t["description"],
                          reference_items=counts.get(t["topic_id"], 0)) for t in topics.topic_list()],
        reference_items=len(topics.corpus()),
        ready_models=topics.ready_models(),
    )


@router.post(path="/topics", response_model=TopicsResponse, status_code=status.HTTP_200_OK,
             response_model_exclude_none=True)
def label_topics(topics_body: TopicsBody) -> TopicsResponse:
    """
    Suggest a topic for each questionnaire item, from the list at GET /text/topics.

    Each item is compared with reference items that were labelled one by one, so the items of one questionnaire
    can get different topics. Labels marked "auto" are safe to apply; show the suggestions for the rest.
    """

    model_dict = topics_body.parameters.model_dump(mode="json")
    dependencies.check_model_is_available(model_dict)

    vectorisation_function = helpers.get_vectorisation_function_for_model(model=model_dict)
    if not vectorisation_function:
        raise http_exceptions.CouldNotFindResourceHTTPException(
            "Could not find a vectorisation function for model."
        )

    results = topics.label_texts(
        texts=topics_body.texts,
        model=model_dict,
        vectorisation_function=vectorisation_function,
        suggestions=topics_body.suggestions,
        auto_threshold=topics_body.auto_threshold,
        neighbours=topics_body.neighbours,
    )

    names = {t["topic_id"]: t["name"] for t in topics.topic_list()}
    items = []
    for text, result in zip(topics_body.texts, results, strict=True):
        items.append(ItemTopics(
            text=text,
            topic=result["topic"],
            name=names[result["topic"]],
            construct=result["construct"],
            agreement=result["agreement"],
            auto=result["auto"],
            suggestions=[TopicSuggestion(topic=s["topic"], name=names[s["topic"]], share=s["share"])
                         for s in result["suggestions"]],
            neighbours=[TopicNeighbour(**n) for n in result["neighbours"]] if topics_body.neighbours else None,
        ))

    return TopicsResponse(items=items)
