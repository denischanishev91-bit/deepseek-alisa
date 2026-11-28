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

# --- НАСТРОЙКИ ПОЧТЫ ---
RESEND_API_KEY = os.getenv("RESEND_API_KEY")
TO_EMAIL = os.getenv("TO_EMAIL")

response_cache = {}
MAX_HISTORY_MESSAGES = 20

# ГЛОБАЛЬНЫЙ КЕШ В ПАМЯТИ (чтобы не дергать базу каждый раз)
user_cache = {}
fallback_users = set() # Пользователи, у которых база не ответила вовремя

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
    "О, привет! Нейроны разогреты, память подключена. Скажи 'Новый чат' для свежих идей, 'Мои чаты' — чтобы полистать архив, а 'Удали чат и номер' — для генеральной уборки. С чего начнем?",
    "Здрасьте! Умею болтать, запоминать и отправлять на почту. Скажи 'Новый чат', если хочешь начать с чистого листа. 'Мои чаты' — если хочешь вспомнить тайны. С чего начнем?",
    "Приветствую! Используй 'Новый чат', 'Мои чаты' или 'Удали чат'. А если наговоришь важное — скажи 'Отправь на почту'. Погнали?",
    "Салют! 'Новый чат' — начать сначала, 'Мои чаты' — список старых. Если наговоришь важное — скажи 'Отправь на почту'. Погнали общаться?",
    "Йо! Система на связи. Хочешь новую тему — 'Новый чат'. Хочешь вернуть прошлую — 'Мои чаты'. С чего начинаем?"
]

WORD_TO_NUM = {
    "один": 1, "первый": 1, "два": 2, "второй": 2, "три": 3, "третий": 3,
    "четыре": 4, "четвертый": 4, "пять": 5, "пятый": 5, "шесть": 6, "шестой": 6,
    "семь": 7, "седьмой": 7, "восемь": 8, "восьмой": 8, "девять": 9, "девятый": 9,
    "десять": 10, "десятый": 10
}

# --- УМНЫЕ ФУНКЦИИ РАБОТЫ С SUPABASE ---
async def get_user_data(user_id):
    # 1. Если данные уже в памяти, отдаем их МГНОВЕННО (без запросов в БД)
    if user_id in user_cache:
        return user_cache[user_id]
        
    try:
        # 2. Если в памяти нет, идем в Supabase с жестким лимитом в 1.5 секунды
        response = await asyncio.wait_for(
            asyncio.to_thread(
                supabase.table("alice_users").select("data").eq("user_id", user_id).execute
            ),
            timeout=1.5 
        )
        if response.data:
            data = response.data[0]["data"]
            user_cache[user_id] = data  # Сохраняем в память, чтобы больше не тормозить
            return data
        else:
            data = {"active_chat": None, "chats": {}}
            user_cache[user_id] = data
            return data
    except asyncio.TimeoutError:
        print(f"⚠️ Таймаут Supabase для пользователя {user_id}")
        fallback_users.add(user_id) # Запоминаем, что база тормознула
    except Exception as e:
        print(f"⚠️ Ошибка загрузки из Supabase: {e}")
        fallback_users.add(user_id)
        
    # 3. Если база не ответила, возвращаем пустую структуру (как вы и просили)
    return {"active_chat": None, "chats": {}}

async def save_user_data(user_id, user_data):
    # Если база тупила при загрузке, мы НЕ перезаписываем её пустыми данными (чтобы не потерять историю)
    if user_id in fallback_users:
        return 
        
    user_cache[user_id] = user_data # Обновляем память
    try:
        # Сохраняем в фоне, чтобы не задерживать ответ Алисе
        await asyncio.to_thread(
            supabase.table("alice_users").upsert({"user_id": user_id, "data": user_data}).execute
        )
    except Exception as e:
        print(f"⚠️ Ошибка сохранения в Supabase: {e}")

async def add_message_to_active_chat(user_id, role, content):
    user_data = await get_user_data(user_id)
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
        
    await save_user_data(user_id, user_data)

def extract_number_from_text(text):
    text = text.lower()
    for word, num in WORD_TO_NUM.items():
        text = re.sub(r'\b' + word + r'\b', str(num), text)
    match = re.search(r'\b(\d+)\b', text)
    if match:
        return int(match.group(1))
    return None

