import json
import os
import re
import sys
import time
from getpass import getpass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


CATALOG_PATH = Path(__file__).with_name("catalog.json")


class TelegramError(Exception):
    def __init__(self, status, retry_after=0):
        self.status = status
        self.retry_after = retry_after


def load_catalog():
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", catalog["contact"]):
        raise ValueError("Проверьте имя пользователя в каталоге.")
    ids = set()
    for service in catalog["services"]:
        service_id = service["id"]
        if not re.fullmatch(r"[a-z0-9_]{1,50}", service_id) or service_id in ids:
            raise ValueError("У каждой услуги должен быть уникальный id.")
        ids.add(service_id)
        for field in ("title", "description", "price"):
            if not service[field].strip():
                raise ValueError(f"Заполните поле {field} в карточке услуги.")
        if len(card_text(service)) > 2000:
            raise ValueError("Сократите текст карточки услуги.")
    return catalog


def card_text(service):
    return f"{service['title']}\n\n{service['description']}\n\nСтоимость: {service['price']}"


def contact_button(catalog, draft):
    return {
        "text": "Написать Александру",
        "url": f"https://t.me/{catalog['contact']}?{urlencode({'text': draft})}",
    }


def screen(catalog, action):
    services = catalog["services"]
    if action in ("consulting", "service:consulting") and any(
        item.get("section") == "consulting" for item in services
    ):
        buttons = [
            [service_button(item)] for item in services if item.get("section") == "consulting"
        ]
        buttons.append([{"text": "На главный экран", "callback_data": "home"}])
        return "Консалтинг\n\nВыберите услугу.", {"inline_keyboard": buttons}

    service = next(
        (item for item in services if action == "service:" + item["id"]),
        None,
    )
    if service:
        draft = f"Александр, добрый день! Интересует услуга «{service['title']}»."
        consulting = service.get("section") == "consulting"
        back = (
            {"text": "Назад в консалтинг", "callback_data": "consulting"}
            if consulting
            else {"text": "На главный экран", "callback_data": "home"}
        )
        buttons = [[contact_button(catalog, draft)], [back]]
        return card_text(service), {"inline_keyboard": buttons}

    buttons = [[service_button(item)] for item in services if item.get("section") != "consulting"]
    if any(item.get("section") == "consulting" for item in services):
        buttons.append([{"text": "Консалтинг", "callback_data": "consulting"}])
    buttons.append([contact_button(catalog, "Александр, добрый день! Хочу обсудить услугу.")])
    return "КАДАЧ | Услуги шеф-повара\n\nВыберите услугу или напишите Александру.", {"inline_keyboard": buttons}


def service_button(service):
    return {
        "text": f"{service['title']} · {service['price']}",
        "callback_data": "service:" + service["id"],
    }


def telegram_call(token, method, **params):
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(params).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=40) as response:
            result = json.load(response)
    except HTTPError as error:
        try:
            result = json.load(error)
        except (ValueError, OSError):
            raise TelegramError(error.code) from None
        finally:
            error.close()
    except (OSError, ValueError):
        raise TelegramError(503) from None
    if not result["ok"]:
        raise TelegramError(result["error_code"], result.get("parameters", {}).get("retry_after", 0))
    return result["result"]


def handle_update(api, catalog, update):
    callback = update.get("callback_query")
    message = callback.get("message") if callback else update.get("message")
    if not message or message["chat"]["type"] != "private":
        return

    if callback:
        try:
            api("answerCallbackQuery", callback_query_id=callback["id"])
        except TelegramError as error:
            if error.status != 400:
                raise

    text, keyboard = screen(catalog, callback.get("data") if callback else "home")
    params = {"chat_id": message["chat"]["id"], "text": text, "reply_markup": keyboard}
    if callback:
        if text == message.get("text") and keyboard == message.get("reply_markup"):
            return
        try:
            api("editMessageText", message_id=message["message_id"], **params)
        except TelegramError as error:
            if error.status != 400:
                raise
            api("sendMessage", **params)
    else:
        api("sendMessage", **params)


def run(api, catalog):
    offset = 0
    identity = api("getMe")
    webhook = api("getWebhookInfo")
    if webhook["url"]:
        raise SystemExit("Бот уже подключён к другому сервису. Для пробы используйте отдельного бота.")
    print(f"Бот запущен: https://t.me/{identity['username']}", flush=True)
    while True:
        try:
            for update in api("getUpdates", offset=offset, timeout=25, allowed_updates=["message", "callback_query"]):
                try:
                    handle_update(api, catalog, update)
                except TelegramError as error:
                    if error.status not in (400, 403):
                        raise
                    print(f"Telegram не принял ответ ({error.status}).", file=sys.stderr, flush=True)
                offset = update["update_id"] + 1
        except TelegramError as error:
            if error.status in (401, 404, 409):
                raise
            print(f"Повтор подключения к Telegram ({error.status}).", file=sys.stderr, flush=True)
            time.sleep(max(error.retry_after, 3))


def main():
    try:
        catalog = load_catalog()
    except (ValueError, OSError, KeyError, TypeError) as error:
        raise SystemExit(f"Ошибка в catalog.json: {error}") from None

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token and sys.stdin.isatty():
        token = getpass("Токен нового бота из BotFather: ").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise SystemExit("Укажите токен бота через TELEGRAM_BOT_TOKEN или при запуске в терминале.")

    try:
        run(lambda method, **params: telegram_call(token, method, **params), catalog)
    except TelegramError as error:
        raise SystemExit(f"Telegram вернул ошибку {error.status}. Проверьте токен и подключение бота.") from None
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
