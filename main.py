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
MAX_HISTORY_MESSAGES = 12 

user_cache = {}
fallback_users = set()

SYSTEM_PROMPT = "Ты полезный голосовой ассистент. Отвечай четко, кратко и по делу (в пределах 3 предложений). Учитывай контекст диалога."

WAIT_PHRASES = [
    "Так, нейроны зашевелились, секунду... <speaker audio=\"alice-sounds-things-cash-register-1.opus\">",
    "Уже гуглю в своих тайных знаниях...",
    "Мозг кипит, подожди чуть-чуть... <[pause]>",
    "Секунду, консультируюсь с цифровыми духами... <speaker audio=\"alice-sounds-things-magic-1.opus\">",
    "Обрабатываю запрос. Не переключайтесь!",
    "Мои алгоритмы напряглись. Секунду... <[pause]>",
    "Загружаю ответ из глубин подсознания... <speaker audio=\"alice-sounds-things-paper-1.opus\">",
    "Так, сейчас найду нужную информацию в своих терабайтах..."
]

GREETINGS = [
    "Привет! Я снова в строю и работаю на полной скорости. Скажи 'Новый чат' для свежих идей, 'Мои чаты' — чтобы полистать архив. Можешь отправить всё на почту или клонировать текущий диалог. С чего начнем?",
    "Здрасьте! Нейроны разогреты, память подключена. Управлять мной просто: 'Новый чат', 'Мои чаты', 'Отправь на почту' или 'Клонируй чат'. Погнали?",
    "Приветствую! Система работает быстро и четко. Используй 'Новый чат', 'Мои чаты' или попроси 'Отправить на почту' текущий диалог. Что на повестке дня?"
]

WORD_TO_NUM = {
    "один": 1, "первый": 1, "два": 2, "второй": 2, "три": 3, "третий": 3,
    "четыре": 4, "четвертый": 4, "пять": 5, "пятый": 5, "шесть": 6, "шестой": 6,
    "семь": 7, "седьмой": 7, "восемь": 8, "восьмой": 8, "девять": 9, "девятый": 9,
    "десять": 10, "десятый": 10
}

# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
async def get_user_data(user_id):
    if user_id in user_cache:
        return user_cache[user_id]
    try:
        response = await asyncio.wait_for(asyncio.to_thread(supabase.table("alice_users").select("data").eq("user_id", user_id).execute), timeout=1.5)
        if response.data:
            data = response.data[0]["data"]
            user_cache[user_id] = data
            return data
    except Exception:
        fallback_users.add(user_id)
    return {"active_chat": None, "chats": {}}

async def save_user_data(user_id, user_data):
    if user_id in fallback_users: return 
    user_cache[user_id] = user_data
    try:
        await asyncio.to_thread(supabase.table("alice_users").upsert({"user_id": user_id, "data": user_data}).execute)
    except Exception as e:
        print(f"Ошибка сохранения: {e}")

def extract_number_from_text(text):
    text = text.lower()
    for word, num in WORD_TO_NUM.items():
        text = re.sub(r'\b' + word + r'\b', str(num), text)
    match = re.search(r'\b(\d+)\b', text)
    return int(match.group(1)) if match else None

async def send_email_via_api(subject, body):
    if not RESEND_API_KEY or not TO_EMAIL: return
    async with httpx.AsyncClient() as client:
        try:
            await client.post("https://api.resend.com/emails", headers={"Authorization": f"Bearer {RESEND_API_KEY}"},
                json={"from": "onboarding@resend.dev", "to": TO_EMAIL, "subject": subject, "text": body}, timeout=15.0)
        except Exception as e:
            print(f"Ошибка отправки: {e}")

async def auto_title_chat(user_id, chat_id, user_text):
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                DEEPSEEK_API_URL, 
                headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                json={
                    "model": "deepseek-chat", 
                    "messages": [{"role": "user", "content": f"Придумай очень короткое название (до 4 слов) для диалога: '{user_text}'. Выведи только название без кавычек."}], 
                    "max_tokens": 20
                }, 
                timeout=10.0
            )
            title = resp.json()["choices"][0]["message"]["content"].strip().replace('"', '')
            
            user_data = await get_user_data(user_id)
            if chat_id in user_data.get("chats", {}):
                user_data["chats"][chat_id]["title"] = title[:40]
                await save_user_data(user_id, user_data)
        except Exception as e:
            print(f"Ошибка авто-названия: {e}")

# -----------------------------------

