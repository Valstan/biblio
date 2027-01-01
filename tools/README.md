# tools/ — десктоп-утилиты

Локальные утилиты для Windows: «скрипт + GUI», ставятся один раз на машину, работают
оффлайн. Переехали сюда из meta-репо `brain_matrica` решением владельца 2026-08-26
(D-048): biblio — дом утилит, brain — управление экосистемой.

| Инструмент | Что делает | Движок |
|---|---|---|
| [audio-to-text](audio-to-text/) | Пакет аудио (ogg/mp3/…) → русский текст с пунктуацией → блоки → буфер/`.txt` | GigaAM v2 + Silero (CPU, локально) |
| [video-downloader](video-downloader/) | Ссылка на страницу сайта → все видео с неё в выбранную папку (GUI + CLI) | yt-dlp + imageio-ffmpeg |
| [ymusic](ymusic/) | Плейлист Яндекс.Музыки → все треки на диск: треклист без входа, скачивание с тегами и обложками (CLI) | API Яндекс.Музыки + OAuth device flow |
| [net-monitor](net-monitor/) | Трей-значок «жив ли интернет» + VPN-статус + «через что идёт сайт» + тест/смена DNS | PowerShell + WinForms, ноль зависимостей |
| [minigen-gui](minigen-gui/) | «МиниГен» одной программой: окно с областями, статистикой, сетью, журналом и чатом с встроенной нейросетью | Electron + React + TypeScript, ядро (сторожа) на Python |
| [minigen-lite](minigen-lite/) | «МиниГен» лайт: одна функция — бесшовно переавторизовывать профиль десктопа по умолчанию свежими аккаунтами из кармана | Python + tkinter, ядро переиспользует `minimax-switch.py` |
| [zerno-mozg](zerno-mozg/) | Read-only поиск по памяти Мозга и git-корпусу: SQLite FTS5, MCP-инструмент `zerno_search` с цитатами `path:line` | Python + SQLite FTS5 |
| [minigen-tokenharbor-watch](minigen-tokenharbor-watch/) | Сторож TokenHarbor для DeepSeek Harness: ловит ошибки лимита, меняет ключ в упавшем провайдере из пула КАРМАНа, продолжает сессии | DSH Host-плагин (Node.js) |

Тяжёлое (venv, модели) в git не кладётся — см. `.gitignore` внутри каждого инструмента;
установка — `install.ps1` там же (где он есть). Запуск — `Запустить.cmd` в папке инструмента.
