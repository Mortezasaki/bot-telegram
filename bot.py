# bot.py
import os
import asyncio
import logging
from pathlib import Path
from typing import Dict, List, Any, Optional
from contextlib import asynccontextmanager

from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
import PyPDF2
import docx
import aiohttp
from dotenv import load_dotenv

# بارگذاری متغیرهای محیطی
load_dotenv()

# ---------- تنظیمات اولیه ----------
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

# اعتبارسنجی متغیرهای محیطی
if not TELEGRAM_TOKEN or not OPENROUTER_API_KEY:
    raise ValueError("لطفاً متغیرهای محیطی TELEGRAM_TOKEN و OPENROUTER_API_KEY را تنظیم کنید.")

# تنظیمات لاگ
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# ---------- مسیرهای فایل ----------
DOWNLOAD_DIR = Path("downloads")
DOWNLOAD_DIR.mkdir(exist_ok=True)

# ---------- مدیریت حافظه ----------
class ConversationManager:
    """مدیریت حافظه مکالمه برای هر کاربر"""
    
    def __init__(self, max_history: int = 10, max_document_length: int = 4000):
        self.conversations: Dict[int, List[Dict[str, str]]] = {}
        self.documents: Dict[int, str] = {}
        self.max_history = max_history
        self.max_document_length = max_document_length
    
    def add_message(self, chat_id: int, role: str, content: str) -> None:
        if chat_id not in self.conversations:
            self.conversations[chat_id] = []
        
        self.conversations[chat_id].append({"role": role, "content": content})
        
        # حفظ اندازه تاریخچه
        if len(self.conversations[chat_id]) > self.max_history:
            self.conversations[chat_id] = self.conversations[chat_id][-self.max_history:]
    
    def add_document_text(self, chat_id: int, text: str) -> None:
        if chat_id not in self.documents:
            self.documents[chat_id] = ""
        
        self.documents[chat_id] += "\n\n" + text
        
        # محدود کردن حجم متن اسناد
        if len(self.documents[chat_id]) > self.max_document_length:
            self.documents[chat_id] = self.documents[chat_id][-self.max_document_length:]
    
    def get_conversation_context(self, chat_id: int) -> List[Dict[str, str]]:
        messages = []
        
        # پیام سیستم با محتوای اسناد
        system_content = "شما یک دستیار هوشمند فارسی هستید که به سوالات کاربران بر اساس اسناد آپلود شده پاسخ می‌دهید."
        if chat_id in self.documents and self.documents[chat_id].strip():
            system_content += f"\n\nمحتوای اسناد:\n{self.documents[chat_id]}"
        
        messages.append({"role": "system", "content": system_content})
        
        # اضافه کردن تاریخچه مکالمه
        if chat_id in self.conversations:
            messages.extend(self.conversations[chat_id][-6:])  # آخرین ۶ پیام
        
        return messages
    
    def clear_conversation(self, chat_id: int) -> None:
        """پاک کردن تاریخچه مکالمه یک کاربر"""
        if chat_id in self.conversations:
            del self.conversations[chat_id]
        if chat_id in self.documents:
            del self.documents[chat_id]

# نمونه مدیر مکالمه
conv_manager = ConversationManager()

# ---------- توابع کمکی ----------
def read_pdf(file_path: Path) -> str:
    """استخراج متن از فایل PDF"""
    try:
        with open(file_path, "rb") as f:
            reader = PyPDF2.PdfReader(f)
            text = ""
            for page in reader.pages:
                page_text = page.extract_text()
                if page_text:
                    text += page_text + "\n"
            return text.strip()
    except Exception as e:
        logger.error(f"خطا در خواندن فایل PDF {file_path}: {e}")
        raise

def read_docx(file_path: Path) -> str:
    """استخراج متن از فایل Word"""
    try:
        doc = docx.Document(file_path)
        text = "\n".join(paragraph.text for paragraph in doc.paragraphs if paragraph.text.strip())
        return text.strip()
    except Exception as e:
        logger.error(f"خطا در خواندن فایل DOCX {file_path}: {e}")
        raise

