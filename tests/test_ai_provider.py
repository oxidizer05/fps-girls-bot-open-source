"""OpenAI contract tests through the real SDK and a local HTTP transport. No network."""
import json
import os
import sys
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import httpx2 as httpx
import openai
import ai_provider as ai
import fps_girls_bot as bot


def response(text="Готовый текст", status="completed", refusal=False):
    content = ([{"type": "refusal", "refusal": "No"}] if refusal else
               [{"type": "output_text", "text": text, "annotations": []}])
    return {"id": "resp_test", "object": "response", "created_at": 1,
            "model": ai.TEXT_MODEL, "status": status,
            "output": [{"id": "msg_test", "type": "message", "role": "assistant",
                        "status": "completed", "content": content}],
            "usage": {"input_tokens": 15, "output_tokens": 6, "total_tokens": 21,
                      "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens_details": {"reasoning_tokens": 0}}}


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.requests = []

    def client(self, payload=None, status=200, stream=False, event="response.completed"):
        def transport(request):
            self.requests.append(json.loads(request.content))
            if stream:
                data = ("event: response.created\ndata: " + json.dumps({"type": "response.created", "sequence_number": 0,
                        "response": {**payload, "status": "in_progress", "output": []}}) + "\n\n" +
                        ("event: " + event + "\ndata: " + json.dumps({"type": event, "sequence_number": 1,
                        "response": payload}) + "\n\n" if event else ""))
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=data)
            return httpx.Response(status, json=payload, headers={"x-request-id": "req_test"})
        return openai.OpenAI(api_key="test-not-a-real-key", max_retries=0,
                             http_client=httpx.Client(transport=httpx.MockTransport(transport)))

    def generate(self, client, **extra):
        return ai.generate(client=client, model=ai.TEXT_MODEL, instructions="Write a post",
                           input="News", max_output_tokens=2000, effort="none", **extra)

    def test_text_request_and_actual_sdk_output(self):
        result = self.generate(self.client(response()))
        self.assertEqual(ai.response_text(result), "Готовый текст")
        body = self.requests[0]
        self.assertEqual(body["reasoning"], {"effort": "none"})
        self.assertEqual(body["max_output_tokens"], 2000)
        self.assertFalse(body["store"])
        self.assertNotIn("tools", body)
        self.assertNotIn("messages", body)

    def test_schema_and_image_reach_sdk_unchanged(self):
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}},
                  "required": ["ok"], "additionalProperties": False}
        image = [{"role": "user", "content": [{"type": "input_image",
                  "image_url": "data:image/jpeg;base64,dGVzdA=="}]}]
        ai.generate(client=self.client(response('{"ok":true}')), model=ai.VISION_MODEL,
                    instructions="Check", input=image, max_output_tokens=4000,
                    effort="low", schema=schema, schema_name="portrait")
        body = self.requests[0]
        self.assertEqual(body["input"], image)
        self.assertEqual(body["text"]["format"], {"name": "portrait", "type": "json_schema",
                                                 "strict": True, "schema": schema})

    def test_search_stream_finishes_via_actual_sdk(self):
        result = self.generate(self.client(response(), stream=True), search_limit=8)
        self.assertEqual(ai.response_text(result), "Готовый текст")
        body = self.requests[0]
        self.assertEqual(body["tools"], [{"type": "web_search"}])
        self.assertEqual(body["tool_choice"], "required")
        self.assertEqual(body["max_tool_calls"], 8)
        self.assertTrue(body["stream"])

    def test_refusal_incomplete_failed_and_empty_never_become_text(self):
        for payload in [response(status="incomplete"), response(status="failed"),
                        response(""), response(" "), response(refusal=True)]:
            with self.subTest(payload=payload["status"]):
                result = self.generate(self.client(payload))
                with self.assertRaises(ai.ModelOutputError):
                    ai.response_text(result)

    def test_stream_incomplete_failed_and_early_eof_are_safe_errors(self):
        for event, status in [("response.incomplete", "incomplete"), ("response.failed", "failed"), (None, "in_progress")]:
            with self.subTest(event=event):
                with self.assertRaises(ai.ModelOutputError):
                    self.generate(self.client(response(status=status), stream=True, event=event), search_limit=8)

    def test_api_errors_hide_provider_body(self):
        for status in [400, 401, 403, 404, 429, 500]:
            with self.subTest(status=status):
                c = self.client({"error": {"message": "PRIVATE_REQUEST_TEXT", "type": "error"}}, status)
                with self.assertRaises(ai.ModelOutputError) as caught:
                    self.generate(c)
                self.assertNotIn("PRIVATE_REQUEST_TEXT", str(caught.exception))
                self.assertIn("OpenAI", str(caught.exception))

    def test_connection_error_has_safe_message(self):
        def transport(request):
            raise httpx.ConnectError("PRIVATE_CONNECTION_INFO", request=request)
        c = openai.OpenAI(api_key="test", max_retries=0,
                         http_client=httpx.Client(transport=httpx.MockTransport(transport)))
        with self.assertRaises(ai.ModelOutputError) as caught:
            self.generate(c)
        self.assertNotIn("PRIVATE_CONNECTION_INFO", str(caught.exception))

    def test_missing_key_is_lazy_and_explicit(self):
        from unittest.mock import patch
        ai.get_client.cache_clear()
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ai.ModelOutputError, "OPENAI_API_KEY"):
                ai.get_client()

    def test_news_and_rewrite_use_new_provider_with_old_parser(self):
        old = bot.client
        try:
            bot.client = self.client(response('```\nПост про CS2\n```'))
            self.assertEqual(bot.ask_claude("Напиши пост", extra_context="Проверенные факты"), "Пост про CS2")
            self.assertIn("Проверенные факты", self.requests[-1]["input"])
            self.assertEqual(bot.SYSTEM_PROMPT.format(today=bot.datetime.now().strftime("%d %B %Y")),
                             self.requests[-1]["instructions"])
            bot.client = self.client(response(status="incomplete"))
            with self.assertRaises(ai.ModelOutputError):
                bot.ask_claude("Перепиши пост")
        finally:
            bot.client = old


if __name__ == "__main__":
    unittest.main()
