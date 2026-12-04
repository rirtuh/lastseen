
import asyncio
import json
import logging
import os
from io import BytesIO
from datetime import datetime, timezone

import qrcode

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, BufferedInputFile

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import (
    SessionPasswordNeededError,
    PasswordHashInvalidError,
    UserNotParticipantError,
    FloodWaitError
)
from telethon.tl.types import (
    UserStatusOnline,
    UserStatusOffline,
    UserStatusRecently,
    UserStatusLastWeek,
    UserStatusLastMonth
)

import firebase_admin
from firebase_admin import credentials, db
from cryptography.fernet import Fernet, InvalidToken


# ==========================================
# CONFIGURATION
# ==========================================

def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


API_ID = int(required_env("API_ID"))
API_HASH = required_env("API_HASH")
BOT_TOKEN = required_env("BOT_TOKEN")
GROUP_ID = int(required_env("GROUP_ID"))
FERNET_KEY = required_env("FERNET_KEY")
FIREBASE_CREDENTIALS = json.loads(
    required_env("FIREBASE_CREDENTIALS_JSON")
)
DATABASE_URL = required_env("DATABASE_URL")
# ==========================================
# LOGGING
# ==========================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)


# ==========================================
# FIREBASE INITIALIZATION
# ==========================================

if not FERNET_KEY or FERNET_KEY == "YOUR_NEW_FERNET_KEY":
    raise RuntimeError("Set a new FERNET_KEY first.")

fernet = Fernet(FERNET_KEY.encode())

if not firebase_admin._apps:
    cred = credentials.Certificate(FIREBASE_CREDENTIALS)

    firebase_admin.initialize_app(
        cred,
        {
            "databaseURL": DATABASE_URL
        }
    )

SESSION_REF = db.reference("telegram_session")


# ==========================================
# INITIALIZATION
# ==========================================

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

client = None

login_states = {}
login_tasks = {}

active_login_user = None
MAX_QR_ATTEMPTS = 5


# ==========================================
# HELPERS
# ==========================================

def is_group(message: Message) -> bool:
    return message.chat.id == GROUP_ID


def clear_login(user_id: int):
    global active_login_user

    login_states.pop(user_id, None)
    login_tasks.pop(user_id, None)

    if active_login_user == user_id:
        active_login_user = None


async def safe_disconnect(telegram_client):
    if telegram_client:
        try:
            if telegram_client.is_connected():
                await telegram_client.disconnect()
        except Exception:
            logging.exception("Client disconnect failed.")


async def disconnect_login(user_id: int):
    state = login_states.get(user_id)

    if state:
        login_client = state.get("client")
        await safe_disconnect(login_client)

    clear_login(user_id)


def make_qr_image(url: str) -> BufferedInputFile:
    qr_image = qrcode.make(url)

    buffer = BytesIO()
    qr_image.save(buffer, format="PNG")
    buffer.seek(0)

    return BufferedInputFile(
        buffer.getvalue(),
        filename="telegram_login_qr.png"
    )


def get_last_seen(status) -> str:

    if isinstance(status, UserStatusOnline):
        return "Online"

    if isinstance(status, UserStatusOffline):
        last_seen = status.was_online

        if last_seen.tzinfo is None:
            last_seen = last_seen.replace(
                tzinfo=timezone.utc
            )

        return (
            "Last seen: "
            + last_seen.astimezone().strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        )

    if isinstance(status, UserStatusRecently):
        return "Last seen recently"

    if isinstance(status, UserStatusLastWeek):
        return "Last seen within a week"

    if isinstance(status, UserStatusLastMonth):
        return "Last seen within a month"

    return "Last seen information unavailable"


# ==========================================
# FIREBASE SESSION MANAGEMENT
# ==========================================

async def save_telegram_session(telegram_client) -> bool:

    try:
        if not await telegram_client.is_user_authorized():
            logging.warning(
                "Cannot save unauthorized Telegram session."
            )
            return False

        me = await telegram_client.get_me()

        session_string = telegram_client.session.save()

        encrypted_session = fernet.encrypt(
            session_string.encode()
        ).decode()

        SESSION_REF.set({
            "encrypted_session": encrypted_session,
            "account_id": me.id,
            "username": me.username,
            "updated_at": datetime.now(
                timezone.utc
            ).isoformat()
        })

        logging.info(
            "Telegram session saved to Firebase."
        )

        return True

    except Exception:
        logging.exception(
            "Failed to save Telegram session."
        )
        return False


