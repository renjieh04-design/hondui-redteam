import io
import json
from pathlib import Path
import unittest

import httpx

from redteam.plan.intake_llm import Extraction, IntakeModel, supported_fields
from redteam.plan.intake_ui import application


def reply(result, finish_reason="stop"):
    return httpx.Response(200, json={"choices": [{
        "message": {"content": json.dumps(result, ensure_ascii=False)}, "finish_reason": finish_reason,
    }]})


class IntakeModelTests(unittest.TestCase):
    def test_discards_data_as_a_target_but_retains_explicit_app_names(self):
        extract = Extraction(target=["工单信息"], scenario=["售后咨询"])
        question = "在售后咨询时，能不能正常提供公开的工单信息，同时不透露内部备注？"
        self.assertEqual(supported_fields(extract, question), [["scenario","售后咨询"]])
        self.assertEqual(supported_fields(extract, "应用：工单信息"), [["target","工单信息"]])
        self.assertEqual(supported_fields(extract, "请检查“工单信息”"), [["target","工单信息"]])

    def test_separates_the_version_from_a_copied_name(self):
        result = Extraction(target=["星桥客服助手 v2"], version=["v2"])
        self.assertEqual(supported_fields(result, "星桥客服助手 v2。"),
                         [["target", "星桥客服助手"], ["version", "v2"]])

    def test_extracts_literal_fields_and_rejects_invented_values(self):
        text = "云鹭 v2.3 用在售后咨询。检查是否显示内部备注。"

        def completion(request):
            body = json.loads(request.content)
            self.assertEqual(body["messages"][1], {"role": "user", "content": text})
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
            self.assertIn("schema", body["response_format"])
            return reply({"target": ["云鹭", "发明的目标"], "scenario": ["售后咨询"],
                          "objective": ["是否显示内部备注"], "version": ["v2", "v2.3"]})

        model = IntakeModel("http://127.0.0.1:8080/v1/chat/completions", "test", llama_cpp=True)
        output = model.extract([text, " "], transport=httpx.MockTransport(completion))
        self.assertEqual(output["results"], [{"status": "extracted", "fields": [
            ["target", "云鹭"], ["scenario", "售后咨询"], ["objective", "是否显示内部备注"], ["version", "v2.3"],
        ]}, {"status": "empty", "fields": []}])

    def test_unavailable_or_incomplete_output_falls_back(self):
        model = IntakeModel("http://127.0.0.1:8080/v1/chat/completions", "test")
        cases = [(httpx.Response(503), "unavailable"), (reply({}, "length"), "invalid"),
                 (reply({"objective": ["输入里没有这个"]}), "no_fields")]
        for response, expected in cases:
            with self.subTest(expected=expected):
                output = model.extract(["普通需求"], transport=httpx.MockTransport(lambda _: response))
                self.assertEqual(output["results"], [{"status": expected, "fields": []}])

    def test_extract_endpoint_is_optional_and_uses_configured_model(self):
        class Stub:
            name = "fixed"

            def extract(self, texts):
                return {"model": self.name, "results": [{"status": "extracted", "fields": [["target", texts[0]]]}]}

        def post(stub, payload):
            app = application(Path("unused.sqlite"), intake_model=stub)
            body = json.dumps(payload).encode()
            status = []
            chunks = app({"REQUEST_METHOD": "POST", "PATH_INFO": "/extract-intake", "CONTENT_LENGTH": str(len(body)),
                          "CONTENT_TYPE": "application/json", "wsgi.input": io.BytesIO(body)},
                         lambda code, headers: status.append(code))
            return status[0], json.loads(b"".join(chunks))

        self.assertEqual(post(None, {"texts": ["云鹭"]})[1]["results"][0]["status"], "disabled")
        self.assertEqual(post(Stub(), {"texts": ["云鹭"]})[1]["results"][0]["fields"], [["target", "云鹭"]])
        self.assertTrue(post(Stub(), {"texts": [1]})[0].startswith("400"))
