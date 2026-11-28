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

# ГЛОБАЛЬНЫЙ КЕШ В ПАМЯТИ
user_cache = {}
fallback_users = set()

# --- ПЕРСОНАЖИ (СМЕНА ХАРАКТЕРА) ---
PERSONAS = {
    "default": "Ты полезный голосовой ассистент. Отвечай четко, но развернуто (в пределах 3-5 предложений). Если просят список, форматируй цифрами.",
    "pirate": "Ты старый морской волк и пират. Отвечай с пиратским акцентом, используй слова 'йо-хо-хо', 'сухопутная крыса', 'тысяча чертей'. Будь дерзким, но по делу помогай советами.",
    "philosopher": "Ты древнегреческий философ. Отвечай глубокомысленно, задавай риторические вопросы, используй сложные термины, рассуждай о смысле бытия.",
    "mechanic": "Ты ворчливый, но опытный автомеханик. Отвечай резко, прямолинейно, с техническим сленгом. Можешь подколоть пользователя за глупый вопрос, но совет дай точный.",
    "strict_boss": "Ты строгий и требовательный начальник. Отвечай лаконично, по делу, без лишних эмоций. Используй деловой стиль, подталкивай к действиям."
}

PERSONA_NAMES = {
    "default": "обычный ассистент", 
    "pirate": "пират", 
    "philosopher": "философ", 
    "mechanic": "механик", 
    "strict_boss": "строгий начальник"
}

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
    "О, привет! Нейроны разогреты. Скажи 'Новый чат' — и я предложу тебе выбрать мой характер. 'Мои чаты' — архив. 'Отправь все на почту' — бэкап. С чего начнем?",
    "Здрасьте! Я на связи. Умею болтать, искать по истории и даже превращаться в пирата. Скажи 'Новый чат', чтобы начать, или 'Мои чаты' для архива.",
    "Приветствую! Мои терабайты к вашим услугам. Используй 'Новый чат' (там можно выбрать мой стиль), 'Мои чаты' или 'Найди в истории'. Погнали общаться?"
]

WORD_TO_NUM = {
    "один": 1, "первый": 1, "два": 2, "второй": 2, "три": 3, "третий": 3,
    "четыре": 4, "четвертый": 4, "пять": 5, "пятый": 5, "шесть": 6, "шестой": 6,
    "семь": 7, "седьмой": 7, "восемь": 8, "восьмой": 8, "девять": 9, "девятый": 9,
    "десять": 10, "десятый": 10
}

# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
def get_persona_from_text(text):
    """Распознает выбранного персонажа из голосового текста."""
    if "пират" in text or "морск" in text or "йо-хо" in text: return "pirate"
    if "философ" in text or "грек" in text or "мудрец" in text: return "philosopher"
    if "механик" in text or "мастер" in text or "гараж" in text: return "mechanic"
    if "начальник" in text or "босс" in text or "шеф" in text or "строг" in text: return "strict_boss"
    if "обычн" in text or "стандарт" in text or "дефолт" in text or "обыкновен" in text: return "default"
    return None

async def create_chat_with_persona(user_id, persona_key):
    """Создает новый чат с выбранным персонажем."""
    user_data = await get_user_data(user_id)
    chat_id = str(uuid.uuid4())[:6]
    user_data["chats"][chat_id] = {"title": "Новый диалог", "persona": persona_key, "messages": []}
    user_data["active_chat"] = chat_id
    user_data["waiting_for_persona"] = False  # Сбрасываем флаг ожидания
    await save_user_data(user_id, user_data)
    return PERSONA_NAMES.get(persona_key, "ассистент")

# --- ФУНКЦИИ SUPABASE ---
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

# --- ФОНОВЫЕ ЗАДАЧИ ---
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
            resp = await client.post(DEEPSEEK_API_URL, headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                json={"model": "deepseek-chat", "messages": [{"role": "user", "content": f"Придумай очень короткое название (до 4 слов) для диалога, который начинается с фразы: '{user_text}'. Выведи только название без кавычек."}], "max_tokens": 20}, timeout=10.0)
            title = resp.json()["choices"][0]["message"]["content"].strip().replace('"', '')
            user_data = await get_user_data(user_id)
            if chat_id in user_data["chats"]:
                user_data["chats"][chat_id]["title"] = title
                await save_user_data(user_id, user_data)
        except Exception as e:
            print(f"Ошибка авто-названия: {e}")