async def send_email_via_api(subject, body):
    if not RESEND_API_KEY or not TO_EMAIL:
        print("Ошибка: RESEND_API_KEY или TO_EMAIL не заданы.")
        return
    async with httpx.AsyncClient() as client:
        try:
            await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {RESEND_API_KEY}"},
                json={"from": "onboarding@resend.dev", "to": TO_EMAIL, "subject": subject, "text": body},
                timeout=15.0
            )
        except Exception as e:
            print(f"Ошибка отправки: {e}")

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
        return {
            "version": body["version"], "session": body["session"],
            "response": {"text": random.choice(GREETINGS), "end_session": False}
        }

    # --- ОТПРАВКА НА ПОЧТУ ---
    if ("отправь" in text_lower or "скинь" in text_lower) and ("почт" in text_lower or "мейл" in text_lower):
        user_data = await get_user_data(user_id)
        active_chat_id = user_data.get("active_chat")
        
        if active_chat_id and active_chat_id in user_data.get("chats", {}):
            chat = user_data["chats"][active_chat_id]
            email_text = f"Выгрузка из диалога: {chat['title']}\n\n"
            for msg in chat["messages"]:
                role = "Вы" if msg["role"] == "user" else "ИИ"
                email_text += f"[{role}]: {msg['content']}\n\n"
            
            background_tasks.add_task(send_email_via_api, f"Алиса: {chat['title']}", email_text)
            return {
                "version": body["version"], "session": body["session"],
                "response": {"text": "Принято! Отправляю этот диалог на вашу почту.", "end_session": False}
            }

    # --- УПРАВЛЕНИЕ ЧАТАМИ ---
    if text_lower in ["новый чат", "новый диалог", "начнем сначала", "очисти память"]:
        user_data = await get_user_data(user_id)
        chat_id = str(uuid.uuid4())[:6]
        user_data["chats"][chat_id] = {"title": "Новый диалог", "messages": []}
        user_data["active_chat"] = chat_id
        await save_user_data(user_id, user_data)
        return {"version": body["version"], "session": body["session"], "response": {"text": "Начинаем новый диалог. О чем поговорим?", "end_session": False}}

    if text_lower in ["мои чаты", "список чатов", "какие есть чаты"]:
        user_data = await get_user_data(user_id)
        chats = user_data.get("chats", {})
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
        match = re.search(r'(?:в|на)\s+(.+)', text_lower)
        if match:
            new_title = match.group(1).strip()
            user_data = await get_user_data(user_id)
            chats = list(user_data.get("chats", {}).items())
            target_chat_id = None
            if chat_num is not None and 0 <= (chat_num - 1) < len(chats):
                target_chat_id = chats[chat_num - 1][0]
            elif chat_num is None and user_data.get("active_chat"):
                target_chat_id = user_data["active_chat"]

            if target_chat_id and target_chat_id in user_data["chats"]:
                user_data["chats"][target_chat_id]["title"] = new_title[:40]
                await save_user_data(user_id, user_data)
                return {"version": body["version"], "session": body["session"], "response": {"text": f"Отлично, теперь этот чат называется «{new_title}».", "end_session": False}}

    if "удали" in text_lower and ("чат" in text_lower or "диалог" in text_lower):
        chat_num = extract_number_from_text(text_lower)
        if chat_num is not None:
            user_data = await get_user_data(user_id)
            chats = list(user_data.get("chats", {}).items())
            if 0 <= (chat_num - 1) < len(chats):
                chat_id, chat_info = chats[chat_num - 1]
                title = chat_info["title"]
                del user_data["chats"][chat_id]
                if user_data.get("active_chat") == chat_id:
                    user_data["active_chat"] = list(user_data["chats"].keys())[0] if user_data["chats"] else None
                await save_user_data(user_id, user_data)
                return {"version": body["version"], "session": body["session"], "response": {"text": f"Чат «{title}» успешно удален.", "end_session": False}}

    if payload and payload.startswith("switch_chat_"):
        chat_id = payload.replace("switch_chat_", "")
        user_data = await get_user_data(user_id)
        if chat_id in user_data.get("chats", {}):
            user_data["active_chat"] = chat_id
            await save_user_data(user_id, user_data)
            return {"version": body["version"], "session": body["session"], "response": {"text": f"Переключилась на диалог: {user_data['chats'][chat_id]['title']}.", "end_session": False}}

    if "чат" in text_lower or "диалог" in text_lower:
        chat_num = extract_number_from_text(text_lower)
        if chat_num is not None:
            user_data = await get_user_data(user_id)
            chats = list(user_data.get("chats", {}).items())
            if 0 <= (chat_num - 1) < len(chats):
                chat_id, chat_info = chats[chat_num - 1]
                user_data["active_chat"] = chat_id
                await save_user_data(user_id, user_data)
                return {"version": body["version"], "session": body["session"], "response": {"text": f"Переключилась на диалог номер {chat_num}: {chat_info['title']}.", "end_session": False}}

    # --- ОБЫЧНЫЙ ДИАЛОГ ---
    if text_lower in ["продолжить", "да", "слушаю", "давай"] or payload == "get_answer":
        if session_id in response_cache:
            final_answer = response_cache.pop(session_id)
            await add_message_to_active_chat(user_id, "assistant", final_answer)
            return {"version": body["version"], "session": body["session"], "response": {"text": final_answer, "end_session": False}}
        else:
            return {"version": body["version"], "session": body["session"], "response": {"text": "Я все еще думаю...", "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}], "end_session": False}}

    await add_message_to_active_chat(user_id, "user", user_text)
    task = asyncio.create_task(fetch_deepseek_answer(session_id, user_id))

    try:
        await asyncio.wait_for(task, timeout=3.5)
        final_answer = response_cache.pop(session_id)
        await add_message_to_active_chat(user_id, "assistant", final_answer)
        return {"version": body["version"], "session": body["session"], "response": {"text": final_answer, "end_session": False}}
    except asyncio.TimeoutError:
        return {"version": body["version"], "session": body["session"], "response": {"text": random.choice(WAIT_PHRASES), "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}], "end_session": False}}

async def fetch_deepseek_answer(session_id: str, user_id: str):
    user_data = await get_user_data(user_id)
    active_chat_id = user_data.get("active_chat")
    history = user_data["chats"][active_chat_id]["messages"] if active_chat_id in user_data.get("chats", {}) else []
    
    messages = [
        {"role": "system", "content": "Ты голосовой ассистент. Отвечай четко (3-5 предложений). Если просят список, форматируй цифрами. Учитывай контекст."}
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
