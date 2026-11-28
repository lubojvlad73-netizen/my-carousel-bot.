import os, time, json, logging, html
import requests

TOKEN = os.environ["BOT_TOKEN"].strip()
API = f"https://api.telegram.org/bot{TOKEN}"
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
FRIEND_IDS = {int(x) for x in os.getenv("FRIEND_IDS", "").replace(" ", "").split(",") if x}
ALLOWED = ADMIN_IDS | FRIEND_IDS
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# In-memory queue: photos remain only while the process is running.
queues = {}

def api(method, data=None, timeout=40):
    r = requests.post(f"{API}/{method}", json=data or {}, timeout=timeout)
    payload = r.json()
    if not payload.get("ok"):
        raise RuntimeError(payload.get("description", "Telegram API error"))
    return payload["result"]

def send(chat_id, text, reply_markup=None):
    data = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        data["reply_markup"] = reply_markup
    return api("sendMessage", data)

def allowed(user_id):
    return user_id in ALLOWED

def keyboard():
    return {"inline_keyboard": [
        [{"text": "✅ Готово — создать карусель", "callback_data": "finish"}],
        [{"text": "🗑 Очистить фотографии", "callback_data": "clear"}]
    ]}

def get_photo_id(message):
    photos = message.get("photo") or []
    return photos[-1].get("file_id") if photos else None

def fallback_album(chat_id, photo_ids, caption):
    # Telegram albums accept 2–10 media items per request.
    for start in range(0, len(photo_ids), 10):
        chunk = photo_ids[start:start+10]
        media = []
        for i, fid in enumerate(chunk):
            item = {"type": "photo", "media": fid}
            if i == 0 and caption:
                item["caption"] = caption[:1024]
            media.append(item)
        if len(media) == 1:
            api("sendPhoto", {"chat_id": chat_id, "photo": chunk[0], "caption": caption[:1024]})
        else:
            api("sendMediaGroup", {"chat_id": chat_id, "media": media})

def publish(chat_id, user_id):
    state = queues.get(user_id, {})
    photos = state.get("photos", [])
    caption = state.get("caption", "")
    position = state.get("position", "below")
    if len(photos) < 2:
        send(chat_id, "Для карусели нужно минимум 2 фотографии. Добавь ещё одну.")
        return
    if len(photos) > 10:
        send(chat_id, "В одной карусели максимум 10 фотографий. Удали очередь и отправь не более 10.")
        return

    slide = {
        "type": "slideshow",
        "blocks": [{"type": "photo", "photo": {"type": "photo", "media": fid}} for fid in photos]
    }
    text_blocks = [{"type": "paragraph", "text": caption}] if caption else []
    blocks = (text_blocks + [slide]) if position == "above" else ([slide] + text_blocks)
    try:
        api("sendRichMessage", {
            "chat_id": chat_id,
            "rich_message": {"blocks": blocks}
        })
        send(chat_id, "Готово! Карусель отправлена. Её можно переслать в канал.")
    except Exception as exc:
        logging.warning("Rich message failed; using album fallback: %s", exc)
        fallback_album(chat_id, photos, caption)
        send(chat_id, "Telegram не принял нативную карусель в этом чате, поэтому отправил обычный фотоальбом.")
    queues.pop(user_id, None)

def handle_message(message):
    chat_id = message["chat"]["id"]
    user = message.get("from", {})
    user_id = user.get("id")
    text = (message.get("text") or "").strip()

    if text == "/myid":
        send(chat_id, f"Твой Telegram ID: <code>{user_id}</code>")
        return
    if not allowed(user_id):
        send(chat_id, f"Доступ закрыт. Твой ID: <code>{user_id}</code>. Попроси владельца добавить тебя.")
        return
    if text.startswith("/start"):
        send(chat_id,
             "Привет! Я создаю нативные карусели Telegram.\\n\\n"
             "1) Отправь 2–10 фотографий (по одной или альбомом).\\n"
             "2) При желании добавь подпись к первой фотографии или отправь текст отдельно.\\n"
             "3) Нажми «Готово — создать карусель».\\n\\n"
             "Команды: /done — создать, /clear — очистить, /myid — узнать свой ID.")
        return
    if text == "/above" or text == "/below":
        state = queues.get(user_id)
        if state and state.get("photos"):
            state["position"] = "above" if text == "/above" else "below"
            send(chat_id, "Положение текста сохранено.")
        else:
            send(chat_id, "Сначала отправь фотографии.")
        return
    if text == "/help":
        send(chat_id, "Отправь 2–10 фото, затем /done. Чтобы очистить очередь — /clear. Чтобы узнать ID — /myid.")
        return
    if text == "/clear":
        queues.pop(user_id, None)
        send(chat_id, "Очередь фотографий очищена.")
        return
    if text == "/done":
        publish(chat_id, user_id)
        return

    fid = get_photo_id(message)
    if fid:
        state = queues.setdefault(user_id, {"photos": [], "caption": "", "position": "below"})
        if fid not in state["photos"]:
            state["photos"].append(fid)
        if message.get("caption"):
            state["caption"] = message["caption"]
        n = len(state["photos"])
        send(chat_id, f"Фото принято: {n}/10. Добавь остальные и нажми кнопку ниже.", keyboard())
        return

    if text:
        state = queues.get(user_id)
        if state and state.get("photos"):
            state["caption"] = text
            send(chat_id, "Подпись сохранена. Отправить текст над или под каруселью? Напиши /above или /below, затем /done.")
            return
        send(chat_id, "Сначала отправь 2–10 фотографий.")

def handle_callback(query):
    user = query.get("from", {})
    user_id = user.get("id")
    chat_id = query.get("message", {}).get("chat", {}).get("id")
    data = query.get("data")
    api("answerCallbackQuery", {"callback_query_id": query["id"]})
    if not allowed(user_id):
        return
    if data == "finish":
        publish(chat_id, user_id)
    elif data == "clear":
        queues.pop(user_id, None)
        send(chat_id, "Очередь очищена.")

def main():
    logging.info("Bot started. Allowed IDs configured: %s", bool(ALLOWED))
    offset = None
    while True:
        try:
            params = {"timeout": 30}
            if offset is not None:
                params["offset"] = offset
            updates = requests.get(f"{API}/getUpdates", params=params, timeout=40).json()
            if not updates.get("ok"):
                raise RuntimeError(updates.get("description"))
            for update in updates["result"]:
                offset = update["update_id"] + 1
                if "message" in update:
                    msg = update["message"]
                    # Only private chats are supported for building posts.
                    if msg.get("chat", {}).get("type") == "private":
                        handle_message(msg)
                elif "callback_query" in update:
                    handle_callback(update["callback_query"])
        except KeyboardInterrupt:
            break
        except Exception:
            logging.exception("Polling error")
            time.sleep(3)

if __name__ == "__main__":
    main()