async def call_openrouter(messages: List[Dict[str, str]], max_retries: int = 3) -> str:
    """فراخوانی API OpenRouter با قابلیت تکرار در صورت خطا"""
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/yourusername/telegram-ai-bot",
        "X-Title": "Telegram AI Bot"
    }
    
    data = {
        "model": "openai/gpt-3.5-turbo",
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": 1000
    }
    
    for attempt in range(max_retries):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                async with session.post(OPENROUTER_API_URL, headers=headers, json=data) as response:
                    if response.status == 200:
                        result = await response.json()
                        return result["choices"][0]["message"]["content"].strip()
                    else:
                        error_text = await response.text()
                        logger.warning(f"خطای API OpenRouter (تلاش {attempt + 1}): {error_text}")
                        
        except asyncio.TimeoutError:
            logger.warning(f"Timeout در تماس با OpenRouter (تلاش {attempt + 1})")
        except Exception as e:
            logger.error(f"خطای غیرمنتظره در تماس با OpenRouter (تلاش {attempt + 1}): {e}")
        
        if attempt < max_retries - 1:
            await asyncio.sleep(2 ** attempt)  # انتظار تصاعدی
    
    return "⚠️ متأسفانه در حال حاضر امکان پاسخگویی وجود ندارد. لطفاً کمی بعد تلاش کنید."

# ---------- هندلرهای ربات ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """هندلر دستور /start"""
    welcome_text = (
        "سلام! 👋 من ربات هوش مصنوعی شما هستم.\n\n"
        "می‌توانید:\n"
        "• فایل‌های PDF یا Word را برای من ارسال کنید\n"
        "• سپس سوالات خود را درباره محتوای فایل‌ها بپرسید\n"
        "• یا به صورت معمول با من چت کنید\n\n"
        "از دستور /help برای راهنمایی بیشتر استفاده کنید."
    )
    await update.message.reply_text(welcome_text)

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """هندلر دستور /help"""
    help_text = (
        "📖 راهنمای استفاده از ربات:\n\n"
        "• ارسال فایل: فایل PDF یا Word خود را ارسال کنید\n"
        "• پرسش سوال: پس از ارسال فایل، سوالات خود را بپرسید\n"
        "• مدیریت حافظه: از /clear برای پاک کردن تاریخچه مکالمه استفاده کنید\n"
        "• وضعیت: از /status برای مشاهده وضعیت جلسه استفاده کنید\n\n"
        "حداکثر حجم فایل: ۲۰ مگابایت\n"
        "فرمت‌های پشتیبانی شده: PDF, DOCX"
    )
    await update.message.reply_text(help_text)

