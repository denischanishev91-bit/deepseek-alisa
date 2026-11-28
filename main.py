import os
import uuid
import random
import asyncio
import httpx
import re
from fastapi import FastAPI, Request, BackgroundTasks
from supabase import create_client

app = FastAPI()

@app.get("/")
async def health_check():
    return {"status": "ok", "message": "DeepSeek Alisa Skill is running!"}

# --- НАСТРОЙКИ API ---
DEEPSEEK_API_URL = "https://api.deepseek.com/v1/chat/completions"
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")

# --- НАСТРОЙКИ SUPABASE ---
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

# --- НАСТРОЙКИ ПОЧТЫ (Resend API) ---
RESEND_API_KEY = os.getenv("RESEND_API_KEY")
TO_EMAIL = os.getenv("TO_EMAIL") # Куда присылать (можно тот же email)

# Глобальные переменные
response_cache = {}
MAX_HISTORY_MESSAGES = 20

WAIT_PHRASES = [
    "Так, нейроны зашевелились, секунду...",
    "Уже гуглю в своих тайных знаниях...",
    "Мозг кипит, подожди чуть-чуть...",
    "Секунду, консультируюсь с цифровыми духами...",
    "Обрабатываю запрос. Не переключайтесь!",
    "Мои алгоритмы напряглись. Секунду...",
    "Загружаю ответ из глубин подсознания...",
    "Так, сейчас найду нужную информацию в своих терабайтах..."
]

GREETINGS = [
    "О, привет! Нейроны разогреты, память подключена. Управлять мной просто: скажи 'Новый чат' для свежих идей, 'Мои чаты' — чтобы полистать архив, а 'Удали чат и номер' — для генеральной уборки. С чего начнем?",
    "Здрасьте! Я на связи. Умею болтать, запоминать и даже отправлять всё на почту. Скажи 'Новый чат', если хочешь начать с чистого листа. 'Мои чаты' — если хочешь вспомнить наши тайны. С чего начнем?",
    "Приветствую! Мои терабайты к вашим услугам. Чтобы я не запуталась, используй 'Новый чат', 'Мои чаты' или 'Удали чат'. А если наговоришь важное — скажи 'Отправь на почту'. Погнали?",
    "Салют! Краткий инструктаж: 'Новый чат' — начать сначала, 'Мои чаты' — список старых. Если наговоришь важное — скажи 'Отправь на почту'. Погнали общаться?",
    "Йо! Система на связи. Запоминаю всё. Хочешь новую тему — 'Новый чат'. Хочешь вернуть прошлую — 'Мои чаты'. С чего начинаем?"
]

WORD_TO_NUM = {
    "один": 1, "первый": 1, "два": 2, "второй": 2, "три": 3, "третий": 3,
    "четыре": 4, "четвертый": 4, "пять": 5, "пятый": 5, "шесть": 6, "шестой": 6,
    "семь": 7, "седьмой": 7, "восемь": 8, "восьмой": 8, "девять": 9, "девятый": 9,
    "десять": 10, "десятый": 10
}

# --- ФУНКЦИИ SUPABASE ---
def load_data():
    try:
        response = supabase.table("alice_users").select("user_id", "data").execute()
        return {row["user_id"]: row["data"] for row in response.data}
    except Exception as e:
        print(f"Ошибка загрузки из Supabase: {e}")
        return {}

def save_data(data):
    try:
        records = [{"user_id": uid, "data": udata} for uid, udata in data.items()]
        if records:
            supabase.table("alice_users").upsert(records).execute()
    except Exception as e:
        print(f"Ошибка сохранения в Supabase: {e}")

def get_user_data(data, user_id):
    if user_id not in data:
        data[user_id] = {"active_chat": None, "chats": {}}
    return data[user_id]

def create_new_chat(user_id):
    data = load_data()
    user_data = get_user_data(data, user_id)
    chat_id = str(uuid.uuid4())[:6]
    user_data["chats"][chat_id] = {"title": "Новый диалог", "messages": []}
    user_data["active_chat"] = chat_id
    save_data(data)
    return chat_id

def add_message_to_active_chat(user_id, role, content):
    data = load_data()
    user_data = get_user_data(data, user_id)
    active_chat = user_data.get("active_chat")
    
    if not active_chat or active_chat not in user_data["chats"]:
        chat_id = str(uuid.uuid4())[:6]
        user_data["chats"][chat_id] = {"title": "Новый диалог", "messages": []}
        user_data["active_chat"] = chat_id
        active_chat = chat_id
        
    chat = user_data["chats"][active_chat]
    chat["messages"].append({"role": role, "content": content})
    
    if len(chat["messages"]) > MAX_HISTORY_MESSAGES:
        chat["messages"] = chat["messages"][-MAX_HISTORY_MESSAGES:]
        
    if role == "user" and chat["title"] == "Новый диалог":
        chat["title"] = content[:30] + ("..." if len(content) > 30 else "")
        
    save_data(data)

