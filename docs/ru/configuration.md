# Конфигурация

TG Clients Parser настраивается через переменные окружения, которые удобнее всего хранить в файле `.env` (он уже добавлен в `.gitignore`, секреты не попадают в репозиторий).

## 1. Переменные окружения

| Переменная | Обязательная | Значение по умолчанию | Описание |
|---|---|---|---|
| `TG_BOT_SECRET_KEY` | да | — | Токен бота от [@BotFather](https://t.me/BotFather), формат `123456789:AA...` |
| `DATABASE_URL` | да | — | Строка подключения к PostgreSQL, например `postgresql://parser:password@localhost:5432/parser` |
| `REPORT_FREQUENCY_HOUR` | нет | `1` | Интервал сканирования и рассылки отчётов в часах (положительное дробное число) |
| `REPORT_FOR` | нет | `[]` | JSON-массив получателей отчётов, например `["@thevudce", "@SavvaTochilin", "@pavel1711"]` |
| `TG_API_ID` | нет\* | — | API ID от [my.telegram.org](https://my.telegram.org) (нужен вместе с `TG_API_HASH`) |
| `TG_API_HASH` | нет\* | — | API Hash от my.telegram.org |
| `TG_SESSION` | нет | `tg_clients_parser` | Путь к сессии Telethon без суффикса `.session` |
| `TG_WEB_PROFILE` | нет | — | Путь к приватному профилю Chromium, авторизованному в Telegram Web K |
| `PLAYWRIGHT_CHROMIUM_EXECUTABLE` | нет | — | Путь к системному Chrome/Chromium, если не используется встроенный Playwright |

\* `TG_API_ID` и `TG_API_HASH` задаются парой: либо оба, либо ни один.

### .env (пример)

```ini
# Обязательные
TG_BOT_SECRET_KEY=123456789:AA...YOUR_BOT_TOKEN
DATABASE_URL=postgresql://parser:password@localhost:5432/parser

# Интервал и получатели
REPORT_FREQUENCY_HOUR=1
REPORT_FOR=["@thevudce", "@SavvaTochilin", "@pavel1711"]


# Сессия Telethon (опционально)
TG_API_ID=
TG_API_HASH=
TG_SESSION=tg_clients_parser

# Веб-фолбэк (опционально)
TG_WEB_PROFILE=
PLAYWRIGHT_CHROMIUM_EXECUTABLE=
```

Каждый получатель должен один раз отправить боту `/start` в личном чате, иначе сервис не сможет доставить ему отчёт. Команда `/start` также принудительно запускает внеочередное сканирование источников и отправку накопленных отчётов, не дожидаясь следующего интервала.

## 2. Локальный запуск

```bash
# Установите зависимости
python -m pip install .
python -m playwright install --with-deps chromium

# Задайте переменные окружения (или через .env)
export TG_BOT_SECRET_KEY='123456789:AA...'
export DATABASE_URL='postgresql://parser:password@localhost:5432/parser'
export REPORT_FOR='["@thevudce", "@SavvaTochilin", "@pavel1711"]'

# Запустите сервис
tg_clients_parser
```

## 3. Запуск через Docker Compose

В репозитории уже есть `Dockerfile` и `docker-compose.yml`. Сборку и запуск можно сделать командами:

```bash
# Собрание и запуск (билд выполняется автоматически)
docker compose up --build

# Только конфигурация (без билда)
docker compose config

# Остановить и удалить контейнеры
docker compose down
```

Особенности compose:
- База данных поднимается в сервисе `db` (`postgres:16-alpine`), приложение соединяется с ней по имени хоста `db`;
- Сервис `app` собирается из текущего каталога, файл `.env` подключается через `env_file`;
- Данные сессии Telethon и профиль Chromium хранятся в именованном томе `appdata`, поэтому сессия не теряется при пересоздании контейнера;
- Увеличен `shm_size` до 1 ГБ, иначе Chromium не запустится.

Если нужна авторизация через Telethon, создайте сессию один раз:

```bash
docker compose run --rm app python -c "
import os
from telethon.sync import TelegramClient
TelegramClient(
    os.environ['TG_SESSION'],
    int(os.environ['TG_API_ID']),
    os.environ['TG_API_HASH'],
).start().disconnect()
"
```

## 4. База данных

Работа с Postgreль вынесена в модуль `src/tg_clients_parser/db/`:

- `db/schema.py` — DDL таблиц (`posts`, `scan_positions`, `report_recipients`, `report_deliveries`) и `initialize(pool)`;
- `db/models.py` — строка доставки `Delivery` (`post` + `next_part`) и `from_row()`;
- `db/repo.py` — репозитории по таблицам (`PostsRepository`, `PositionsRepository`, `RecipientsRepository`, `DeliveriesRepository`) и фасад `Database`;
- `db/__init__.py` — публичный API модуля.

Фасад `Database` сохранил прежний интерфейс (`position`, `advance`, `save`, `register`, `chat_id`, `claim`, `delivered`, `initialize`), поэтому остальная часть сервиса не изменилась.

## 5. Источники отчётов

Готовый [JSON](../../src/tg_clients_parser/discovery.json) входит в пакет и Docker.
Список источников в `.env` больше не используется. Если ранее задавали источники
вручную, перенесите их в поле `sources` собственной копии JSON и укажите путь
к ней в `DISCOVERY_CONFIG`. Не публикуйте приватные приглашения.

Поддерживаемые формы в `sources`:
- `@username` — публичный канал или группа;
- `https://t.me/username` и `https://t.me/s/username/10` — ссылки на канал/пост;
- `https://t.me/+invitehash` — приватный источник по инвайт-ссылке;
- точное название канала или группы (используйте username, если названия повторяются).

## 6. Тесты

```bash
python -m unittest discover -s tests -v
```

Интеграционные проверки PostgreSQL требуют `TEST_DATABASE_URL`, Playwright-проверки требуют `TEST_CHROMIUM_EXECUTABLE`.

## 7. Структура репозитория

```
.
├── Dockerfile
├── docker-compose.yml
├── .env.example          # шаблон переменных окружения
├── .gitignore
├── pyproject.toml
├── README.md
├── docs/
│   └── ru/
│       └── configuration.md   # эта документация
├── src/
│   └── tg_clients_parser/
│       ├── main.py
│       ├── config.py          # чтение настроек из окружения
│       ├── filters.py         # фильтр релевантности постов
│       ├── filters.json       # списки услуг, спроса и стоп-слов
│       ├── db/                # работа с PostgreSQL
│       ├── models/            # Post, Source, SourceUnavailable
│       ├── playwrite/         # браузерный парсер (Playwright)
│       └── tg/                # Telegram-бот и парсер (Telethon)
├── tests/
└── experiments/
```

## Автопоиск и ежедневная сводка

При запуске агент берёт источники и ссылки из сохранённых публикаций и импортирует каталог. Публичные диалоги и поиск
Telegram требуют авторизованной сессии Telethon. Без неё остаются каталог,
страницы сайтов, публичные ссылки из сообщений и браузерные способы чтения.
Агент не вступает в группы по приглашениям из найденных сообщений.

[Исследование](research.md) описывает выборку по Беларуси и России.
В JSON поле `queries` содержит поисковые запросы, `pages` — HTTPS-страницы,
`communities` — каталог с метаданными. В адресах страниц вместо `{query}`
подставляется каждый запрос с URL-кодированием. Страницы должны содержать
текст или ссылки без выполнения JavaScript.

Таблица `communities` хранит источники между запусками. Удаление из настроек
не удаляет запись из БД. Проверки повторяются через `REPORT_FREQUENCY_HOUR`
с учётом длины очереди. Для автоматически найденных источников каждый способ
чтения начинает с 30 последних сообщений, затем читает новые. Каждая релевантная
текстовая публикация попадает в очередь уведомлений. При большом каталоге их
может быть много.

После полуночи по Москве зарегистрированные через `/start` получатели из
`REPORT_FOR` получают список новых каналов и групп за прошедший день, даже если
список пуст. Первый отчёт включает импортированные сообщества. Ссылки и записи
без типа ждут подтверждения. Значение `reader = 'landing'` означает, что группа
видна, но история недоступна. После сбоя рассылка продолжается с неотправленной части.

## 8. Фильтр релевантности

В отчёты попадают только посты, которые одновременно:

- содержат услугу из профиля Ada: лендинг, сайт, корпоративный сайт,
  интернет-магазин, ИИ, автоматизация, бот, интеграция, парсер, редизайн и т.п.;
- содержат признак спроса: «нужен», «ищу», «требуется», «бюджет», «ТЗ»,
  «кто может», «подскажите», «looking for» и т.п.

Посты со стоп-словами отбрасываются: вакансии и резюме, обучающий контент
(«курс по», «туториал»), подборки GitHub/awesome, промо-спам, предложения
конкурентов и другой мусор.

Списки по умолчанию находятся в
[`filters.json`](../../src/tg_clients_parser/filters.json). Чтобы изменить их,
добавьте объект `filters` в JSON, указанный в `DISCOVERY_CONFIG`. Указанные
списки заменяют соответствующий список по умолчанию, пропущенные ключи
берутся из `filters.json`.

```json
{
  "filters": {
    "services": ["сайт", "лендинг", "интернет-магазин", "автоматизация"],
    "intent": ["нужен", "ищу", "требуется", "бюджет"],
    "exclude": ["вакансия", "курс по", "github.com"],
    "providers": ["оказываю услуги"],
    "min_score": 2,
    "require_intent": true
  }
}
```

Фильтр применяется дважды: при сохранении нового поста и при доставке
очереди. Поэтому уже накопленные нерелевантные посты не будут отправлены,
а будут помечены как доставленные.