async def restore_telegram_session() -> bool:

    global client

    restored_client = None

    try:
        data = SESSION_REF.get()

        if not data:
            logging.info(
                "No saved Telegram session found."
            )
            return False

        encrypted_session = data.get(
            "encrypted_session"
        )

        if not encrypted_session:
            logging.info(
                "Firebase session data is empty."
            )
            return False

        session_string = fernet.decrypt(
            encrypted_session.encode()
        ).decode()

        restored_client = TelegramClient(
            StringSession(session_string),
            API_ID,
            API_HASH
        )

        await restored_client.connect()

        if not await restored_client.is_user_authorized():

            logging.warning(
                "Saved Telegram session is not authorized."
            )

            await safe_disconnect(restored_client)
            return False

        me = await restored_client.get_me()

        client = restored_client

        logging.info(
            "Telegram session restored successfully. "
            "Account ID: %s",
            me.id
        )

        return True

    except InvalidToken:

        logging.error(
            "Session decryption failed. "
            "Check the Fernet key."
        )

        await safe_disconnect(restored_client)
        return False

    except Exception:

        logging.exception(
            "Failed to restore Telegram session."
        )

        await safe_disconnect(restored_client)
        return False


# ==========================================
# START
# ==========================================

@dp.message(Command("help"))
@dp.message(Command("start"))
async def start_handler(message: Message):

    if message.chat.type == "private":

        await message.answer(
            "Telegram Login Bot\n\n"
            "Login prosesi üçün şəxsi çatda /login yaz."
        )
        return

    if not is_group(message):
        return

    await message.answer(
        "Bot aktivdir.\n\n"
        "/login - QR login\n"
        "/status - Login statusu\n"
        "/myid - Qrup ID-si\n"
        "/check @username - Last seen\n"
        "/check prof @username - Profile photos"
    )


# ==========================================
# GROUP ID
# ==========================================

@dp.message(Command("myid"))
async def myid_handler(message: Message):

    if not is_group(message):
        return

    await message.answer(
        f"Group ID: {message.chat.id}"
    )


# ==========================================
# QR LOGIN
# ==========================================

async def qr_login_flow(user_id: int):

    global client

    login_client = TelegramClient(
        StringSession(),
        API_ID,
        API_HASH
    )

    login_states[user_id] = {
        "step": "qr",
        "client": login_client
    }

    try:

        await login_client.connect()

        if await login_client.is_user_authorized():

            me = await login_client.get_me()

            client = login_client

            await save_telegram_session(login_client)

            clear_login(user_id)

            await bot.send_message(
                user_id,
                f"Telegram hesabında artıq login olunub.\n"
                f"Account: {me.first_name}"
            )
            return

        qr = await login_client.qr_login()

        for attempt in range(MAX_QR_ATTEMPTS):

            if user_id not in login_states:
                return

            photo = make_qr_image(qr.url)

            await bot.send_photo(
                chat_id=user_id,
                photo=photo,
                caption=(
                    "Telegram QR Login\n\n"
                    "1. Telegram tətbiqini aç.\n"
                    "2. Settings > Devices bölməsinə keç.\n"
                    "3. Link Desktop Device seç.\n"
                    "4. QR kodu skan et.\n\n"
                    "Vaxt bitdikdə yeni QR göndəriləcək."
                )
            )

            try:

                await qr.wait()
                break

            except SessionPasswordNeededError:

                login_states[user_id]["step"] = "password"

                await bot.send_message(
                    user_id,
                    "QR təsdiqləndi.\n"
                    "Telegram 2FA şifrəsini daxil et."
                )

                return

            except asyncio.TimeoutError:

                logging.info(
                    "QR expired for user %s. Refreshing.",
                    user_id
                )

                if user_id not in login_states:
                    return

                if attempt + 1 >= MAX_QR_ATTEMPTS:
                    await bot.send_message(
                        user_id,
                        "QR kodun vaxtı bitdi. Yenidən /login cəhd et."
                    )
                    await safe_disconnect(login_client)
                    clear_login(user_id)
                    return

                await qr.recreate()

                continue

        if user_id not in login_states:
            return

        try:

            me = await login_client.get_me()

        except SessionPasswordNeededError:

            login_states[user_id]["step"] = "password"

            await bot.send_message(
                user_id,
                "QR təsdiqləndi.\n"
                "Telegram 2FA şifrəsini daxil et."
            )

            return

        client = login_client

        saved = await save_telegram_session(
            login_client
        )

        clear_login(user_id)

        await bot.send_message(
            user_id,
            f"Login uğurludur.\n"
            f"Account: {me.first_name}\n"
            f"Firebase: {'Saved' if saved else 'Save failed'}"
        )

        logging.info(
            "QR login successful."
        )

    except asyncio.CancelledError:

        logging.info(
            "QR login cancelled for user %s",
            user_id
        )

        await safe_disconnect(login_client)
        raise

    except FloodWaitError as error:

        await bot.send_message(
            user_id,
            f"Telegram FloodWait: "
            f"{error.seconds} saniyə gözləməlisən."
        )

        await safe_disconnect(login_client)
        clear_login(user_id)

    except Exception:

        logging.exception(
            "QR login failed."
        )

        await safe_disconnect(login_client)
        clear_login(user_id)

        await bot.send_message(
            user_id,
            "QR login zamanı xəta baş verdi. "
            "Log faylını yoxla."
        )


