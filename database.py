import os
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
from decimal import Decimal
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError


class Database:
    """MongoDB implementation of the existing SCARFACE CONTROL database API."""
    def __init__(self, database_url=None):
        self.database_url = database_url or os.getenv("MONGODB_URI", "")
        if not self.database_url:
            raise RuntimeError("MONGODB_URI is missing. Set your MongoDB Atlas connection string.")
        self.client = MongoClient(self.database_url, serverSelectionTimeoutMS=15000)
        db_name = os.getenv("MONGODB_DATABASE", "scarface_control")
        self.db = self.client[db_name]
        self.inventory = self.db.inventory
        self.sales = self.db.sales
        self.customers = self.db.customers
        self.expenses = self.db.expenses
        self.counters = self.db.counters

    def initialize(self):
        self.client.admin.command("ping")
        self.inventory.create_index("name", unique=True)
        self.inventory.create_index([("status", 1), ("id", 1)])
        self.sales.create_index([("id", -1)])
        self.customers.create_index("name", unique=True)
        self.expenses.create_index("created_at")

    def _next_id(self, key):
        doc = self.counters.find_one_and_update(
            {"_id": key}, {"$inc": {"seq": 1}}, upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return doc["seq"]

    @staticmethod
    def _money(value):
        return Decimal(str(value))

    def reset_all_data(self):
        counts = {
            "inventory": self.inventory.count_documents({}),
            "sales": self.sales.count_documents({}),
            "customers": self.customers.count_documents({}),
            "expenses": self.expenses.count_documents({}),
        }
        self.inventory.delete_many({})
        self.sales.delete_many({})
        self.customers.delete_many({})
        self.expenses.delete_many({})
        self.counters.delete_many({})
        return counts

    def add_inventory(self, email, supplier, cost=0, photo_file_id=None):
        doc = {
            "id": self._next_id("inventory"), "name": email,
            "supplier": supplier, "cost": float(self._money(cost)),
            "status": "available", "added_at": datetime.now().isoformat(timespec="seconds"),
            "photo_file_id": photo_file_id,
        }
        self.inventory.insert_one(doc)
        return doc["id"]

    def available_inventory(self):
        return list(self.inventory.find(
            {"status": "available"},
            {"_id": 0, "id": 1, "name": 1, "supplier": 1, "cost": 1, "photo_file_id": 1},
        ).sort("id", 1))

    def all_inventory(self, limit=60):
        """Return both available and sold accounts with their purchase details."""
        return list(self.inventory.find(
            {},
            {"_id": 0, "id": 1, "name": 1, "supplier": 1, "cost": 1,
             "status": 1, "added_at": 1, "photo_file_id": 1},
        ).sort("id", -1).limit(int(limit)))

    def get_available_item(self, item_id):
        return self.inventory.find_one(
            {"id": int(item_id), "status": "available"},
            {"_id": 0, "id": 1, "name": 1, "supplier": 1, "cost": 1, "photo_file_id": 1},
        )

    def record_sale(self, item_id, buying_price, selling_price, customer_name="", warranty="No Warranty"):
        item = self.inventory.find_one_and_update(
            {"id": int(item_id), "status": "available"},
            {"$set": {"status": "sold"}}, return_document=ReturnDocument.BEFORE,
        )
        if not item:
            return None
        now_dt = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
        now = now_dt.isoformat(timespec="seconds")
        warranty_days = {"2M": 45, "1M": 28}.get(warranty)
        warranty_expires = (now_dt.date() + timedelta(days=warranty_days)).isoformat() if warranty_days else None
        cost = self._money(buying_price)
        price = self._money(selling_price)
        profit = price - cost
        self.inventory.update_one({"id": int(item_id)}, {"$set": {"cost": float(cost)}})
        if customer_name:
            self.customers.update_one(
                {"name": customer_name},
                {"$setOnInsert": {"id": self._next_id("customer"), "name": customer_name, "created_at": now}},
                upsert=True,
            )
        sale_id = self._next_id("sales")
        sale_doc = {
            "id": sale_id, "status": "completed", "inventory_id": int(item_id), "customer": customer_name,
            "item_name": item["name"], "supplier": item.get("supplier", ""),
            "photo_file_id": item.get("photo_file_id"), "cost": float(cost),
            "price": float(price), "profit": float(profit), "warranty": warranty, "sold_at": now,
            "warranty_days": warranty_days, "warranty_expires": warranty_expires,
            "replacement_status": "Pending" if warranty_days else "Not Applicable",
        }
        self.sales.insert_one(sale_doc)
        return {"sale_id": sale_id, "item_id": int(item_id), "name": item["name"],
                "supplier": item.get("supplier", ""), "cost": cost, "price": price,
                "profit": profit, "customer": customer_name, "warranty": warranty,
                "sold_at": now, "purchase_date": item.get("added_at"), "warranty_days": warranty_days, "warranty_expires": warranty_expires}

    def active_warranty_sales(self, today=None, limit=100):
        """Return uncompleted sales whose exact 28/45-day warranty is still active."""
        from datetime import date, timedelta

        today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
        rows = list(self.sales.find(
            {"warranty": {"$in": ["1M", "2M"]}, "replacement_status": {"$ne": "Done"}, "status": {"$ne": "voided"}},
            {"_id": 0},
        ).sort("id", -1).limit(int(limit) * 3))

        active = []
        for row in rows:
            try:
                sold_date = datetime.fromisoformat(row["sold_at"]).date()
                days = row.get("warranty_days") or (45 if row.get("warranty") == "2M" else 28)
                expiry = date.fromisoformat(row["warranty_expires"]) if row.get("warranty_expires") else sold_date + timedelta(days=int(days))
            except (KeyError, TypeError, ValueError):
                continue
            if today <= expiry:
                row["warranty_days"] = int(days)
                row["warranty_expires"] = expiry.isoformat()
                row.setdefault("replacement_status", "Pending")
                active.append(row)
            if len(active) >= int(limit):
                break
        return active

    def save_replacement_details(self, sale_id, replacement_details):
        """Save the replacement account and atomically consume the one-time replacement."""
        details = (replacement_details or "").strip()
        if not details or len(details) > 3000:
            return False, "Replacement details must be between 1 and 3000 characters."
        sale = self.sales.find_one({"id": int(sale_id)})
        if not sale or sale.get("warranty") not in ("1M", "2M"):
            return False, "This sale has no replacement warranty."
        if sale.get("replacement_status") == "Done":
            return False, "This one-time replacement has already been completed."
        try:
            sold_date = datetime.fromisoformat(sale["sold_at"]).date()
            days = sale.get("warranty_days") or (45 if sale.get("warranty") == "2M" else 28)
            expiry = date.fromisoformat(sale["warranty_expires"]) if sale.get("warranty_expires") else sold_date + timedelta(days=int(days))
        except (KeyError, TypeError, ValueError):
            return False, "Could not verify this sale's warranty dates."
        if datetime.now(ZoneInfo("Asia/Kolkata")).date() > expiry:
            return False, "The warranty period has expired."
        result = self.sales.update_one(
            {"id": int(sale_id), "replacement_status": {"$ne": "Done"}},
            {"$set": {
                "replacement_status": "Done",
                "replacement_details": details,
                "replacement_at": datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None).isoformat(timespec="seconds"),
            }},
        )
        if result.modified_count:
            return True, "Replacement details saved. The one-time replacement is now used."
        return False, "This replacement was already completed or could not be saved."

    def save_replacement_from_inventory(self, sale_id, item_id):
        """Consume an available inventory account for a valid one-time replacement."""
        sale = self.sales.find_one({"id": int(sale_id)})
        if not sale or sale.get("warranty") not in ("1M", "2M"):
            return False, "This sale has no replacement warranty."
        if sale.get("replacement_status") == "Done":
            return False, "This one-time replacement has already been completed."
        try:
            sold_date = datetime.fromisoformat(sale["sold_at"]).date()
            days = sale.get("warranty_days") or (45 if sale.get("warranty") == "2M" else 28)
            expiry = date.fromisoformat(sale["warranty_expires"]) if sale.get("warranty_expires") else sold_date + timedelta(days=int(days))
        except (KeyError, TypeError, ValueError):
            return False, "Could not verify this sale's warranty dates."
        if datetime.now(ZoneInfo("Asia/Kolkata")).date() > expiry:
            return False, "The warranty period has expired."

        item = self.inventory.find_one_and_update(
            {"id": int(item_id), "status": "available"},
            {"$set": {"status": "replacement", "replacement_for_sale": int(sale_id)}},
            return_document=ReturnDocument.BEFORE,
        )
        if not item:
            return False, "That stock is no longer available. Please choose another account."

        details = str(item.get("name") or "").strip()
        result = self.sales.update_one(
            {"id": int(sale_id), "replacement_status": {"$ne": "Done"}},
            {"$set": {
                "replacement_status": "Done",
                "replacement_details": details,
                "replacement_inventory_id": int(item_id),
                "replacement_at": datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None).isoformat(timespec="seconds"),
            }},
        )
        if result.modified_count:
            return True, {"details": details, "inventory_id": int(item_id)}
        self.inventory.update_one(
            {"id": int(item_id), "status": "replacement", "replacement_for_sale": int(sale_id)},
            {"$set": {"status": "available"}, "$unset": {"replacement_for_sale": ""}},
        )
        return False, "This replacement was already completed or could not be saved."

    def get_undoable_sale(self, sale_id):
        return self.sales.find_one(
            {"id": int(sale_id), "status": {"$ne": "voided"}, "replacement_status": {"$ne": "Done"}},
            {"_id": 0},
        )

    def recent_undoable_sales(self, limit=100):
        rows = list(self.sales.find(
            {"status": {"$ne": "voided"}, "replacement_status": {"$ne": "Done"}},
            {"_id": 0},
        ).sort("id", -1).limit(int(limit)))
        eligible = []
        for sale in rows:
            item = self.inventory.find_one(
                {"id": int(sale.get("inventory_id", -1)), "status": "sold"},
                {"_id": 0, "id": 1},
            )
            if item:
                eligible.append(sale)
        return eligible

    def undo_sale(self, sale_id):
        """Void a sale and quarantine its account so it cannot re-enter stock."""
        sale_id = int(sale_id)
        sale = self.get_undoable_sale(sale_id)
        if not sale:
            return False, "Sale not found, already voided, or its replacement is completed."
        inventory_id = int(sale.get("inventory_id", -1))
        stamp = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None).isoformat(timespec="seconds")

        changed = self.sales.update_one(
            {"id": sale_id, "status": {"$ne": "voided"}, "replacement_status": {"$ne": "Done"}},
            {"$set": {"status": "voided", "voided_at": stamp}},
        )
        if not changed.modified_count:
            return False, "This sale was already changed. Refresh /unsell and try again."

        inventory_change = self.inventory.update_one(
            {"id": inventory_id, "status": "sold"},
            {"$set": {"status": "removed", "removed_at": stamp, "removed_reason": "sale_undone"}},
        )
        if not inventory_change.modified_count:
            # Restore the sale's prior active status if the inventory could not be quarantined.
            self.sales.update_one(
                {"id": sale_id, "status": "voided"},
                {"$unset": {"status": "", "voided_at": ""}},
            )
            return False, "The linked account was not in SOLD status, so nothing was changed."
        return True, {"inventory_id": inventory_id}

    def add_expense(self, description, amount):
        self.expenses.insert_one({
            "id": self._next_id("expense"), "description": description,
            "amount": float(self._money(amount)), "created_at": datetime.now().isoformat(timespec="seconds"),
        })

    def report(self, start_date):
        sales = list(self.sales.find({"sold_at": {"$gte": start_date}, "status": {"$ne": "voided"}}))
        expenses = list(self.expenses.find({"created_at": {"$gte": start_date}}))
        revenue = sum((self._money(x["price"]) for x in sales), Decimal("0"))
        cost = sum((self._money(x["cost"]) for x in sales), Decimal("0"))
        gross = sum((self._money(x["profit"]) for x in sales), Decimal("0"))
        expense_total = sum((self._money(x["amount"]) for x in expenses), Decimal("0"))
        return {"count": len(sales), "revenue": revenue, "cost": cost,
                "gross_profit": gross, "expenses": expense_total,
                "net_profit": gross - expense_total,
                "stock": self.inventory.count_documents({"status": "available"})}

    def sales_history(self, limit=20):
        rows = list(self.sales.find({"status": {"$ne": "voided"}}, {"_id": 0}).sort("id", -1).limit(int(limit)))
        for row in rows:
            row["name"] = row.get("item_name", "")
        return rows

    def customer_history(self):
        pipeline = [
            {"$match": {"status": {"$ne": "voided"}}},
            {"$group": {"_id": "$customer", "orders": {"$sum": 1}, "revenue": {"$sum": "$price"}}},
            {"$sort": {"revenue": -1}},
        ]
        return [{"customer": x["_id"], "orders": x["orders"], "revenue": x["revenue"]}
                for x in self.sales.aggregate(pipeline) if x.get("_id")]