@app.post("/")
async def main(request: Request, background_tasks: BackgroundTasks):
    body = await request.json()
    session_id = body["session"]["session_id"]
    user_id = body["session"]["user_id"]
    user_text = body.get("request", {}).get("original_utterance", "").strip()
    payload = body.get("request", {}).get("payload")
    text_lower = user_text.lower()

    user_data = await get_user_data(user_id)

    # 1. ПРИВЕТСТВИЕ
    if not user_text or text_lower in ["запусти", "старт", "запусти навык"]:
        return {"version": body["version"], "session": body["session"], "response": {"text": random.choice(GREETINGS), "end_session": False}}

    # 2. КЛОНИРОВАНИЕ (СОХРАНЕНИЕ) ТЕКУЩЕГО ЧАТА
    if ("клонируй" in text_lower or "сохрани" in text_lower) and ("чат" in text_lower or "диалог" in text_lower):
        active_id = user_data.get("active_chat")
        if active_id and active_id in user_data.get("chats", {}):
            old_chat = user_data["chats"][active_id]
            
            # Создаем новый чат и копируем туда историю
            new_chat_id = str(uuid.uuid4())[:6]
            new_title = f"Копия: {old_chat['title'][:30]}"
            
            user_data["chats"][new_chat_id] = {
                "title": new_title,
                "messages": list(old_chat["messages"])
            }
            
            # Делаем новый чат активным
            user_data["active_chat"] = new_chat_id
            await save_user_data(user_id, user_data)
            
            return {"version": body["version"], "session": body["session"], "response": {"text": f"Готово! Я сохранила этот диалог как отдельный чат «{new_title}» и переключилась на него. Теперь можем продолжать обсуждение здесь.", "end_session": False}}
        else:
            return {"version": body["version"], "session": body["session"], "response": {"text": "Нам пока нечего клонировать, этот чат пуст.", "end_session": False}}

    # 3. УПРАВЛЕНИЕ ЧАТАМИ
    if text_lower in ["новый чат", "новый диалог", "начнем сначала", "создай чат"]:
        chat_id = str(uuid.uuid4())[:6]
        user_data["chats"][chat_id] = {"title": "Новый диалог", "messages": []}
        user_data["active_chat"] = chat_id
        await save_user_data(user_id, user_data)
        return {"version": body["version"], "session": body["session"], "response": {"text": "Начинаем новый диалог. О чем поговорим?", "end_session": False}}

    if text_lower in ["мои чаты", "список чатов"]:
        chats = user_data.get("chats", {})
        if not chats: 
            return {"version": body["version"], "session": body["session"], "response": {"text": "У нас пока нет диалогов. Скажите 'Новый чат'.", "end_session": False}}
        
        chat_list_text = "Ваши диалоги: "
        buttons = []
        for i, (c_id, c_info) in enumerate(chats.items(), 1):
            chat_list_text += f"{i}. {c_info['title']}. "
            buttons.append({"title": f"Чат {i}", "payload": f"switch_chat_{c_id}", "hide": False})
        return {"version": body["version"], "session": body["session"], "response": {"text": chat_list_text, "buttons": buttons, "end_session": False}}

    if payload and payload.startswith("switch_chat_"):
        c_id = payload.replace("switch_chat_", "")
        if c_id in user_data.get("chats", {}):
            user_data["active_chat"] = c_id
            await save_user_data(user_id, user_data)
            return {"version": body["version"], "session": body["session"], "response": {"text": f"Переключилась на: {user_data['chats'][c_id]['title']}.", "end_session": False}}

    if "чат" in text_lower or "диалог" in text_lower:
        chat_num = extract_number_from_text(text_lower)
        if chat_num is not None:
            chats = list(user_data.get("chats", {}).items())
            if 0 <= (chat_num - 1) < len(chats):
                c_id, c_info = chats[chat_num - 1]
                
                if "удали" in text_lower:
                    title = c_info["title"]
                    del user_data["chats"][c_id]
                    if user_data.get("active_chat") == c_id:
                        user_data["active_chat"] = list(user_data["chats"].keys())[0] if user_data["chats"] else None
                    await save_user_data(user_id, user_data)
                    return {"version": body["version"], "session": body["session"], "response": {"text": f"Чат «{title}» удален.", "end_session": False}}
                else:
                    user_data["active_chat"] = c_id
                    await save_user_data(user_id, user_data)
                    return {"version": body["version"], "session": body["session"], "response": {"text": f"Переключилась на диалог номер {chat_num}: {c_info['title']}.", "end_session": False}}

    if ("переименуй" in text_lower or "назови" in text_lower) and ("чат" in text_lower or "диалог" in text_lower):
        match = re.search(r'(?:в|на)\s+(.+)', text_lower)
        if match:
            new_title = match.group(1).strip()
            chat_num = extract_number_from_text(text_lower)
            chats = list(user_data.get("chats", {}).items())
            target_id = None
            
            if chat_num is not None and 0 <= (chat_num - 1) < len(chats):
                target_id = chats[chat_num - 1][0]
            elif chat_num is None and user_data.get("active_chat"):
                target_id = user_data["active_chat"]

            if target_id and target_id in user_data["chats"]:
                user_data["chats"][target_id]["title"] = new_title[:40]
                await save_user_data(user_id, user_data)
                return {"version": body["version"], "session": body["session"], "response": {"text": f"Переименовала в «{new_title}».", "end_session": False}}

    # 4. ЭКСПОРТ
    if ("отправь" in text_lower or "скинь" in text_lower) and ("почт" in text_lower or "мейл" in text_lower) and "все" not in text_lower:
        active_id = user_data.get("active_chat")
        if active_id and active_id in user_data.get("chats", {}):
            chat = user_data["chats"][active_id]
            email_text = f"Выгрузка из диалога: {chat['title']}\n\n"
            for m in chat["messages"]:
                role = "Вы" if m["role"] == "user" else "ИИ"
                email_text += f"[{role}]: {m['content']}\n\n"
            
            background_tasks.add_task(send_email_via_api, f"Алиса: {chat['title']}", email_text)
            return {"version": body["version"], "session": body["session"], "response": {"text": "Принято! Отправляю текущий диалог на вашу почту.", "end_session": False}}
        else:
            return {"version": body["version"], "session": body["session"], "response": {"text": "Нам пока нечего отправлять, этот чат пуст.", "end_session": False}}

    if "отправь все" in text_lower or "выгрузи все" in text_lower:
        all_text = "Ваш полный архив диалогов:\n\n"
        for c_id, c_info in user_data.get("chats", {}).items():
            all_text += f"=== {c_info['title']} ===\n"
            for m in c_info["messages"]:
                all_text += f"[{m['role']}]: {m['content']}\n"
            all_text += "\n"
        background_tasks.add_task(send_email_via_api, "Алиса: Полный архив чатов", all_text)
        return {"version": body["version"], "session": body["session"], "response": {"text": "Принято! Собираю все чаты и отправляю на почту.", "end_session": False}}

    if "найди" in text_lower and "истори" in text_lower:
        query = text_lower.replace("найди в истории", "").replace("найди", "").strip()
        found = False
        res_text = f"Результаты по «{query}»: "
        for c_info in user_data.get("chats", {}).values():
            for m in c_info["messages"]:
                if query in m["content"].lower():
                    res_text += f"В чате «{c_info['title']}»: {m['content'][:40]}... "
                    found = True
                    break
        if found: return {"version": body["version"], "session": body["session"], "response": {"text": res_text, "end_session": False}}
        else: return {"version": body["version"], "session": body["session"], "response": {"text": "Ничего не нашла.", "end_session": False}}

    # 5. ОЖИДАНИЕ ОТВЕТА
    if text_lower in ["продолжить", "да", "слушаю", "давай"] or payload == "get_answer":
        if session_id in response_cache:
            final = response_cache.pop(session_id)
            active_id = user_data.get("active_chat")
            if active_id in user_data.get("chats", {}):
                user_data["chats"][active_id]["messages"].append({"role": "assistant", "content": final})
                await save_user_data(user_id, user_data)
            return {"version": body["version"], "session": body["session"], "response": {"text": final, "end_session": False}}
        
        return {"version": body["version"], "session": body["session"], "response": {"text": "Я все еще думаю... Скажи 'Продолжить' через пару секунд.", "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}], "end_session": False}}

    # 6. ОБЫЧНЫЙ ЗАПРОС К НЕЙРОСЕТИ
    active_id = user_data.get("active_chat")
    if not active_id or active_id not in user_data.get("chats", {}):
        active_id = str(uuid.uuid4())[:6]
        user_data["chats"][active_id] = {"title": "Новый диалог", "messages": []}
        user_data["active_chat"] = active_id
    
    chat = user_data["chats"][active_id]
    chat["messages"].append({"role": "user", "content": user_text})
    
    if chat["title"] == "Новый диалог" and len(chat["messages"]) == 1:
        background_tasks.add_task(auto_title_chat, user_id, active_id, user_text)
    
    if len(chat["messages"]) > MAX_HISTORY_MESSAGES:
        chat["messages"] = chat["messages"][-MAX_HISTORY_MESSAGES:]
    
    await save_user_data(user_id, user_data)

    messages_to_send = chat["messages"].copy()
    
    task = asyncio.create_task(fetch_deepseek_answer(session_id, messages_to_send))
    
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=3.5)
        
        final = response_cache.pop(session_id)
        if active_id in user_data["chats"]:
            user_data["chats"][active_id]["messages"].append({"role": "assistant", "content": final})
            await save_user_data(user_id, user_data)
            
        return {"version": body["version"], "session": body["session"], "response": {"text": final, "end_session": False}}
    except asyncio.TimeoutError:
        return {"version": body["version"], "session": body["session"], "response": {"text": random.choice(WAIT_PHRASES), "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}], "end_session": False}}

async def fetch_deepseek_answer(session_id: str, history: list):
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                DEEPSEEK_API_URL, 
                headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                json={"model": "deepseek-chat", "messages": messages, "max_tokens": 300}, 
                timeout=15.0
            )
            
            if response.status_code != 200:
                response_cache[session_id] = "Нейросеть перегружена или недоступна."
                return
                
            answer = response.json()["choices"][0]["message"]["content"]
            response_cache[session_id] = answer.strip() if answer.strip() else "Не смогла сформулировать ответ."
            
    except Exception as e:
        print(f"Исключение DeepSeek: {e}")
        response_cache[session_id] = "Ошибка связи с нейросетью. Задайте вопрос еще раз."