async def clear_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """هندلر دستور /clear برای پاک کردن حافظه"""
    chat_id = update.effective_chat.id
    conv_manager.clear_conversation(chat_id)
    await update.message.reply_text("🧹 تاریخچه مکالمه شما پاک شد.")

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """هندلر دستور /status برای نمایش وضعیت"""
    chat_id = update.effective_chat.id
    message_count = len(conv_manager.conversations.get(chat_id, []))
    has_documents = chat_id in conv_manager.documents and bool(conv_manager.documents[chat_id].strip())
    
    status_text = (
        "📊 وضعیت جلسه فعلی:\n"
        f"• تعداد پیام‌ها: {message_count}\n"
        f"• اسناد ذخیره شده: {'✅' if has_documents else '❌'}\n"
        f"• حافظه فعال: {len(conv_manager.conversations)} کاربر"
    )
    await update.message.reply_text(status_text)

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """پردازش فایل‌های ارسالی"""
    chat_id = update.effective_chat.id
    document = update.message.document
    file_name = document.file_name or "file"
    file_extension = Path(file_name).suffix.lower()
    
    # بررسی فرمت فایل
    if file_extension not in ['.pdf', '.docx']:
        await update.message.reply_text("❌ فقط فایل‌های PDF و Word پشتیبانی می‌شوند.")
        return
    
    # بررسی حجم فایل (حداکثر ۲۰ مگابایت)
    if document.file_size > 20 * 1024 * 1024:
        await update.message.reply_text("❌ حجم فایل نباید بیشتر از ۲۰ مگابایت باشد.")
        return
    
    try:
        # دانلود فایل
        local_path = DOWNLOAD_DIR / f"{chat_id}_{file_name}"
        file_obj = await document.get_file()
        await file_obj.download_to_drive(local_path)
        
        # استخراج متن
        if file_extension == '.pdf':
            text = read_pdf(local_path)
        else:  # .docx
            text = read_docx(local_path)
        
        if not text.strip():
            await update.message.reply_text("❌ هیچ متنی از فایل استخراج نشد.")
            return
        
        # ذخیره متن استخراج شده
        conv_manager.add_document_text(chat_id, f"فایل: {file_name}\n{text}")
        
        # پاسخ به کاربر
        char_count = len(text)
        await update.message.reply_text(
            f"✅ فایل «{file_name}» ذخیره شد.\n"
            f"📝 {char_count} کاراکتر متن استخراج شد.\n"
            "حالا می‌توانید سوالات خود را بپرسید."
        )
        
    except Exception as e:
        logger.error(f"خطا در پردازش فایل: {e}")
        await update.message.reply_text("❌ خطا در پردازش فایل. لطفاً دوباره تلاش کنید.")
    finally:
        # پاکسازی فایل موقت
        if 'local_path' in locals():
            try:
                local_path.unlink(missing_ok=True)
            except Exception as e:
                logger.warning(f"خطا در حذف فایل موقت: {e}")

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """پردازش پیام‌های متنی"""
    chat_id = update.effective_chat.id
    user_text = update.message.text
    
    # نشانگر تایپ
    await update.message.chat.send_action(action="typing")
    
    try:
        # افزودن پیام کاربر به تاریخچه
        conv_manager.add_message(chat_id, "user", user_text)
        
        # آماده‌سازی context برای OpenRouter
        messages = conv_manager.get_conversation_context(chat_id)
        
        # فراخوانی OpenRouter
        reply = await call_openrouter(messages)
        
        # ذخیره پاسخ و ارسال به کاربر
        conv_manager.add_message(chat_id, "assistant", reply)
        await update.message.reply_text(reply)
        
    except Exception as e:
        logger.error(f"خطا در پردازش پیام: {e}")
        await update.message.reply_text("❌ خطا در پردازش درخواست. لطفاً دوباره تلاش کنید.")

async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """مدیریت خطاهای ربات"""
    logger.error(f"خطا در پردازش به روزرسانی: {context.error}", exc_info=context.error)
    
    if update and update.effective_message:
        await update.effective_message.reply_text(
            "⚠️ خطای داخلی رخ داده است. لطفاً کمی بعد تلاش کنید."
        )

# ---------- تابع اصلی ----------
def main() -> None:
    """تابع اصلی برای اجرای ربات"""
    try:
        # ساخت اپلیکیشن
        application = Application.builder().token(TELEGRAM_TOKEN).build()
        
        # افزودن هندلرها
        application.add_handler(CommandHandler("start", start))
        application.add_handler(CommandHandler("help", help_command))
        application.add_handler(CommandHandler("clear", clear_command))
        application.add_handler(CommandHandler("status", status_command))
        application.add_handler(MessageHandler(filters.Document.ALL, handle_document))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
        
        # افزودن هندلر خطا
        application.add_error_handler(error_handler)
        
        # اجرای ربات
        logger.info("🤖 ربات در حال راه‌اندازی...")
        application.run_polling(
            poll_interval=1.0,
            timeout=20,
            drop_pending_updates=True
        )
        
    except Exception as e:
        logger.critical(f"خطای بحرانی در اجرای ربات: {e}")
        raise

if __name__ == "__main__":
    main()