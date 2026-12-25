import asyncio
import logging
import html
import os
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from dotenv import load_dotenv

from database import Database

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
MONGODB_URI = os.getenv("MONGODB_URI", "")

logging.basicConfig(level=logging.INFO)
db = Database(MONGODB_URI)
dp = Dispatcher()


class AddStock(StatesGroup):
    photo = State()
    details = State()
    supplier = State()


class SellItem(StatesGroup):
    item_id = State()
    buying_price = State()
    price = State()
    warranty = State()
    customer = State()


class ReplacementSearch(StatesGroup):
    customer = State()


class ReplacementDetails(StatesGroup):
    method = State()
    stock = State()
    details = State()


class AddExpense(StatesGroup):
    description = State()
    amount = State()


class ResetData(StatesGroup):
    confirm = State()


class UndoSale(StatesGroup):
    confirm = State()


def money(value):
    return f"₹{Decimal(str(value or 0)):,.2f}"


def parse_amount(value):
    try:
        amount = Decimal(value.strip().replace(",", ""))
        if not amount.is_finite() or amount <= 0:
            return None
        return amount
    except (InvalidOperation, AttributeError):
        return None


async def admin_only(message: Message) -> bool:
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        await message.answer("⛔ This is a private admin bot.")
        return False
    return True


@dp.message(Command("start"))
async def start(message: Message):
    if not await admin_only(message):
        return
    await message.answer(
        "⚡ SCARFACE CONTROL\n\n"
        "Welcome to your command centre.\n\n"
        "Your inventory. Your business. Your control.\n\n"
        "PRIVATE ACCESS • SYSTEM ONLINE"
    )


@dp.message(Command("help"))
async def help_cmd(message: Message):
    if await admin_only(message):
        await start(message)


