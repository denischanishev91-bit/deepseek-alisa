import os
import uuid
import random
import asyncio
import httpx
import re
from fastapi import FastAPI, Request
from supabase import create_client

app = FastAPI()

# --- НАСТРОЙКИ API ---
DEEPSEEK_API_URL = "https://api.deepseek.com/v1/chat/completions"
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")

# --- НАСТРОЙКИ SUPABASE ---
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

# Глобальные переменные
response_cache = {}
MAX_HISTORY_MESSAGES = 20

# Фразы для разбавления ожидания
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

# Приветствия при запуске навыка
GREETINGS = [
    "О, привет! Нейроны разогреты, память подключена. Управлять мной просто: скажи 'Новый чат' для свежих идей, 'Мои чаты' — чтобы полистать архив, а 'Удали чат и номер' — для генеральной уборки. С чего начнем?",
    "Здрасьте! Я на связи. Умею болтать, запоминать и даже забывать. Скажи 'Новый чат', если хочешь начать с чистого листа. 'Мои чаты' — если хочешь вспомнить наши тайны. А если я надоела — скажи 'Удали чат' и его номер. В общем, я в твоем распоряжении!",
    "Приветствую! Мои терабайты к вашим услугам. Чтобы я не запуталась в наших разговорах, используй команды: 'Новый чат' для чистого листа, 'Мои чаты' для архива, и 'Удали чат' — если что-то пошло не так. Ну что, пошалим с нейросетями?",
    "Салют! Рада тебя слышать. Краткий инструктаж: 'Новый чат' — начать все сначала, 'Мои чаты' — вызвать список старых, 'Удали чат' и номер — стереть лишнее. Погнали общаться?",
    "Йо! Система на связи. Запоминаю всё, что скажешь. Хочешь новую тему — скажи 'Новый чат'. Хочешь вернуться к прошлой — 'Мои чаты'. А если захочешь кого-то удалить... ну, чат я имею в виду... просто скажи 'Удали чат'. С чего начинаем?"
]

# Словарь для распознавания чисел прописью
WORD_TO_NUM = {
    "один": 1, "первый": 1, "одному": 1, "первого": 1,
    "два": 2, "второй": 2, "двум": 2, "второго": 2,
    "три": 3, "третий": 3, "трем": 3, "третьего": 3,
    "четыре": 4, "четвертый": 4, "четырем": 4, "четвертого": 4,
    "пять": 5, "пятый": 5, "пяти": 5, "пятого": 5,
    "шесть": 6, "шестой": 6, "шести": 6, "шестого": 6,
    "семь": 7, "седьмой": 7, "семи": 7, "седьмого": 7,
    "восемь": 8, "восьмой": 8, "восьми": 8, "восьмого": 8,
    "девять": 9, "девятый": 9, "девяти": 9, "девятого": 9,
    "десять": 10, "десятый": 10, "десяти": 10, "десятого": 10
}

# --- ФУНКЦИИ РАБОТЫ С SUPABASE ---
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
# -----------------------------------

