# Telegram-бот «Подлодки»

[@podlodka_ai_bot](https://t.me/podlodka_ai_bot) отвечает на вопросы о подкасте, помогает найти подходящий выпуск и добавляет ссылки прямо в ответ. В разрешённой группе можно отметить бота обычным тегом `@podlodka_ai_bot`, использовать команду `/podlodka` или ответить на сообщение бота.

GPT-6 Luna отвечает на простые вопросы и решает, когда нужен поиск по архиву. В таком случае бот передаёт в NotebookLM исходный вопрос и тип диалога: публичный чат, чат команды или личка владельца. Бот случайно выбирает одну из 20 отбивок и заменяет её ответом. Часть фраз подставляет число выпусков, длительность записей или первый год из каталога. При исчерпании лимита бот предлагает открыть публичный ноутбук. В личке обычным пользователям доступна ссылка на архив, владельцы могут задавать вопросы.

## Архив и каталог

[PodlodkaCrew/transcripts](https://github.com/PodlodkaCrew/transcripts) хранит по одному TXT на выпуск. NotebookLM индексирует эти тексты. В каталоге бота есть номера выпусков, официальные ссылки и ID источников NotebookLM. Экспорт также добавляет длительность и год выпуска для отбивок.

Установи каталог по пути `bot/data/catalog.json`. Из манифеста проиндексированного архива его можно собрать командой:

```sh
python3 -m bot.export_catalog /path/to/archive/catalog.json bot/data/catalog.json
```

Для собственного ноутбука каталог выглядит так. Подставь URL ноутбука, свои выпуски и их ID источников.

```json
{
  "notebook": {"url": "https://notebook.google.com/notebook/00000000-0000-4000-8000-000000000001"},
  "episodes": {
    "1": {
      "number": 1,
      "title": "VIPER и React Native",
      "url": "https://podlodka.io/1",
      "notebook_sources": [{"id": "00000000-0000-4000-8000-000000000002"}]
    }
  }
}
```

## Запуск через Docker Compose

1. Создай `bot/data/bot.env` по [образцу](bot/.env.example) и дай файлу права `600`. Укажи Telegram-токен, ID разрешённых групп и владельцев. Ключ OpenAI включает маршрутизацию через Luna.
2. Если бот работает на сервере, открой SSH-туннель командой `ssh -N -L 6080:127.0.0.1:6080 user@server`.
3. Запусти окно входа в Google, открой [страницу входа](http://127.0.0.1:6080/vnc.html?autoconnect=1) и войди под аккаунтом с доступом к ноутбуку. Контейнер входа завершится после сохранения сессии.

```sh
docker compose -f bot/compose.yaml build login
docker compose -f bot/compose.yaml run --rm --service-ports login
docker compose -f bot/compose.yaml up -d --build bot
docker compose -f bot/compose.yaml logs -f bot
```

Для одного Telegram-токена запускай один процесс polling. SQLite хранит идентификаторы участников и счётчики запросов. Лимиты настраиваются в `bot.env` и сбрасываются в полночь по Кипру. При истечении Google-сессии бот уведомляет владельца в личке. Для восстановления повтори запуск контейнера входа.

Чтобы подключить отдельный чат команды, добавь туда бота и укажи ID в `PODLODKA_TEAM_CHAT_ID`. У команды свой бюджет архива по умолчанию: 40 запросов на участника и 200 на весь чат в сутки. Настройки `PODLODKA_TEAM_DAILY_PER_USER` и `PODLODKA_TEAM_DAILY_SHARED` задают эти значения. Пауза между вопросами одного человека составляет 10 секунд в чате команды и 30 секунд в обычной группе. Оба чата используют общий архив NotebookLM и одну очередь из двух мест для ожидающих, пока бот обрабатывает один вопрос.

## Podman и systemd

[Сервис systemd](deploy/podlodka-notebook-bot.service) запускает образ `localhost/podlodka-notebook-bot:github`. В `/opt/podlodka-notebook-bot/` хранятся рабочий каталог в `data/`, закрытый `config/bot.env` и постоянное состояние в `state/`. Каталоги `state/notebooklm` и `state/usage` должны быть доступны UID 10001, под которым работает контейнер.

На сервере клонируй репозиторий и выбери проверенный коммит. Из корня репозитория обнови образ и перезапусти сервис.

```sh
git fetch origin main
git switch --detach <commit>
sudo podman build --target runtime -t localhost/podlodka-notebook-bot:github bot
sudo install -m 0644 deploy/podlodka-notebook-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now podlodka-notebook-bot.service
sudo systemctl restart podlodka-notebook-bot.service
sudo journalctl -u podlodka-notebook-bot.service -n 25 --no-pager
```

## Тесты

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r bot/requirements.txt
python -m unittest bot.test_bot
```
