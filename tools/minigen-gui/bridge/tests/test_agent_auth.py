"""Мост не ходит к вендору с **заглушкой** (живой случай 29.11).

Владелец спросил «Управляющего» — и получил «вендор ответил 401: auth failed».
На самом деле вендор был жив: у области «МиниГен» **не было входа** (стор
авторизации пуст), а мост в этот момент слал вендору то, что лежит в
`config.yaml`, — заглушку `apiKey: sk-xxx`. Заглушка отличается от настоящего
токена ровно тем, что вендор её честно отвергает, а владелец получает ошибку,
похожую на «сломался вендор».

Проверяем:

- без входа области и с заглушкой в конфиге ⇒ **запрос к вендору не уходит
  вовсе**, а чат получает честное «у области нет входа»;
- с настоящим токеном области ⇒ в заголовке он;
- со своим ключом провайдера (BYOK, не заглушка) ⇒ в заголовке он.

Запуск: python -m unittest discover -s tools/minigen-gui/bridge/tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_agent as agent  # noqa: E402


class NoStubToVendorTest(unittest.TestCase):
    """Заглушку вендору не шлём — говорим, что входа нет."""

    def setUp(self) -> None:
        self.seen: list[dict] = []
        self._orig_post = agent._post_json

        def fake_post(url, headers, body, timeout=120):
            self.seen.append(dict(headers))
            return {"content": [{"type": "text", "text": "ok"}]}

        agent._post_json = fake_post

    def tearDown(self) -> None:
        agent._post_json = self._orig_post

    def _cfg(self, **kwargs) -> dict:
        cfg = {
            "area": "minigen",
            "base_url": "https://example.invalid/v1",
            "model": "MiniMax-M3.1-Flash",
            "api_key": "",
            "token": "",
            "headers": {},
            "max_output": 64,
        }
        cfg.update(kwargs)
        return cfg

    def _ask(self, cfg: dict) -> dict:
        return agent.chat_completion(
            [{"role": "user", "content": "пинг"}], "", [], cfg)

    def test_stub_never_reaches_the_vendor(self) -> None:
        """Заглушка в конфиге ⇒ вендора не зовём, а честно говорим про вход."""
        with self.assertRaises(agent.ModelUnavailable) as ctx:
            self._ask(self._cfg(api_key="sk-xxx"))
        self.assertIn("нет входа", str(ctx.exception))
        self.assertEqual(self.seen, [], "запрос к вендору всё-таки ушёл")

    def test_area_token_is_used(self) -> None:
        self._ask(self._cfg(token="настоящий-токен-области"))
        self.assertEqual(self.seen[0].get("Authorization"),
                         "Bearer настоящий-токен-области")

    def test_own_provider_key_is_used(self) -> None:
        """Свой ключ провайдера (BYOK) — не заглушка ⇒ берём его."""
        self._ask(self._cfg(api_key="sk-" + "x" * 40))
        self.assertEqual(self.seen[0].get("Authorization"), "Bearer sk-" + "x" * 40)

    def test_stub_detection(self) -> None:
        self.assertTrue(agent._looks_like_stub("sk-xxx"))
        self.assertTrue(agent._looks_like_stub(""))
        self.assertFalse(agent._looks_like_stub("sk-" + "y" * 40))


if __name__ == "__main__":
    unittest.main()