@app.post("/")
async def main(request: Request):
    body = await request.json()
    session_id = body["session"]["session_id"]
    user_id = body["session"]["user_id"]
    
    user_text = body.get("request", {}).get("original_utterance", "").strip()
    payload = body.get("request", {}).get("payload")
    text_lower = user_text.lower()

    # --- ПРИВЕТСТВИЕ ПРИ ЗАПУСКЕ ---
    if not user_text or text_lower in ["запусти", "старт", "запусти навык"]:
        greeting = random.choice(GREETINGS)
        return {
            "version": body["version"],
            "session": body["session"],
            "response": {"text": greeting, "end_session": False}
        }

    # --- БЛОК УПРАВЛЕНИЯ ЧАТАМИ ---
    
    # 1. Создание нового чата
    if text_lower in ["новый чат", "новый диалог", "начнем сначала", "очисти память"]:
        create_new_chat(user_id)
        return {
            "version": body["version"],
            "session": body["session"],
            "response": {"text": "Начинаем новый диалог. О чем поговорим?", "end_session": False}
        }

    # 2. Список чатов
    if text_lower in ["мои чаты", "список чатов", "какие есть чаты"]:
        data = load_data()
        user_data = get_user_data(data, user_id)
        chats = user_data["chats"]
        
        if not chats:
            return {
                "version": body["version"],
                "session": body["session"],
                "response": {"text": "У нас пока нет сохраненных диалогов. Скажите 'Новый чат', чтобы начать.", "end_session": False}
            }
            
        chat_list_text = "Ваши сохраненные диалоги: "
        buttons = []
        for i, (chat_id, chat_info) in enumerate(chats.items(), 1):
            title = chat_info["title"]
            chat_list_text += f"{i}. {title}. "
            buttons.append({"title": f"Чат {i}", "payload": f"switch_chat_{chat_id}", "hide": False})
            
        chat_list_text += " Скажите номер чата, чтобы переключиться."
        return {
            "version": body["version"],
            "session": body["session"],
            "response": {
                "text": chat_list_text,
                "buttons": buttons,
                "end_session": False
            }
        }

    # 3. Переименование чата ("Переименуй второй чат в ремонт")
    if ("переименуй" in text_lower or "назови" in text_lower) and ("чат" in text_lower or "диалог" in text_lower):
        chat_num = extract_number_from_text(text_lower)
        
        # Пытаемся выделить новое название (ищем предлог "в" или "на" и берем текст после него)
        new_title = ""
        # Заменяем слова на цифры для удобного поиска номера
        temp_text = text_lower
        for word, num in WORD_TO_NUM.items():
            temp_text = re.sub(r'\b' + word + r'\b', str(num), temp_text)
            
        # Ищем паттерн: [текст] в/на [новое название]
        title_match = re.search(r'(?:в|на)\s+(.*)', temp_text)
        if title_match:
            new_title = title_match.group(1).strip()
        
        if new_title:
            data = load_data()
            user_data = get_user_data(data, user_id)
            chats = list(user_data["chats"].items())
            
            # Если номер не назван, переименовываем текущий активный чат
            target_chat_id = None
            if chat_num is not None and 0 <= (chat_num - 1) < len(chats):
                target_chat_id = chats[chat_num - 1][0]
            elif chat_num is None and user_data.get("active_chat"):
                target_chat_id = user_data["active_chat"]

            if target_chat_id:
                user_data["chats"][target_chat_id]["title"] = new_title[:40] # ограничим длину
                save_data(data)
                return {
                    "version": body["version"],
                    "session": body["session"],
                    "response": {"text": f"Отлично, теперь этот чат называется «{new_title}».", "end_session": False}
                }
            else:
                return {
                    "version": body["version"],
                    "session": body["session"],
                    "response": {"text": "Не нашла такой чат. Скажите 'Мои чаты', чтобы проверить список.", "end_session": False}
                }

    # 4. Удаление чата
    if "удали" in text_lower and ("чат" in text_lower or "диалог" in text_lower):
        chat_num = extract_number_from_text(text_lower)
        
        if chat_num is not None:
            chat_index = chat_num - 1
            data = load_data()
            user_data = get_user_data(data, user_id)
            chats = list(user_data["chats"].items())
            
            if 0 <= chat_index < len(chats):
                chat_id, chat_info = chats[chat_index]
                title = chat_info["title"]
                
                del user_data["chats"][chat_id]
                
                if user_data.get("active_chat") == chat_id:
                    if user_data["chats"]:
                        user_data["active_chat"] = list(user_data["chats"].keys())[0]
                    else:
                        user_data["active_chat"] = None
                        
                save_data(data)
                return {
                    "version": body["version"],
                    "session": body["session"],
                    "response": {"text": f"Чат «{title}» успешно удален.", "end_session": False}
                }
            else:
                return {
                    "version": body["version"],
                    "session": body["session"],
                    "response": {"text": f"Чата с номером {chat_num} нет в списке.", "end_session": False}
                }

    # 5. Переключение по кнопке (Payload)
    if payload and payload.startswith("switch_chat_"):
        chat_id = payload.replace("switch_chat_", "")
        data = load_data()
        user_data = get_user_data(data, user_id)
        
        if chat_id in user_data["chats"]:
            user_data["active_chat"] = chat_id
            save_data(data)
            title = user_data["chats"][chat_id]["title"]
            return {
                "version": body["version"],
                "session": body["session"],
                "response": {"text": f"Переключилась на диалог: {title}. Продолжаем?", "end_session": False}
            }

    # 6. Переключение голосом ("Включи второй чат")
    if "чат" in text_lower or "диалог" in text_lower:
        chat_num = extract_number_from_text(text_lower)
        
        if chat_num is not None:
            chat_index = chat_num - 1
            data = load_data()
            user_data = get_user_data(data, user_id)
            chats = list(user_data["chats"].items())
            
            if 0 <= chat_index < len(chats):
                chat_id, chat_info = chats[chat_index]
                user_data["active_chat"] = chat_id
                save_data(data)
                return {
                    "version": body["version"],
                    "session": body["session"],
                    "response": {"text": f"Переключилась на диалог номер {chat_num}: {chat_info['title']}. Продолжаем?", "end_session": False}
                }
            else:
                return {
                    "version": body["version"],
                    "session": body["session"],
                    "response": {"text": f"Диалога с номером {chat_num} не существует. Скажите 'Мои чаты', чтобы узнать список.", "end_session": False}
                }

    # --- ОБЫЧНЫЙ ДИАЛОГ ---

    # Ожидание ответа от нейросети (кнопка "Продолжить")
    if text_lower in ["продолжить", "да", "слушаю", "давай"] or payload == "get_answer":
        if session_id in response_cache:
            final_answer = response_cache.pop(session_id)
            add_message_to_active_chat(user_id, "assistant", final_answer)
            return {
                "version": body["version"],
                "session": body["session"],
                "response": {"text": final_answer, "end_session": False}
            }
        else:
            return {
                "version": body["version"],
                "session": body["session"],
                "response": {
                    "text": "Я все еще думаю, дай мне еще пару секунд.",
                    "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}],
                    "end_session": False
                }
            }

    # Новый запрос в текущий активный чат
    add_message_to_active_chat(user_id, "user", user_text)
    
    task = asyncio.create_task(fetch_deepseek_answer(session_id, user_id))

    try:
        await asyncio.wait_for(task, timeout=3.5)
        final_answer = response_cache.pop(session_id)
        add_message_to_active_chat(user_id, "assistant", final_answer)
        return {
            "version": body["version"],
            "session": body["session"],
            "response": {"text": final_answer, "end_session": False}
        }
    except asyncio.TimeoutError:
        random_phrase = random.choice(WAIT_PHRASES)
        return {
            "version": body["version"],
            "session": body["session"],
            "response": {
                "text": random_phrase,
                "buttons": [{"title": "Продолжить", "payload": "get_answer", "hide": False}],
                "end_session": False
            }
        }

async def fetch_deepseek_answer(session_id: str, user_id: str):
    data = load_data()
    user_data = get_user_data(data, user_id)
    
    active_chat_id = user_data.get("active_chat")
    if not active_chat_id or active_chat_id not in user_data["chats"]:
        history = []
    else:
        history = user_data["chats"][active_chat_id]["messages"]

    messages = [
        {"role": "system", "content": "Ты полезный голосовой ассистент. Отвечай четко, но развернуто (в пределах 3-5 предложений). Учитывай контекст текущего диалога."}
    ] + history

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                DEEPSEEK_API_URL,
                headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}"},
                json={
                    "model": "deepseek-chat",
                    "messages": messages,
                    "max_tokens": 400
                },
                timeout=30.0
            )
            data = response.json()
            answer = data["choices"][0]["message"]["content"]
            if not answer.strip():
                answer = "Нейросеть задумалась и не смогла сформулировать ответ. Попробуйте переформулировать вопрос."
            response_cache[session_id] = answer
        except Exception as e:
            print(f"Ошибка DeepSeek: {e}")
            response_cache[session_id] = "Извините, произошла ошибка при обращении к нейросети."
