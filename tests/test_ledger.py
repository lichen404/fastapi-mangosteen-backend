import asyncio
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError
from tortoise import Tortoise

from api.v1.endpoints.item import (
    ItemModel,
    SummaryOut,
    item_create,
    item_list,
    items_balance,
    period_items,
    summary,
)
from api.v1.endpoints.tag import tag_create, tag_delete, tag_update
from models import Item, Tag, User
from schemas import TagIn_Pydantic


class LedgerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await Tortoise.init(db_url="sqlite://:memory:", modules={"models": ["models"]})
        self.addAsyncCleanup(Tortoise.close_connections)
        await Tortoise.generate_schemas()
        self.user = await User.create(email="ledger@example.com")
        self.tag = await Tag.create(
            user=self.user, kind="expenses", name="Food", sign="A"
        )

    def period(self, start="2026-12-01", end="2027-01-01"):
        return period_items(
            self.user, datetime.fromisoformat(start), datetime.fromisoformat(end)
        )

    async def add(self, amount, when, tags=(), kind="expenses"):
        form = ItemModel(amount=amount, happen_at=when, tag_ids=tags, kind=kind)
        return (await item_create(form, self.user))["resource"]

    async def test_beijing_boundaries_and_sorting(self):
        await self.add(10, "2026-11-30T15:59:59Z")
        await self.add(3, "2026-12-05T01:00:00+08:00")
        await self.add(5, "2026-11-30T16:00:00Z")
        await self.add(9, "2027-01-01")
        await self.add(1, "2026-12-31T23:59:59+08:00", kind="income")
        result = await items_balance(self.period())
        self.assertEqual(result, {"expenses": 8, "income": 1, "balance": -7})
        days = await summary(self.period(), "expenses", "happen_at")
        self.assertEqual(
            days["groups"],
            [
                {"happen_at": "2026-12-01", "amount": 5},
                {"happen_at": "2026-12-05", "amount": 3},
            ],
        )
        single = await item_list(self.period("2026-12-05", "2026-12-06"))
        self.assertEqual(single["pager"]["count"], 1)
        with self.assertRaises(HTTPException):
            self.period("2026-12-06", "2026-12-06")

    async def test_uncategorized_legacy_and_decimal_amounts(self):
        await self.add("0.10", "2026-12-01")
        data = await self.add("0.20", "2026-12-02", [self.tag.pk])
        second = await Tag.create(user=self.user, kind="expenses", name="B", sign="B")
        entry = await Item.get(pk=data["id"])
        await entry.tags.add(second)
        result = SummaryOut.model_validate(
            await summary(self.period(), "expenses")
        ).model_dump(mode="json")
        self.assertEqual(result["total"], 0.3)
        self.assertEqual([row["amount"] for row in result["groups"]], [0.2, 0.1])
        self.assertEqual(
            [row["tag_id"] for row in result["groups"]], [self.tag.pk, None]
        )
        page = await item_list(self.period(), limit=1, page=2)
        self.assertEqual(page["pager"], {"count": 2, "page": 2, "per_page": 1})
        self.assertEqual(page["resources"][0]["amount"], 0.1)

    async def test_invalid_entries_never_written(self):
        for amount in [0, -1, "1.001", 100000000]:
            with self.assertRaises(ValidationError):
                await self.add(amount, "2026-12-01")
        with self.assertRaises(ValidationError):
            await self.add(1, "2026-12-01", [1, 2])
        other = await User.create(email="other@example.com")
        foreign = await Tag.create(user=other, kind="expenses", name="B", sign="B")
        with self.assertRaises(HTTPException):
            await self.add(1, "2026-12-01", [foreign.pk])
        with self.assertRaises(HTTPException):
            await self.add(1, "2026-12-01", [self.tag.pk], "income")
        self.assertEqual(await Item.all().count(), 0)

    async def test_duplicate_tag_scope_and_whitespace(self):
        form = TagIn_Pydantic(name=" Food　", sign="B", kind="expenses")
        with self.assertRaises(HTTPException) as error:
            await tag_create(form, self.user)
        self.assertEqual(error.exception.status_code, 409)
        for name in ("", "  ", "　"):
            with self.assertRaises(HTTPException) as error:
                await tag_create(TagIn_Pydantic(name=name, sign="B", kind="expenses"), self.user)
            self.assertEqual(error.exception.status_code, 422)
        other = await User.create(email="other@example.com")
        result = await tag_create(form, other)
        self.assertEqual(result["resource"].name, "Food")
        await tag_create(TagIn_Pydantic(name="Food", sign="B", kind="income"), self.user)
        self.assertEqual(await Tag.all().count(), 3)

    async def test_legacy_duplicates_and_rename(self):
        old = await Tag.create(user=self.user, kind="expenses", name=" Food ", sign="B")
        form = TagIn_Pydantic(name="Food", sign="C", kind="expenses")
        await tag_update(self.tag.pk, form, self.user)
        self.assertEqual((await Tag.get(pk=self.tag.pk)).sign, "C")
        self.assertEqual((await Tag.get(pk=old.pk)).name, " Food ")
        await tag_update(self.tag.pk, TagIn_Pydantic(name="Tea", sign="D", kind="expenses"), self.user)
        with self.assertRaises(HTTPException) as error:
            await tag_update(self.tag.pk, form, self.user)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual((await Tag.get(pk=self.tag.pk)).name, "Tea")
        await tag_delete(old.pk, self.user)
        await tag_create(form, self.user)

    async def test_concurrent_duplicate_create(self):
        form = TagIn_Pydantic(name="Tea", sign="T", kind="expenses")
        results = await asyncio.gather(
            *(tag_create(form, self.user) for _ in range(4)), return_exceptions=True
        )
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1)
        self.assertEqual([r.status_code for r in results if isinstance(r, HTTPException)], [409] * 3)
        self.assertEqual(await Tag.filter(user=self.user, name="Tea").count(), 1)

    async def test_tag_edit_and_transactional_delete(self):
        await self.add(1, "2026-12-01", [self.tag.pk])
        form = TagIn_Pydantic(name="Tea", sign="T", kind="expenses")
        await tag_update(self.tag.pk, form, self.user)
        self.assertEqual((await Tag.get(pk=self.tag.pk)).name, "Tea")
        with (
            patch.object(Tag, "delete", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            await tag_delete(self.tag.pk, self.user, with_items=True)
        self.assertEqual(await Item.all().count(), 1)
        await tag_delete(self.tag.pk, self.user, with_items=True)
        self.assertEqual(await Item.all().count(), 0)
