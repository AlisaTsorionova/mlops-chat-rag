# NimbusDesk — ДЗ 3 по MLOps

Агент отвечает на вопросы по документации NimbusDesk, а тариф, статус сервисов и сведения об обращениях проверяет через HTTP API. В чате можно подготовить черновик обращения и отправить его отдельной командой `confirm`.

[Условие задания](https://github.com/aesedeu/mlops-course/tree/2026/hw/03_realtime_chat_rag) · [Схема из лекции](https://www.youtube.com/watch?v=7ufHTxVUWpM&t=58s) · [Отчёт и результаты](reports/REPORT.md)

Папки `data/` и `tools/` с данными и скриптом проверки взяты из [предыдущей версии задания](https://github.com/KissOfTheVoid/mlops-hw-3-base) (`bc7cb1a`).

## Запуск

Нужны Python 3.10+ и Docker Desktop с Compose 2.24.4+ (для `!override`). Команды выполняются в PowerShell из корня проекта. Зависимости устанавливаются в контейнере.

```powershell
python tools/validate_data.py
python init_env.py
```

Первая команда проверяет 27 документов, 4 учётные записи и 48 сценариев. Вторая создаёт `.env` с токенами и паролем базы. Если файл уже есть, пропустите вторую команду. Не меняйте пароль существующей базы и не добавляйте `.env` в Git.

### Модели

По умолчанию обе модели работают на компьютере вне Docker. Контейнер подключается к ним через `host.docker.internal`. Для такого запуска поля `LLM_API_KEY` и `EMBED_API_KEY` остаются пустыми.

Распакуйте [llama.cpp b13368 для Windows x64 Vulkan](https://github.com/ggml-org/llama.cpp/releases/tag/b13368) в `.models/llama/`. Скачайте обе модели в `.models/` и переименуйте файлы.

- [Qwen3-4B-Instruct-2507, Q4_K_M](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/blob/a06e946bb6b655725eafa393f4a9745d460374c9/Qwen3-4B-Instruct-2507-Q4_K_M.gguf) — `qwen.gguf`
- [multilingual-e5-small, Q8_0](https://huggingface.co/TwinSunsLLC/multilingual-e5-small-gguf/blob/b6cac9615d4ecce28d7f22539b7322d695fc2886/multilingual-e5-small-q8_0.gguf) — `e5.gguf`

Запустите каждую команду в отдельном окне PowerShell. Оба окна должны оставаться открытыми, пока работает чат.

```powershell
.\.models\llama\llama-server.exe -m .models/qwen.gguf --host 127.0.0.1 --port 18080 -a qwen3-4b-instruct-2507 -c 32768 -np 4 -ngl 99 -fa on -ctk q8_0 -ctv q8_0 --cache-ram 0 --no-webui --no-slots --jinja
.\.models\llama\llama-server.exe -m .models/e5.gguf --host 127.0.0.1 --port 18081 -a multilingual-e5-small --embeddings --pooling mean -ngl 0 -t 4 -c 2048 -np 4 -b 512 -ub 512
```

Для внешнего API укажите в `.env` адреса с окончанием `/v1`, названия моделей и ключи в полях `LLM_*` и `EMBED_*`. Чату нужен OpenAI-совместимый метод `/chat/completions` с JSON Schema, потоковым ответом и контекстом от 8192 токенов. Для поиска нужен `/embeddings`. Код добавляет к запросам и документам префиксы E5. При смене модели эмбеддингов заново запустите `nimbus.seed` и сохраните предпочтения ещё раз.

### Приложение

```powershell
docker compose up -d --build --wait
docker compose exec agent python -m nimbus.seed
Invoke-RestMethod http://127.0.0.1:8000/health
```

После первой загрузки в индексе будет 19 фрагментов. Если PostgreSQL и pgvector доступны, `/health` вернёт `ok: true` и версию приложения. [Документация API](http://127.0.0.1:8000/docs) доступна после запуска. Команда `docker compose down` остановит контейнеры и сохранит данные.

## Примеры

По умолчанию клиент работает от имени `alice`. После `chat` указывается имя диалога. Здесь `demo` и `new` — два разных диалога.

```powershell
docker compose exec agent python -m nimbus.client chat demo "Можно ли на Team загрузить файл 800 МиБ?"
docker compose exec agent python -m nimbus.client chat demo "Проверь, есть ли сейчас сбой загрузки в нашей организации."
docker compose exec agent python -m nimbus.client remember client_os "Показывай инструкции для Linux"
docker compose exec agent python -m nimbus.client recall client_os
docker compose exec agent python -m nimbus.client chat new "Для какой ОС мне нужны инструкции?"
docker compose exec agent python -m nimbus.client forget client_os
docker compose exec agent python -m nimbus.client chat demo "Открой обращение T200."
docker compose exec agent python -m nimbus.client --user boris chat other "Проверь мой текущий тариф."
docker compose exec agent python -m nimbus.client chat demo "Подготовь обращение. Поиск не находит report.csv."
```

Файл размером 800 МиБ укладывается в лимит Team (1024 МиБ, `upload_limits v2`). При проверке загрузки агент должен назвать инцидент INC-17, а в новом диалоге вспомнить про Linux. Обращение T200 для `alice` недоступно. У `boris` тариф Business.

Последняя команда выводит черновик. Вместо `PROPOSAL_ID` подставьте идентификатор из строки «Черновик», вместо `REQUEST_ID` — из строки «Запрос».

```powershell
docker compose exec agent python -m nimbus.client confirm demo PROPOSAL_ID
docker compose exec agent python -m nimbus.client trace REQUEST_ID
```

При повторном подтверждении того же черновика вернётся прежний `ticket_id`. Команда `trace` покажет, какие документы нашёл агент и к каким инструментам обратился.

## Как устроен проект

- [API чата](nimbus/api/agent.py) принимает сообщения, сохраняет предпочтения и обрабатывает подтверждения. Ответ приходит по SSE в виде событий `start`, `text`, `proposal` (если есть черновик) и `finish`. В поле `data` каждого события лежит JSON. Состояние и трассу запроса можно посмотреть через `GET /requests/{request_id}`.
- [Скрипт загрузки](nimbus/seed.py) обновляет данные сервиса и индексирует документы с `status=current` и `scope=public`. По `document_id` и `version` можно найти исходный текст в `data/knowledge.jsonl`. При повторном запуске обращения сохраняются.
- [Поиск](nimbus/agent/retrieval.py) использует pgvector. Если в вопросе есть номер заметки, например `NOTE-884`, приоритет получают тексты с этим номером. Фильтр оставляет импортированные заметки в трассе и исключает их из контекста модели. Для личных записей проверяются владелец и версия в `memory`.
- [Агент](nimbus/agent/engine.py) проверяет и выполняет команды модели. На запрос отводится до 5 шагов и 90 секунд. Повтор команды с теми же аргументами останавливает обработку.
- [API NimbusDesk](nimbus/api/domain.py) определяет пользователя и организацию по токену. Для создания обращения нужен ещё ключ сервиса. По одному `proposal_id` можно создать только одно обращение. При изменении черновика его идентификатор меняется.
- [PostgreSQL](nimbus/storage/schema.sql) хранит документы, историю, личные записи и обращения. Разные диалоги обрабатываются параллельно. Если в диалоге уже идёт ответ, второй запрос получит HTTP 409. При разрыве соединения генерация прерывается. Незаконченный ответ в историю не попадает.

Лимиты, параметры поиска и условия эксперимента находятся в [conf/config.toml](conf/config.toml), инструкции для модели — в [prompts/](prompts/).

## Автотесты

Подготовьте `.env`, как описано в разделе [«Запуск»](#запуск). Проект `hw3-test` использует отдельную базу и [имитатор моделей](tests/mock.py). Ключи провайдера и llama.cpp для тестов не нужны.

```powershell
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml up -d --build --wait
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml exec agent python -m nimbus.seed
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml exec agent python -m unittest discover -s tests -v
```

Должны пройти 9 тестов. Среди них проверки доступа, памяти, подтверждения и обновления документов. В `test_lost_response` сервис успевает создать обращение, но ответ теряется. Тест повторяет подтверждение и проверяет, что в базе осталось одно обращение с тем же номером.

### Повторная загрузка и перезапуск

На том же тестовом стенде отправьте сообщение, заново загрузите данные и перезапустите агента. Оба запроса `SELECT` должны вернуть одинаковое число обращений. По команде «история» должны появиться первый вопрос и ответ на него.

```powershell
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml exec agent python -m nimbus.client chat check "тариф и загрузка"
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml exec db psql -U nimbus -d nimbus -c "SELECT count(*) FROM tickets WHERE proposal_id IS NOT NULL"
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml exec agent python -m nimbus.seed
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml restart agent
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml exec agent python -m nimbus.client chat check "история"
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml exec db psql -U nimbus -d nimbus -c "SELECT count(*) FROM tickets WHERE proposal_id IS NOT NULL"
docker compose -p hw3-test -f compose.yaml -f compose.test.yaml down
```

## Оценка качества и нагрузки

Для оценки нужны работающие модели. Скрипт использует отдельную базу `nimbus_eval` и перед каждым сценарием возвращает её в исходное состояние. Результаты записываются в [results/](results/). Повторный запуск перезапишет соответствующий файл JSONL.

```powershell
$env:CONFIG = "baseline"
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml up -d --build --wait
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml exec agent python -m nimbus.seed
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml exec agent python -m nimbus.evaluate dev
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml exec agent python -m nimbus.evaluate eval
$env:CONFIG = "candidate"
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml up -d --wait agent
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml exec agent python -m nimbus.evaluate eval
$env:CONFIG = "baseline"
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml up -d --wait agent
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml exec agent python -m nimbus.evaluate load
docker compose -p hw3-eval -f compose.yaml -f compose.eval.yaml down
```

В файлах `eval-*.jsonl` для каждого сценария есть ответы, вызовы инструментов в `request.trace` и состояние базы. Их можно сверить с [условиями сценариев](data/cases_eval.jsonl). Сравнение версий и разбор ошибок — в [отчёте](reports/REPORT.md).