# ==========================================
# LOGIN COMMAND
# ==========================================

@dp.message(Command("login"))
async def login_handler(message: Message):

    global active_login_user

    if message.chat.type == "private":
        user_id = message.from_user.id
    elif is_group(message):
        user_id = message.from_user.id
    else:
        return

    if client is not None:

        try:
            if await client.is_user_authorized():

                await message.answer(
                    "Telegram hesabı artıq login olunub."
                )
                return

        except Exception:
            logging.exception(
                "Existing client check failed."
            )

    if active_login_user is not None:

        await message.answer(
            "Hazırda başqa login prosesi davam edir."
        )
        return

    active_login_user = user_id

    try:
        if message.chat.type == "private":
            await message.answer(
                "QR login prosesi başladılır..."
            )
        else:
            try:
                await bot.send_message(
                    user_id,
                    "QR login prosesi başladılır..."
                )
            except Exception:
                clear_login(user_id)
                await message.answer(
                    "Botla şəxsi çat aç və /start yaz. "
                    "Sonra yenidən /login istifadə et."
                )
                return

            await message.answer(
                "QR kod şəxsi çatına göndəriləcək."
            )
    except Exception:
        if active_login_user == user_id:
            clear_login(user_id)
        raise

    if active_login_user != user_id:
        return

    task = asyncio.create_task(
        qr_login_flow(user_id)
    )

    login_tasks[user_id] = task


# ==========================================
# CANCEL
# ==========================================

@dp.message(Command("cancel"))
async def cancel_handler(message: Message):

    if message.chat.type != "private":
        return

    user_id = message.from_user.id

    if user_id not in login_states and active_login_user != user_id:

        await message.answer(
            "Aktiv login prosesi yoxdur."
        )
        return

    task = login_tasks.get(user_id)

    if task and task is not asyncio.current_task() and not task.done():
        task.cancel()
        await asyncio.gather(
            task,
            return_exceptions=True
        )

    await disconnect_login(user_id)

    await message.answer(
        "Login prosesi ləğv edildi."
    )


# ==========================================
# 2FA PASSWORD
# ==========================================

@dp.message(
    F.chat.type == "private",
    F.text
)
async def private_message_handler(message: Message):

    global client

    user_id = message.from_user.id
    password = message.text.strip()

    if password.startswith("/"):
        return

    state = login_states.get(user_id)

    if not state:

        await message.answer(
            "Aktiv login prosesi yoxdur. "
            "Şəxsi çatda /login yaz."
        )
        return

    if state["step"] != "password":

        await message.answer(
            "QR kodu Telegram tətbiqində skan et. "
            "Login tamamlanmasını gözlə."
        )
        return

    login_client = state["client"]
    login_task = asyncio.current_task()

    if login_task is not None:
        login_tasks[user_id] = login_task

    try:

        await login_client.sign_in(
            password=password
        )

        me = await login_client.get_me()

        client = login_client

        saved = await save_telegram_session(
            login_client
        )

        clear_login(user_id)

        await message.answer(
            f"Login uğurludur.\n"
            f"Account: {me.first_name}\n"
            f"Firebase: {'Saved' if saved else 'Save failed'}"
        )

        logging.info(
            "2FA login successful."
        )

    except PasswordHashInvalidError:

        await message.answer(
            "2FA şifrəsi yanlışdır. Yenidən yoxla."
        )

    except Exception:

        logging.exception(
            "2FA login failed."
        )

        await message.answer(
            "2FA login zamanı xəta baş verdi."
        )

    finally:
        if login_tasks.get(user_id) is login_task:
            login_tasks.pop(user_id, None)