def extract_number_from_text(text):
    text = text.lower()
    for word, num in WORD_TO_NUM.items():
        text = re.sub(r'\b' + word + r'\b', str(num), text)
    match = re.search(r'\b(\d+)\b', text)
    if match:
        return int(match.group(1))
    return None

# --- ФУНКЦИЯ ОТПРАВКИ ПОЧТЫ (HTTP API) ---
async def send_email_via_api(subject, body):
    """Отправляет письмо через Resend API (работает без блокировок Render)."""
    if not RESEND_API_KEY or not TO_EMAIL:
        print("Ошибка: RESEND_API_KEY или TO_EMAIL не заданы.")
        return
        
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {RESEND_API_KEY}"},
                json={
                    "from": "onboarding@resend.dev", # Дефолтный адрес отправителя Resend
                    "to": TO_EMAIL,
                    "subject": subject,
                    "text": body
                },
                timeout=15.0
            )
            if response.status_code != 200:
                print(f"Ошибка Resend API: {response.text}")
        except Exception as e:
            print(f"Ошибка сети при отправке письма: {e}")

# -----------------------------------

@app.post("/")
async def main(request: Request, background_tasks: BackgroundTasks):
    body = await request.json()
    session_id = body["session"]["session_id"]
    user_id = body["session"]["user_id"]
    
    user_text = body.get("request", {}).get("original_utterance", "").strip()
    payload = body.get("request", {}).get("payload")
    text_lower = user_text.lower()

    # --- ПРИВЕТСТВИЕ ---
    if not user_text or text_lower in ["запусти", "старт", "запусти навык"]:
        greeting = random.choice(GREETINGS)
        return {
            "version": body["version"], "session": body["session"],
            "response": {"text": greeting, "end_session": False}
        }

    # --- ОТПРАВКА НА ПОЧТУ ---
    if ("отправь" in text_lower or "скинь" in text_lower) and ("почт" in text_lower or "мейл" in text_lower):
        data = load_data()
        user_data = get_user_data(data, user_id)
        active_chat_id = user_data.get("active_chat")
        
        if active_chat_id and active_chat_id in user_data["chats"]:
            chat = user_data["chats"][active_chat_id]
            
            email_text = f"Выгрузка из диалога: {chat['title']}\n\n"
            for msg in chat["messages"]:
                role = "Вы" if msg["role"] == "user" else "ИИ"
                email_text += f"[{role}]: {msg['content']}\n\n"
            
            # ДОБАВЛЯЕМ ЗАДАЧУ В ФОН: сервер ответит Алисе сразу, а письмо уйдет параллельно
            background_tasks.add_task(send_email_via_api, f"Алиса: {chat['title']}", email_text)
            
            return {
                "version": body["version"], "session": body["session"],
                "response": {"text": "Принято! Отправляю этот диалог на вашу почту в фоне.", "end_session": False}
            }
        else:
            return {
                "version": body["version"], "session": body["session"],
                "response": {"text": "Мы еще ничего не обсуждали в этом чате, отправлять нечего.", "end_session": False}
            }

    # --- УПРАВЛЕНИЕ ЧАТАМИ ---
    if text_lower in ["новый чат", "новый диалог", "начнем сначала", "очисти память"]:
        create_new_chat(user_id)
        return {"version": body["version"], "session": body["session"], "response": {"text": "Начинаем новый диалог. О чем поговорим?", "end_session": False}}

    if text_lower in ["мои чаты", "список чатов", "какие есть чаты"]:
        data = load_data()
        user_data = get_user_data(data, user_id)
        chats = user_data["chats"]
        if not chats:
            return {"version": body["version"], "session": body["session"], "response": {"text": "У нас пока нет сохраненных диалогов.", "end_session": False}}
            
        chat_list_text = "Ваши сохраненные диалоги: "
        buttons = []
        for i, (chat_id, chat_info) in enumerate(chats.items(), 1):
            chat_list_text += f"{i}. {chat_info['title']}. "
            buttons.append({"title": f"Чат {i}", "payload": f"switch_chat_{chat_id}", "hide": False})
        return {"version": body["version"], "session": body["session"], "response": {"text": chat_list_text, "buttons": buttons, "end_session": False}}

    if ("переименуй" in text_lower or "назови" in text_lower) and ("чат" in text_lower or "диалог" in text_lower):
        chat_num = extract_number_from_text(text_lower)
        new_title = ""
        match = re.search(r'(?:в|на)\s+(.+)', text_lower)
        if match: new_title = match.group(1).strip()
        
        if new_title:
            data = load_data()
            user_data = get_user_data(data, user_id)
            chats = list(user_data["chats"].items())
            target_chat_id = None
            if chat_num is not None and 0 <= (chat_num - 1) < len(chats):
                target_chat_id = chats[chat_num - 1][0]
            elif chat_num is None and user_data.get("active_chat"):
                target_chat_id = user_data["active_chat"]

            if target_chat_id:
                user_data["chats"][target_chat_id]["title"] = new_title[:40]
                save_data(data)
                return {"version": body["version"], "session": body["session"], "response": {"text": f"Отлично, теперь этот чат называется «{new_title}».", "end_session": False}}

    if "удали" in text_lower and ("чат" in text_lower or "диалог" in text_lower):
        chat_num = extract_number_from_text(text_lower)
        if chat_num is not None:
            data = load_data()
            user_data = get_user_data(data, user_id)
            chats = list(user_data["chats"].items())
            if 0 <= (chat_num - 1) < len(chats):
                chat_id, chat_info = chats[chat_num - 1]
                title = chat_info["title"]
                del user_data["chats"][chat_id]
                if user_data.get("active_chat") == chat_id:
                    user_data["active_chat"] = list(user_data["chats"].keys())[0] if user_data["chats"] else None
                save_data(data)
                return {"version": body["version"], "session": body["session"], "response": {"text": f"Чат «{title}» успешно удален.", "end_session": False}}

    if payload and payload.startswith("switch_chat_"):
        chat_id = payload.replace("switch_chat_", "")
        data = load_data()
        user_data = get_user_data(data, user_id)
        if chat_id in user_data["chats"]:
            user_data["active_chat"] = chat_id
            save_data(data)
            return {"version": body["version"], "session": body["session"], "response": {"text": f"Переключилась на диалог: {user_data['chats'][chat_id]['title']}.", "end_session": False}}

    if "чат" in text_lower or "диалог" in text_lower:
        chat_num = extract_number_from_text(text_lower)
        if chat_num is not None:
            data = load_data()
            user_data = get_user_data(data, user_id)
            chats = list(user_data["chats"].items())
            if 0 <= (chat_num - 1) < len(chats):
                chat_id, chat_info = chats[chat_num - 1]
                user_data["active_chat"] = chat_id
                save_data(data)
                return {"version": body["version"], "session": body["session"], "response": {"text": f"Переключилась на диалог номер {chat_num}: {chat_info['title']}.", "end_session": False}}

    # --- ОБЫЧНЫЙ ДИАЛОГ ---
    if text_lower in ["продолжить", "да", "слушаю", "давай"] or payload == "get_answer":
        if session_id in response_cache:
            final_answer = response_cache.pop(session_id)
            add_message_to_active_chat(user_id, "assistant", final_answer)
            return {"version": body["version"], "session": body["session"], "response": {"text": final_answer, "end_session": False}}
        else:
            return {"version": body["version"], "session": body["session"], "response": {"text": "Я все еще думаю...", "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}], "end_session": False}}

    add_message_to_active_chat(user_id, "user", user_text)
    task = asyncio.create_task(fetch_deepseek_answer(session_id, user_id))

    try:
        await asyncio.wait_for(task, timeout=3.5)
        final_answer = response_cache.pop(session_id)
        add_message_to_active_chat(user_id, "assistant", final_answer)
        return {"version": body["version"], "session": body["session"], "response": {"text": final_answer, "end_session": False}}
    except asyncio.TimeoutError:
        return {"version": body["version"], "session": body["session"], "response": {"text": random.choice(WAIT_PHRASES), "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}], "end_session": False}}

async def fetch_deepseek_answer(session_id: str, user_id: str):
    data = load_data()
    user_data = get_user_data(data, user_id)
    active_chat_id = user_data.get("active_chat")
    history = user_data["chats"][active_chat_id]["messages"] if active_chat_id in user_data["chats"] else []
    
    messages = [
        {"role": "system", "content": "Ты полезный голосовой ассистент. Отвечай четко и развернуто (3-5 предложений). Если тебя просят составить список, форматируй его с цифрами. Учитывай контекст."}
    ] + history

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                DEEPSEEK_API_URL, headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                json={"model": "deepseek-chat", "messages": messages, "max_tokens": 400}, timeout=30.0
            )
            answer = response.json()["choices"][0]["message"]["content"]
            response_cache[session_id] = answer if answer.strip() else "Не смогла сформулировать ответ."
        except Exception as e:
            print(f"Ошибка DeepSeek: {e}")
            response_cache[session_id] = "Извините, произошла ошибка."