@dp.message(Command("cancel"))
async def cancel(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.clear()
    await message.answer("Operation cancelled.")


@dp.message(Command("addstock"))
async def addstock(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.clear()
    await state.set_state(AddStock.photo)
    await message.answer("Send an account screenshot/photo now, or send /skip to continue without a photo.")


@dp.message(AddStock.photo, F.photo)
async def addstock_photo(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.update_data(photo_file_id=message.photo[-1].file_id)
    caption = (message.caption or "").strip()
    if caption:
        if len(caption) > 3000:
            await message.answer("The caption is too long. Please send the photo with a shorter caption (up to 3000 characters).")
            return
        await state.update_data(details=caption)
        await state.set_state(AddStock.supplier)
        await message.answer("✅ Photo and account details received together as one post. Who did you buy this account from? Enter the seller's name/reference:")
    else:
        await state.set_state(AddStock.details)
        await message.answer("Photo saved. Now paste the complete account details, or send the photo again with the details in its caption to submit them together as one post:")


@dp.message(AddStock.photo, Command("skip"))
async def addstock_skip_photo(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.update_data(photo_file_id=None)
    await state.set_state(AddStock.details)
    await message.answer("No photo attached. Paste the complete account details (up to 3000 characters; multiple lines are supported):")


@dp.message(AddStock.photo)
async def addstock_photo_invalid(message: Message):
    if await admin_only(message):
        await message.answer("Please send a photo, or /skip to continue without one.")


@dp.message(AddStock.details)
async def addstock_details(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    details = (message.text or "").strip()
    if not details or len(details) > 3000:
        await message.answer("Please send a non-empty text message up to 3000 characters.")
        return
    await state.update_data(details=details)
    await state.set_state(AddStock.supplier)
    await message.answer("Who did you buy this account from? Enter the seller's name/reference:")


@dp.message(AddStock.supplier)
async def addstock_supplier(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    supplier = (message.text or "").strip()
    if not supplier or len(supplier) > 120:
        await message.answer("Enter a seller name/reference up to 120 characters.")
        return
    await state.update_data(supplier=supplier)
    data = await state.get_data()
    try:
        item_id = db.add_inventory(data["details"], data["supplier"], photo_file_id=data.get("photo_file_id"))
    except Exception:
        logging.exception("Could not add account record")
        await message.answer("Could not add this account record. It may already exist. Try /addstock again.")
        await state.clear()
        return
    await state.clear()
    await message.answer(
        f"✅ ACCOUNT ADDED\nID: #{item_id}\nDetails saved as a message.\n"
        f"Supplier: {data['supplier']}\nBuying price will be entered when you use /sell."
    )


@dp.message(Command("stock"))
async def stock(message: Message):
    if not await admin_only(message):
        return
    items = db.available_inventory()
    if not items:
        await message.answer("Your inventory is empty.")
        return
    await message.answer(f"📦 AVAILABLE INVENTORY — {len(items)} account(s)")
    for item in items[:60]:
        text = (
            f"📦 ACCOUNT #{item['id']}\n"
            f"Status: AVAILABLE\n\n"
            f"Account details:\n{item['name']}"
        )
        if item.get("photo_file_id"):
            await message.answer_photo(item["photo_file_id"], caption=text[:1024])
            if len(text) > 1024:
                await message.answer(text[1024:])
        else:
            await message.answer(text)
    if len(items) > 60:
        await message.answer(f"Showing first 60 of {len(items)} accounts.")



def unsell_keyboard(items, page=0):
    page_size = 20
    start = page * page_size
    rows = []
    buttons = []
    for sale in items[start:start + page_size]:
        customer = str(sale.get("customer") or "No customer").strip()
        label = f"Sale #{sale['id']} · {customer[:12]}"
        buttons.append(InlineKeyboardButton(text=label, callback_data=f"unsell:{sale['id']}"))
        if len(buttons) == 2:
            rows.append(buttons)
            buttons = []
    if buttons:
        rows.append(buttons)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Previous", callback_data=f"unsellpage:{page - 1}"))
    if start + page_size < len(items):
        nav.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"unsellpage:{page + 1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(Command("unsell"))
async def unsell(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.clear()
    items = db.recent_undoable_sales(limit=100)
    if not items:
        await message.answer("No sales are available to undo. Completed replacements cannot be undone.")
        return
    await state.set_state(UndoSale.confirm)
    await message.answer(
        "Choose the sale you want to undo. The account will be marked REMOVED — it will NOT return to /stock or the replacement stock picker.",
        reply_markup=unsell_keyboard(items, 0)
    )


@dp.callback_query(UndoSale.confirm, F.data.startswith("unsellpage:"))
async def unsell_page(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    try:
        page = int(callback.data.split(":", 1)[1])
    except (ValueError, AttributeError):
        await callback.answer("Invalid page.", show_alert=True)
        return
    items = db.recent_undoable_sales(limit=100)
    if not items:
        await state.clear()
        await callback.message.edit_text("No sales are available to undo.")
        await callback.answer()
        return
    page = max(0, min(page, (len(items) - 1) // 20))
    await callback.message.edit_reply_markup(reply_markup=unsell_keyboard(items, page))
    await callback.answer()


@dp.callback_query(UndoSale.confirm, F.data.startswith("unsell:"))
async def unsell_select(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    try:
        sale_id = int(callback.data.split(":", 1)[1])
    except (ValueError, AttributeError):
        await callback.answer("Invalid sale selection.", show_alert=True)
        return
    sale = db.get_undoable_sale(sale_id)
    if not sale:
        await callback.answer("This sale can no longer be undone.", show_alert=True)
        return
    await state.update_data(undo_sale_id=sale_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Confirm undo", callback_data=f"unsellconfirm:{sale_id}"),
        InlineKeyboardButton(text="Cancel", callback_data="unsellcancel"),
    ]])
    await callback.message.edit_text(
        f"⚠️ UNDO SALE #{sale_id}?\n\n"
        f"Customer: {sale.get('customer') or 'Not specified'}\n"
        f"Account: #{sale.get('inventory_id')}\n"
        f"Sold on: {sale.get('sold_at', '')[:10]}\n\n"
        "The sale will be excluded from reports and history. The account will be marked REMOVED, not returned to stock. Continue?",
        reply_markup=keyboard
    )
    await callback.answer()


@dp.callback_query(UndoSale.confirm, F.data == "unsellcancel")
async def unsell_cancel(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    await state.clear()
    await callback.message.edit_text("Undo cancelled. No records were changed.")
    await callback.answer()


@dp.callback_query(UndoSale.confirm, F.data.startswith("unsellconfirm:"))
async def unsell_confirm(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    try:
        sale_id = int(callback.data.split(":", 1)[1])
    except (ValueError, AttributeError):
        await callback.answer("Invalid sale selection.", show_alert=True)
        return
    ok, result = db.undo_sale(sale_id)
    await state.clear()
    if not ok:
        await callback.message.edit_text(f"❌ Could not undo this sale: {result}")
        await callback.answer()
        return
    await callback.message.edit_text(
        f"✅ SALE #{sale_id} UNDONE\n\n"
        f"Account #{result['inventory_id']} marked REMOVED.\n"
        "It will not appear in /stock or /replacement stock selection.\n"
        "The sale is excluded from reports and customer/sales history. Original record retained for audit."
    )
    await callback.answer("Sale undone.")


@dp.message(Command("purchases"))
async def purchases(message: Message):
    if not await admin_only(message):
        return
    items = db.all_inventory(60)
    if not items:
        await message.answer("No purchase records yet. Add an account with /addstock.")
        return
    await message.answer(f"🛒 PURCHASE RECORDS — {len(items)} account(s)\nShowing sold and available accounts with purchase details.")
    for item in items:
        status = "SOLD" if item.get("status") == "sold" else "AVAILABLE"
        added = (item.get("added_at") or "")[:16].replace("T", " ")
        text = (
            f"🛒 ACCOUNT #{item['id']}\n"
            f"Status: {status}\n\n"
            f"Account details:\n{item['name']}\n\n"
            f"Bought from: {item.get('supplier') or 'Not specified'}\n"
            f"Buying price: {money(item.get('cost')) if item.get('cost') else 'Entered when sold'}\n"
            f"Purchased on: {added or 'Not specified'}"
        )
        if item.get("photo_file_id"):
            await message.answer_photo(item["photo_file_id"], caption=text[:1024])
            if len(text) > 1024:
                await message.answer(text[1024:])
        else:
            await message.answer(text)
    if len(items) >= 60:
        await message.answer("Showing the latest 60 purchase records.")

def sell_keyboard(items, page=0):
    page_size = 20
    start = page * page_size
    page_items = items[start:start + page_size]
    rows = []
    buttons = []
    for item in page_items:
        supplier = str(item.get("supplier") or "Unknown").strip()
        label = f"#{item['id']} · {supplier[:14]}"
        buttons.append(InlineKeyboardButton(
            text=label,
            callback_data=f"sell:{item['id']}"
        ))
        if len(buttons) == 2:
            rows.append(buttons)
            buttons = []
    if buttons:
        rows.append(buttons)

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Previous", callback_data=f"sellpage:{page - 1}"))
    if start + page_size < len(items):
        nav.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"sellpage:{page + 1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(Command("sell"))
async def sell(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.clear()
    items = db.available_inventory()
    if not items:
        await message.answer("No available stock. Add inventory with /addstock.")
        return
    await state.set_state(SellItem.item_id)
    await message.answer(
        f"👇 Tap the stock you want to sell ({len(items)} available):",
        reply_markup=sell_keyboard(items, 0)
    )


@dp.callback_query(SellItem.item_id, F.data.startswith("sellpage:"))
async def sell_page(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    try:
        page = int(callback.data.split(":", 1)[1])
    except (ValueError, AttributeError):
        await callback.answer("Invalid page.", show_alert=True)
        return
    items = db.available_inventory()
    if not items:
        await state.clear()
        await callback.message.edit_text("No available stock. Add inventory with /addstock.")
        await callback.answer()
        return
    max_page = max(0, (len(items) - 1) // 20)
    page = max(0, min(page, max_page))
    await callback.message.edit_reply_markup(reply_markup=sell_keyboard(items, page))
    await callback.answer()


@dp.callback_query(SellItem.item_id, F.data.startswith("sell:"))
async def sell_select(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    try:
        item_id = int(callback.data.split(":", 1)[1])
    except (ValueError, AttributeError):
        await callback.answer("Invalid stock selection.", show_alert=True)
        return
    item = db.get_available_item(item_id)
    if not item:
        await callback.answer("That stock is no longer available. Run /sell again.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        await state.clear()
        return
    await state.update_data(item_id=item_id)
    await state.set_state(SellItem.buying_price)
    await callback.message.edit_text(
        f"✅ Selected account #{item_id}\n\n{item['name'][:2500]}\n\n"
        f"Supplier: {item.get('supplier') or 'Not specified'}\n\n"
        "Enter the buying price you paid for this account:"
    )
    await callback.answer()


@dp.message(SellItem.buying_price)
async def sell_buying_price(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    amount = parse_amount(message.text or "")
    if amount is None:
        await message.answer("Enter a valid positive buying price.")
        return
    await state.update_data(buying_price=str(amount))
    await state.set_state(SellItem.price)
    await message.answer("Enter the selling price charged to the customer:")


@dp.message(SellItem.price)
async def sell_price(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    amount = parse_amount(message.text or "")
    if amount is None:
        await message.answer("Enter a valid positive selling price.")
        return
    await state.update_data(price=str(amount))
    await state.set_state(SellItem.warranty)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="2M", callback_data="warranty:2_months")],
        [InlineKeyboardButton(text="1M", callback_data="warranty:1_month")],
        [InlineKeyboardButton(text="NA", callback_data="warranty:none")],
    ])
    await message.answer("Choose the warranty period:", reply_markup=keyboard)


@dp.callback_query(SellItem.warranty, F.data.startswith("warranty:"))
async def sell_warranty(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    warranty = callback.data.split(":", 1)[1]
    labels = {"2_months": "2M", "1_month": "1M", "none": "No Warranty"}
    if warranty not in labels:
        await callback.answer("Invalid warranty selection.", show_alert=True)
        return
    await state.update_data(warranty=labels[warranty])
    await state.set_state(SellItem.customer)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(f"Warranty: {labels[warranty]}\nEnter customer name or reference (or type - to skip):")
    await callback.answer()


@dp.message(SellItem.customer)
async def sell_customer(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    data = await state.get_data()
    customer = (message.text or "").strip()
    if customer == "-":
        customer = ""
    if len(customer) > 120:
        await message.answer("Keep the customer name/reference under 120 characters.")
        return
    result = db.record_sale(data["item_id"], Decimal(data["buying_price"]), Decimal(data["price"]), customer, data["warranty"])
    await state.clear()
    if not result:
        await message.answer("❌ Sale could not be recorded. The item may already have been sold.")
        return
    sale_date = datetime.fromisoformat(result["sold_at"]).strftime("%d %b %Y")
    buying_date = (datetime.fromisoformat(result["purchase_date"]).strftime("%d %b %Y")
                   if result.get("purchase_date") else "Not recorded")
    warranty_text = (
        f"{result['warranty']} ({result['warranty_days']} days)"
        if result["warranty_days"] else "NA — No warranty"
    )
    expiry_text = result["warranty_expires"] or "Not applicable"
    account_details = html.escape(result["name"])
    customer_ref = html.escape(result["customer"] or "Not specified")
    await message.answer(
        "🟢 <b>SALE COMPLETED</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"🆔 <b>Account ID:</b> #{result['item_id']}\n"
        f"📦 <b>Account details</b>\n<code>{account_details}</code>\n\n"
        f"📅 <b>Sold on:</b> {sale_date}\n"
        f"🛡 <b>Warranty:</b> {warranty_text}\n"
        f"⏳ <b>Expires:</b> {expiry_text}\n"
        f"👤 <b>Customer:</b> {customer_ref}\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📢 <b>Stay connected for updates</b>\n"
        '<a href="https://t.me/ScarFace_servicess">Join ScarFace Services</a>\n\n'
        '🔐 <a href="https://2fa.online/">Get 2FA code</a>',
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def send_replacement_results(message: Message, query: str = ""):
    rows = db.active_warranty_sales(limit=100)
    if query.strip().upper() != "ALL":
        needle = query.strip().casefold()
        rows = [
            row for row in rows
            if needle in str(row.get("customer") or "").casefold()
        ]
    if not rows:
        await message.answer("No active, unused warranties found for that customer.")
        return
    await message.answer(f"🔁 ACTIVE WARRANTY REPLACEMENTS — {len(rows)} account(s)")
    for row in rows:
        status = row.get("replacement_status", "Pending")
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Done", callback_data=f"replacement:{row['id']}:Done")]
        ])
        details = (
            f"🔁 SALE #{row['id']} · ACCOUNT #{row.get('inventory_id', '?')}\n"
            f"Account: {row.get('item_name', 'Not recorded')}\n"
            f"Customer: {row.get('customer') or 'Not specified'}\n"
            f"Sale date: {row.get('sold_at', '')[:10]}\n"
            f"Warranty: {row.get('warranty', '')} ({row.get('warranty_days', 0)} days)\n"
            f"Warranty expires: {row.get('warranty_expires', '')}\n"
            f"Replacement: {status}"
        )
        await message.answer(details, reply_markup=keyboard)


@dp.message(Command("replacement"))
async def replacement(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.clear()
    await state.set_state(ReplacementSearch.customer)
    await message.answer(
        "Enter the customer's name (full or partial), or type ALL to show every active warranty:"
    )


@dp.message(ReplacementSearch.customer)
async def replacement_search(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    query = (message.text or "").strip()
    if not query:
        await message.answer("Enter a customer name, or type ALL.")
        return
    await state.clear()
    await send_replacement_results(message, query)


@dp.callback_query(F.data.startswith("replacement:"))
async def replacement_status(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    try:
        _, sale_id, status = callback.data.split(":", 2)
        sale_id = int(sale_id)
    except (ValueError, AttributeError):
        await callback.answer("Invalid selection.", show_alert=True)
        return
    if status != "Done":
        await callback.answer("Invalid selection.", show_alert=True)
        return

    sale = db.sales.find_one({"id": sale_id}, {"_id": 0, "replacement_status": 1, "warranty": 1})
    if not sale or sale.get("warranty") not in ("1M", "2M"):
        await callback.answer("This sale has no replacement warranty.", show_alert=True)
        return
    if sale.get("replacement_status") == "Done":
        await callback.answer("This one-time replacement is already completed.", show_alert=True)
        return

    await state.clear()
    await state.set_state(ReplacementDetails.method)
    await state.update_data(replacement_sale_id=sale_id, replacement_chat_id=callback.message.chat.id,
                            replacement_message_id=callback.message.message_id)
    await callback.message.edit_reply_markup(reply_markup=None)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📦 Choose from stock", callback_data="replacementmethod:stock")],
        [InlineKeyboardButton(text="✍️ Enter manually", callback_data="replacementmethod:manual")],
    ])
    await callback.message.answer(
        f"How do you want to add the replacement for SALE #{sale_id}?",
        reply_markup=keyboard,
    )
    await callback.answer()


def replacement_stock_keyboard(items, page=0):
    page_size = 20
    start = page * page_size
    rows = []
    buttons = []
    for item in items[start:start + page_size]:
        supplier = str(item.get("supplier") or "Unknown").strip()
        buttons.append(InlineKeyboardButton(text=f"#{item['id']} · {supplier[:14]}",
                                             callback_data=f"replacementstock:{item['id']}"))
        if len(buttons) == 2:
            rows.append(buttons)
            buttons = []
    if buttons:
        rows.append(buttons)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Previous", callback_data=f"replacementstockpage:{page - 1}"))
    if start + page_size < len(items):
        nav.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"replacementstockpage:{page + 1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(ReplacementDetails.method, F.data.startswith("replacementmethod:"))
async def replacement_method(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    method = callback.data.split(":", 1)[1]
    if method == "manual":
        await state.set_state(ReplacementDetails.details)
        await callback.message.edit_text("Send the new replacement account details (up to 3000 characters). The replacement is marked Done only after saving. Send /cancel to abort.")
    elif method == "stock":
        items = db.available_inventory()
        if not items:
            await callback.answer("No available stock. Choose manual entry instead.", show_alert=True)
            return
        await state.set_state(ReplacementDetails.stock)
        await callback.message.edit_text(
            f"👇 Tap the stock account to use as replacement ({len(items)} available):",
            reply_markup=replacement_stock_keyboard(items, 0),
        )
    else:
        await callback.answer("Invalid option.", show_alert=True)
        return
    await callback.answer()


@dp.callback_query(ReplacementDetails.stock, F.data.startswith("replacementstockpage:"))
async def replacement_stock_page(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    try:
        page = int(callback.data.split(":", 1)[1])
    except (ValueError, AttributeError):
        await callback.answer("Invalid page.", show_alert=True)
        return
    items = db.available_inventory()
    if not items:
        await state.clear()
        await callback.message.edit_text("No available stock. Run /replacement again.")
        await callback.answer()
        return
    page = max(0, min(page, (len(items) - 1) // 20))
    await callback.message.edit_reply_markup(reply_markup=replacement_stock_keyboard(items, page))
    await callback.answer()


@dp.callback_query(ReplacementDetails.stock, F.data.startswith("replacementstock:"))
async def replacement_stock_select(callback: CallbackQuery, state: FSMContext):
    if not ADMIN_ID or callback.from_user.id != ADMIN_ID:
        await callback.answer("Private admin only.", show_alert=True)
        return
    try:
        item_id = int(callback.data.split(":", 1)[1])
    except (ValueError, AttributeError):
        await callback.answer("Invalid stock selection.", show_alert=True)
        return
    data = await state.get_data()
    ok, result = db.save_replacement_from_inventory(data["replacement_sale_id"], item_id)
    if not ok:
        await callback.answer(str(result), show_alert=True)
        return
    await state.clear()
    await callback.message.edit_text(
        f"🔁 SALE #{data['replacement_sale_id']}\nReplacement: Done ✓\nStock account used: #{item_id}"
    )
    await callback.message.answer(
        f"✅ REPLACEMENT COMPLETED — SALE #{data['replacement_sale_id']}\nUsed inventory account #{item_id}.\n\nNew account details:\n<code>{html.escape(result['details'])}</code>",
        parse_mode="HTML",
    )
    await callback.answer("Replacement saved.")


@dp.message(ReplacementDetails.details)
async def replacement_details(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    details = (message.text or "").strip()
    if not details or len(details) > 3000:
        await message.answer("Send non-empty replacement details up to 3000 characters.")
        return
    data = await state.get_data()
    ok, result = db.save_replacement_details(data["replacement_sale_id"], details)
    if not ok:
        await message.answer(f"❌ {result}")
        await state.clear()
        return
    await state.clear()
    await message.answer(
        f"✅ REPLACEMENT COMPLETED — SALE #{data['replacement_sale_id']}\n\n"
        f"New account details:\n<code>{html.escape(details)}</code>",
        parse_mode="HTML",
    )
    try:
        await message.bot.edit_message_text(
            f"🔁 SALE #{data['replacement_sale_id']}\nReplacement: Done ✓",
            chat_id=data["replacement_chat_id"],
            message_id=data["replacement_message_id"],
        )
    except Exception:
        logging.exception("Could not update the original replacement card")


@dp.message(Command("expense"))
async def expense(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.clear()
    await state.set_state(AddExpense.description)
    await message.answer("Enter expense description:")


@dp.message(AddExpense.description)
async def expense_desc(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    desc = (message.text or "").strip()
    if not desc or len(desc) > 160:
        await message.answer("Enter a description up to 160 characters.")
        return
    await state.update_data(description=desc)
    await state.set_state(AddExpense.amount)
    await message.answer("Enter expense amount:")


@dp.message(AddExpense.amount)
async def expense_amount(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    amount = parse_amount(message.text or "")
    if amount is None:
        await message.answer("Enter a valid positive amount.")
        return
    data = await state.get_data()
    db.add_expense(data["description"], amount)
    await state.clear()
    await message.answer(f"✅ Expense saved: {data['description']} · {money(amount)}")


@dp.message(Command("report"))
async def report(message: Message):
    if not await admin_only(message):
        return
    args = (message.text or "").split(maxsplit=1)
    period = args[1].lower() if len(args) > 1 else "today"
    if period in ("today", "daily"):
        start = date.today().isoformat()
        label = f"Today ({start})"
    elif period in ("month", "monthly"):
        start = date.today().replace(day=1).isoformat()
        label = date.today().strftime("%B %Y")
    else:
        await message.answer("Usage: /report [today|month]")
        return
    r = db.report(start)
    await message.answer(
        f"📊 {label} REPORT\n\n"
        f"Sales: {r['count']}\n"
        f"Revenue: {money(r['revenue'])}\n"
        f"Cost of sold stock: {money(r['cost'])}\n"
        f"Gross profit: {money(r['gross_profit'])}\n"
        f"Expenses: {money(r['expenses'])}\n"
        f"Net profit: {money(r['net_profit'])}\n"
        f"Units currently in stock: {r['stock']}"
    )


@dp.message(Command("history"))
async def history(message: Message):
    if not await admin_only(message):
        return
    rows = db.sales_history(20)
    if not rows:
        await message.answer("No sales recorded yet.")
        return
    await message.answer(f"🧾 RECENT SALES — {len(rows)} record(s)")
    for x in rows:
        text = (
            f"🧾 SALE #{x['id']}\n"
            f"Status: SOLD\n\n"
            f"Account details:\n{x['name']}\n\n"
            f"Bought from: {x['supplier'] or 'Not specified'}\n"
            f"Purchase cost: {money(x['cost'])}\n"
            f"Sold to: {x['customer'] or 'Not specified'}\n\n"
            f"Buying price: {money(x['cost'])}\n"
            f"Selling price: {money(x['price'])}\n"
            f"Warranty: {x.get('warranty', 'Not recorded')}\n"
            f"Profit: {money(x['profit'])}\n"
            f"Sold on: {x['sold_at'][:16].replace('T', ' ')}"
        )
        if x.get("photo_file_id"):
            await message.answer_photo(x["photo_file_id"], caption=text[:1024])
            if len(text) > 1024:
                await message.answer(text[1024:])
        else:
            await message.answer(text)


@dp.message(Command("resetdata"))
async def resetdata(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    await state.clear()
    await state.set_state(ResetData.confirm)
    await message.answer(
        "⚠️ DELETE ALL TEST RECORDS?\n\n"
        "This permanently clears inventory, sales, customers, and expenses.\n"
        "Your MongoDB database and Heroku configuration remain.\n\n"
        "To confirm, reply exactly: DELETE ALL\n"
        "To keep your records, send /cancel."
    )


@dp.message(ResetData.confirm)
async def resetdata_confirm(message: Message, state: FSMContext):
    if not await admin_only(message):
        return
    answer = (message.text or "").strip()
    if answer != "DELETE ALL":
        await state.clear()
        await message.answer("Reset cancelled. Your records were not changed.")
        return
    try:
        counts = db.reset_all_data()
    except Exception:
        logging.exception("Could not clear test records")
        await state.clear()
        await message.answer("❌ Could not clear records. Nothing was confirmed as deleted; check Heroku logs.")
        return
    await state.clear()
    await message.answer(
        "✅ TEST RECORDS CLEARED\n\n"
        f"Inventory records deleted: {counts['inventory']}\n"
        f"Sales records deleted: {counts['sales']}\n"
        f"Customer records deleted: {counts['customers']}\n"
        f"Expense records deleted: {counts['expenses']}\n\n"
        "Your database and bot configuration are still in place."
    )

@dp.message(Command("customers"))
async def customers(message: Message):
    if not await admin_only(message):
        return
    rows = db.customer_history()
    if not rows:
        await message.answer("No named customers recorded yet.")
        return
    lines = ["👥 CUSTOMER HISTORY"]
    for x in rows[:50]:
        lines.append(
            f"{x['customer']} · {x['orders']} sale(s) · Revenue {money(x['revenue'])}"
        )
    await message.answer("\n".join(lines))


async def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Set it in your .env file.")
    if not ADMIN_ID:
        raise RuntimeError("ADMIN_ID is missing. Set your numeric Telegram user ID in .env.")
    db.initialize()
    bot = Bot(TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