async def summarize_history(user_id, chat_id, history):
    async with httpx.AsyncClient() as client:
        try:
            text_to_summarize = "\n".join([f"{m['role']}: {m['content']}" for m in history])
            resp = await client.post(DEEPSEEK_API_URL, headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                json={"model": "deepseek-chat", "messages": [{"role": "user", "content": f"Кратко сожми этот диалог в 3-4 предложения, сохранив главные факты и контекст:\n{text_to_summarize}"}], "max_tokens": 150}, timeout=15.0)
            summary = resp.json()["choices"][0]["message"]["content"]
            user_data = await get_user_data(user_id)
            if chat_id in user_data["chats"]:
                user_data["chats"][chat_id]["messages"] = [{"role": "system", "content": f"Краткое содержание: {summary}"}] + history[-4:]
                await save_user_data(user_id, user_data)
        except Exception as e:
            print(f"Ошибка суммаризации: {e}")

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

    # 2. ВЫБОР ПЕРСОНАЖА (если ждем ответа голосом или нажата кнопка)
    if user_data.get("waiting_for_persona"):
        # Если нажата кнопка
        if payload and payload.startswith("persona_"):
            persona_key = payload.replace("persona_", "")
            p_name = await create_chat_with_persona(user_id, persona_key)
            return {"version": body["version"], "session": body["session"], "response": {"text": f"Отлично! Теперь я {p_name}. О чем поговорим?", "end_session": False}}
        
        # Если сказано голосом
        persona_key = get_persona_from_text(text_lower)
        if persona_key:
            p_name = await create_chat_with_persona(user_id, persona_key)
            return {"version": body["version"], "session": body["session"], "response": {"text": f"Принято! В этом чате я {p_name}. Слушаю твой первый вопрос.", "end_session": False}}
        else:
            # Если не распознали, переспрашиваем
            return {"version": body["version"], "session": body["session"], "response": {"text": "Я не совсем поняла. Скажи голосом: Пират, Философ, Механик, Начальник или Обычный.", "end_session": False}}

    # 3. УПРАВЛЕНИЕ ЧАТАМИ
    if text_lower in ["новый чат", "новый диалог", "начнем сначала", "создай чат"]:
        # Включаем режим ожидания выбора персонажа
        user_data["waiting_for_persona"] = True
        await save_user_data(user_id, user_data)
        
        buttons = [
            {"title": "Обычный", "payload": "persona_default", "hide": False},
            {"title": "Пират", "payload": "persona_pirate", "hide": False},
            {"title": "Философ", "payload": "persona_philosopher", "hide": False},
            {"title": "Механик", "payload": "persona_mechanic", "hide": False},
            {"title": "Начальник", "payload": "persona_strict_boss", "hide": False}
        ]
        return {"version": body["version"], "session": body["session"], "response": {"text": "Создаем новый чат! Кем я буду в этот раз? Скажи голосом или нажми кнопку: Пират, Философ, Механик, Начальник или Обычный ассистент.", "buttons": buttons, "end_session": False}}

    if text_lower in ["мои чаты", "список чатов"]:
        chats = user_data.get("chats", {})
        if not chats: return {"version": body["version"], "session": body["session"], "response": {"text": "У нас пока нет диалогов. Скажите 'Новый чат'.", "end_session": False}}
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

    # 4. ГЛОБАЛЬНАЯ ВЫГРУЗКА
    if "отправь все" in text_lower or "выгрузи все" in text_lower:
        all_text = "Ваш полный архив диалогов:\n\n"
        for c_id, c_info in user_data.get("chats", {}).items():
            all_text += f"=== {c_info['title']} ===\n"
            for m in c_info["messages"]:
                all_text += f"[{m['role']}]: {m['content']}\n"
            all_text += "\n"
        background_tasks.add_task(send_email_via_api, "Алиса: Полный архив чатов", all_text)
        return {"version": body["version"], "session": body["session"], "response": {"text": "Принято! Собираю все ваши чаты и отправляю на почту.", "end_session": False}}

    # 5. ПОИСК ПО ИСТОРИИ
    if "найди" in text_lower and "истори" in text_lower:
        query = text_lower.replace("найди в истории", "").replace("найди", "").strip()
        found = False
        res_text = f"Вот что я нашла по запросу «{query}»: "
        for c_info in user_data.get("chats", {}).values():
            for m in c_info["messages"]:
                if query in m["content"].lower():
                    res_text += f"В чате «{c_info['title']}»: {m['content'][:50]}... "
                    found = True
                    break
        if found: return {"version": body["version"], "session": body["session"], "response": {"text": res_text, "end_session": False}}
        else: return {"version": body["version"], "session": body["session"], "response": {"text": "Ничего не нашла по этому запросу.", "end_session": False}}

    # 6. ОБЫЧНЫЙ ДИАЛОГ
    if text_lower in ["продолжить", "да", "слушаю", "давай"] or payload == "get_answer":
        if session_id in response_cache:
            final = response_cache.pop(session_id)
            active_id = user_data.get("active_chat")
            if active_id in user_data.get("chats", {}):
                user_data["chats"][active_id]["messages"].append({"role": "assistant", "content": final})
                await save_user_data(user_id, user_data)
            return {"version": body["version"], "session": body["session"], "response": {"text": final, "end_session": False}}
        return {"version": body["version"], "session": body["session"], "response": {"text": "Я все еще думаю...", "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}], "end_session": False}}

    # Сохраняем вопрос пользователя
    active_id = user_data.get("active_chat")
    if not active_id or active_id not in user_data.get("chats", {}):
        # Если чата нет, создаем дефолтный (на случай если человек начал сразу говорить, минуя "Новый чат")
        active_id = str(uuid.uuid4())[:6]
        user_data["chats"][active_id] = {"title": "Новый диалог", "persona": "default", "messages": []}
        user_data["active_chat"] = active_id
    
    chat = user_data["chats"][active_id]
    chat["messages"].append({"role": "user", "content": user_text})
    
    if chat["title"] == "Новый диалог" and len(chat["messages"]) == 1:
        background_tasks.add_task(auto_title_chat, user_id, active_id, user_text)
    
    if len(chat["messages"]) > MAX_HISTORY_MESSAGES:
        background_tasks.add_task(summarize_history, user_id, active_id, list(chat["messages"]))
        chat["messages"] = chat["messages"][-MAX_HISTORY_MESSAGES:]
    
    await save_user_data(user_id, user_data)

    task = asyncio.create_task(fetch_deepseek_answer(session_id, user_id, chat.get("persona", "default")))
    
    try:
        await asyncio.wait_for(task, timeout=3.5)
        final = response_cache.pop(session_id)
        
        user_data = await get_user_data(user_id)
        if active_id in user_data["chats"]:
            user_data["chats"][active_id]["messages"].append({"role": "assistant", "content": final})
            await save_user_data(user_id, user_data)
            
        return {"version": body["version"], "session": body["session"], "response": {"text": final, "end_session": False}}
    except asyncio.TimeoutError:
        return {"version": body["version"], "session": body["session"], "response": {"text": random.choice(WAIT_PHRASES), "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}], "end_session": False}}

async def fetch_deepseek_answer(session_id: str, user_id: str, persona_key: str):
    user_data = await get_user_data(user_id)
    active_id = user_data.get("active_chat")
    history = user_data["chats"][active_id]["messages"] if active_id in user_data.get("chats", {}) else []
    
    system_prompt = PERSONAS.get(persona_key, PERSONAS["default"])
    messages = [{"role": "system", "content": system_prompt}] + history

    for attempt in range(3):
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(DEEPSEEK_API_URL, headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                    json={"model": "deepseek-chat", "messages": messages, "max_tokens": 400}, timeout=30.0)
                answer = response.json()["choices"][0]["message"]["content"]
                response_cache[session_id] = answer if answer.strip() else "Не смогла сформулировать ответ."
                return
        except Exception as e:
            print(f"Попытка {attempt+1} не удалась: {e}")
            await asyncio.sleep(1)
            
    response_cache[session_id] = "Связь с нейросетью прервалась. Попробуйте позже."
