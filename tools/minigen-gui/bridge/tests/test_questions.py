"""Тесты вкладки «Вопросы»: список вопросов и ответ кнопкой (мост → окно).

Запуск:  python -m pytest bridge/tests/test_questions.py -q

Проверяем то, что владелец увидит во вкладке «Вопросы»:

- **нет файла или он битый** — честный пустой список и причина в `note`
  (не исключение и не выдуманные вопросы);
- **ответ не из вариантов** — отказ с понятной причиной, файл не тронут;
- **успешный ответ** — `state` → `answered`, `answer` → выбранный текст,
  `answered_at` → московское время ISO, файл перезаписан **атомарно**
  (никаких `.tmp` не остаётся);
- **повторный ответ перезаписывает** прежний, а не плодит дубли.

⚠️ Тест **не трогает боевой файл**: путь подменяется через
`OWNER_QUESTIONS_FILE`, поэтому настоящий
`C:\\Users\\valstan\\bin\\owner-questions.json` тест не видит.

⚠️ Временный каталог — через `tempfile`, а не через фикстуру `tmp_path`:
на этой машине pytest не убирает свой временный каталог (доступ к
`pytest-current` запрещён), и прогон падал бы на уборке, а не по существу.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_questions as questions  # noqa: E402


def _question(qid="sarafan-login", title="Область Сарафана в пуле",
              options=("Да, включить в пул", "Нет, не трогать"), state="open",
              answer="", answered_at=""):
    """Вопрос в том виде, как он лежит в файле."""
    return {
        "id": qid,
        "title": title,
        "text": "Пул пуст: ни одного входа в MiniMax.",
        "options": list(options),
        "state": state,
        "answer": answer,
        "answered_at": answered_at,
    }


def _write(path: Path, data) -> None:
    """Записать JSON в файл (тест готовит состояние машины)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8")


@contextmanager
def _questions_file(path: Path):
    """Подменить файл вопросов на время теста."""
    with patch.dict(os.environ, {questions.ENV_QUESTIONS_FILE: str(path)}):
        yield


def test_missing_file_gives_empty_list():
    """Файла вопросов нет — пустой список и причина, а не исключение."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        with _questions_file(path):
            out = questions.questions_list()

    assert out["questions"] == [], "выдуманных вопросов не бывает"
    assert out.get("note"), "о причине сказано словами"
    assert "нет" in out["note"]


def test_broken_file_gives_empty_list():
    """Битый JSON — пустой список и причина, а не падение."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        path.write_text("{не json", encoding="utf-8")
        with _questions_file(path):
            out = questions.questions_list()

    assert out["questions"] == []
    assert out.get("note")
    assert "битый" in out["note"]


def test_list_reads_questions():
    """Список отдаёт вопросы как есть (пустые поля — тоже поля)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        _write(path, {"version": 1, "questions": [
            _question(), _question(qid="second", title="Второй вопрос")]})
        with _questions_file(path):
            out = questions.questions_list()

    assert len(out["questions"]) == 2
    first = out["questions"][0]
    assert first["id"] == "sarafan-login"
    assert first["title"] == "Область Сарафана в пуле"
    assert first["options"] == ["Да, включить в пул", "Нет, не трогать"]
    assert first["state"] == "open"


def test_answer_not_in_options_is_refused():
    """Ответ не из вариантов — отказ с причиной, файл не тронут."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        _write(path, {"version": 1, "questions": [_question()]})
        with _questions_file(path):
            out = questions.questions_answer("sarafan-login", "а может и да")

        saved = json.loads(path.read_text(encoding="utf-8"))

    assert out["ok"] is False
    assert "не один из вариантов" in out["error"]
    assert out["question"]["state"] == "open", "вопрос не должен закрыться"
    assert saved["questions"][0]["state"] == "open"
    assert saved["questions"][0]["answer"] == ""


def test_answer_without_choice_is_refused():
    """Пустой ответ — отказ: выбирать нечего."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        _write(path, {"version": 1, "questions": [_question()]})
        with _questions_file(path):
            out = questions.questions_answer("sarafan-login", "   ")

    assert out["ok"] is False
    assert out["error"]


def test_successful_answer_is_written_atomically():
    """Успешный ответ: `answered` + московское время, файл перезаписан."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        _write(path, {"version": 1, "questions": [_question()]})
        with _questions_file(path):
            out = questions.questions_answer("sarafan-login", "Да, включить в пул")
            saved = json.loads(path.read_text(encoding="utf-8"))
            leftovers = sorted(p.name for p in path.parent.glob("*.tmp"))

    assert out["ok"] is True
    assert out["error"] == ""
    assert out["question"]["state"] == "answered"
    assert out["question"]["answer"] == "Да, включить в пул"
    assert out["question"]["answered_at"], "время ответа записано"
    assert out["question"]["answered_at"].endswith("+03:00"), "время московское"
    assert saved["questions"][0]["state"] == "answered"
    assert saved["questions"][0]["answer"] == "Да, включить в пул"
    assert saved["questions"][0]["answered_at"] == out["question"]["answered_at"]
    assert leftovers == [], "атомарная запись не оставляет мусора"


def test_repeated_answer_overwrites():
    """Повторный ответ перезаписывает прежний, а не плодит дубли."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        _write(path, {"version": 1, "questions": [_question()]})
        with _questions_file(path):
            first = questions.questions_answer("sarafan-login", "Да, включить в пул")
            second = questions.questions_answer("sarafan-login", "Нет, не трогать")
            saved = json.loads(path.read_text(encoding="utf-8"))

    assert first["ok"] is True
    assert second["ok"] is True
    assert second["question"]["answer"] == "Нет, не трогать"
    assert len(saved["questions"]) == 1, "вопрос один — ответ один"
    assert saved["questions"][0]["answer"] == "Нет, не трогать"


def test_unknown_question_is_refused():
    """Вопроса нет — отказ с причиной, а не «записали куда-то»."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        _write(path, {"version": 1, "questions": [_question()]})
        with _questions_file(path):
            out = questions.questions_answer("нет-такого", "Да, включить в пул")

    assert out["ok"] is False
    assert "не найден" in out["error"]


def test_answer_without_file_is_refused():
    """Файла вопросов нет — отказ с причиной, а не запись «куда-то»."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner-questions.json"
        with _questions_file(path):
            out = questions.questions_answer("sarafan-login", "Да, включить в пул")

    assert out["ok"] is False
    assert out["error"]
    assert not path.exists(), "файл без вопросов не создаём"