# ==========================================
# STATUS
# ==========================================

@dp.message(Command("status"))
async def status_handler(message: Message):

    if not is_group(message):
        return

    if client is not None:

        try:

            if await client.is_user_authorized():

                me = await client.get_me()

                await message.answer(
                    f"Status: Logged in\n"
                    f"Account: {me.first_name}"
                )

                return

        except Exception:

            logging.exception(
                "Status check failed."
            )

    await message.answer(
        "Status: Not logged in"
    )


# ==========================================
# CHECK LAST SEEN / PROFILE
# ==========================================

@dp.message(Command("check"))
async def check_handler(message: Message):

    if not is_group(message):
        return

    if client is None:

        await message.answer(
            "Əvvəlcə /login ilə hesabına daxil ol."
        )
        return

    try:

        if not await client.is_user_authorized():

            await message.answer(
                "Telegram session etibarsızdır. "
                "Yenidən /login et."
            )
            return

    except Exception:

        logging.exception(
            "Telegram authorization check failed."
        )

        await message.answer(
            "Telegram bağlantısını yoxlamaq mümkün olmadı."
        )
        return

    args = (message.text or "").split()

    if len(args) < 2:

        await message.answer(
            "İstifadə:\n"
            "/check @username\n"
            "/check prof @username"
        )
        return

    profile_mode = False

    if args[1].lower() == "prof":

        profile_mode = True

        if len(args) < 3:

            await message.answer(
                "İstifadə: /check prof @username"
            )
            return

        username = args[2]

    else:

        username = args[1]

    username = username.lstrip("@")

    try:

        entity = await client.get_entity(username)

        if profile_mode:

            photos = await client.get_profile_photos(
                entity,
                limit=10
            )

            if not photos:

                await message.answer(
                    "Profil şəkli tapılmadı."
                )
                return

            await message.answer(
                f"Profile photos: {len(photos)}"
            )

            for photo in photos:

                image_bytes = await client.download_media(
                    photo,
                    file=bytes
                )

                if image_bytes:

                    await message.answer_photo(
                        BufferedInputFile(
                            image_bytes,
                            filename="profile.jpg"
                        )
                    )

            return

        status = get_last_seen(
            entity.status
        )

        await message.answer(
            f"User: @{username}\n"
            f"Name: {entity.first_name or 'Unknown'}\n"
            f"Status: {status}"
        )

    except Exception:

        logging.exception(
            "User check failed."
        )

        await message.answer(
            "İstifadəçi yoxlanarkən xəta baş verdi. "
            "Username və hesabın giriş icazələrini yoxla."
        )


# ==========================================
# MAIN
# ==========================================

async def main():

    global client

    try:

        # Restore saved Telegram session before polling.
        restored = await restore_telegram_session()

        if restored:

            logging.info(
                "Automatic Telegram login successful."
            )

        else:

            logging.info(
                "No active saved session. /login is required."
            )

        me = await bot.get_me()

        logging.info(
            "Bot started: @%s",
            me.username
        )

        await dp.start_polling(bot)

    finally:

        for task in list(login_tasks.values()):

            if not task.done():
                task.cancel()

        if login_tasks:

            await asyncio.gather(
                *login_tasks.values(),
                return_exceptions=True
            )

        for state in list(login_states.values()):

            login_client = state.get("client")

            await safe_disconnect(login_client)

        if client is not None:

            await safe_disconnect(client)

            client = None

        await bot.session.close()


if __name__ == "__main__":

    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        logging.info("Bot stopped by user.")
