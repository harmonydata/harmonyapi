'''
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

'''

import unittest

import requests

headers = {
    'accept': 'application/json',
    'Content-Type': 'application/json',
}

endpoint = 'http://localhost:8000/text/topics'

# Items from two questionnaires with several subscales each: the SDQ and the PHQ-9.
items = [
    "Often fights with other children or bullies them",
    "Restless, overactive, cannot stay still for long",
    "Many worries, often seems worried",
    "Rather solitary, tends to play alone",
    "Over the last 2 weeks, how often have you been bothered by trouble falling or staying asleep, "
    "or sleeping too much?",
    "Over the last 2 weeks, how often have you been bothered by feeling down, depressed, or hopeless?",
]

list_response = requests.get(endpoint, headers=headers)
response = requests.post(endpoint, headers=headers, json={"texts": items, "neighbours": 3})


class TestTopics(unittest.TestCase):

    def test_topic_list(self):
        self.assertEqual(200, list_response.status_code)
        body = list_response.json()
        self.assertGreaterEqual(len(body["topics"]), 10)
        self.assertGreater(body["reference_items"], 1000)

    def test_one_label_per_item_in_order(self):
        self.assertEqual(200, response.status_code)
        labelled = response.json()["items"]
        self.assertEqual(items, [item["text"] for item in labelled])

    def test_items_of_one_questionnaire_get_different_topics(self):
        topics = [item["topic"] for item in response.json()["items"]]
        self.assertEqual(["conduct", "adhd", "anxiety", "relationships", "sleep", "depression"], topics)

    def test_suggestions_start_with_the_label_and_are_distinct(self):
        for item in response.json()["items"]:
            names = [s["topic"] for s in item["suggestions"]]
            self.assertEqual(item["topic"], names[0])
            self.assertEqual(len(names), len(set(names)))

    def test_neighbours_when_asked(self):
        for item in response.json()["items"]:
            self.assertEqual(3, len(item["neighbours"]))

    def test_unknown_model_is_refused(self):
        bad = requests.post(endpoint, headers=headers,
                            json={"texts": ["I worry"], "parameters": {"framework": "x", "model": "y"}})
        self.assertNotEqual(200, bad.status_code)


if __name__ == '__main__':
    unittest.main()
