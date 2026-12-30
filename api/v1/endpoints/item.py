import asyncio
from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from tortoise.functions import Sum
from tortoise.queryset import QuerySet
from tortoise.transactions import in_transaction

from core import deps
from models import Item, Tag, User
from models.item import EnumType

item = APIRouter(tags=["Item相关"])
CurrentUser = Annotated[User, Depends(deps.get_current_user)]
BEIJING = timezone(timedelta(hours=8))


def ledger_time(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=BEIJING)
    return value.astimezone(BEIJING)


def period_items(
    current_user: CurrentUser, happened_after: datetime, happened_before: datetime
):
    start, end = ledger_time(happened_after), ledger_time(happened_before)
    if not timedelta(0) < end - start <= timedelta(days=366):
        raise HTTPException(400, "结束时间须晚于开始时间，时间间隔不能超过366天")
    return Item.filter(
        user=current_user,
        happen_at__gte=start.astimezone(UTC),
        happen_at__lt=end.astimezone(UTC),
    )


Period = Annotated[QuerySet[Item], Depends(period_items)]


def primary_tag(entry: Item):
    # Legacy rows may have multiple tags. Count the amount once, consistently with the list.
    return min(
        (
            tag
            for tag in entry.tags
            if tag.kind == entry.kind and tag.user_id == entry.user_id
        ),
        key=lambda tag: tag.pk,
        default=None,
    )


def resource(entry: Item):
    tag = primary_tag(entry)
    return {
        "id": entry.pk,
        "amount": float(entry.amount),
        "kind": entry.kind,
        "happen_at": entry.happen_at,
        "tags": [tag] if tag else [],
    }


@item.get("/items", summary="Item 列表")
async def item_list(
    base_filter: Period,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    page: Annotated[int, Query(ge=1)] = 1,
):
    items, count = await asyncio.gather(
        base_filter.offset((page - 1) * limit)
        .limit(limit)
        .order_by("-happen_at", "-id")
        .prefetch_related("tags"),
        base_filter.count(),
    )
    return {
        "pager": {"count": count, "page": page, "per_page": limit},
        "resources": [resource(entry) for entry in items],
    }


class BalanceOut(BaseModel):
    expenses: float
    income: float
    balance: float


@item.get("/items/balance", summary="收支", response_model=BalanceOut)
async def items_balance(base_filter: Period):
    rows = (
        await base_filter.annotate(total=Sum("amount"))
        .group_by("kind")
        .values("kind", "total")
    )
    totals = {row["kind"]: Decimal(str(row["total"])) for row in rows}
    income = totals.get("income", Decimal(0))
    expenses = totals.get("expenses", Decimal(0))
    return {"income": income, "expenses": expenses, "balance": income - expenses}


class DayGroup(BaseModel):
    happen_at: str
    amount: float


class TagGroup(BaseModel):
    tag_id: int | None
    tag: dict[str, str]
    amount: float


class SummaryOut(BaseModel):
    groups: list[DayGroup | TagGroup]
    total: float


@item.get("/items/summary", summary="收支统计", response_model=SummaryOut)
async def summary(
    base_filter: Period,
    kind: EnumType = EnumType.income,
    group_by: Literal["tag_id", "happen_at"] = "tag_id",
):
    query = base_filter.filter(kind=kind)
    if group_by == "happen_at":
        days = defaultdict(Decimal)
        for when, amount in await query.values_list("happen_at", "amount"):
            days[ledger_time(when).date().isoformat()] += amount
        return {
            "groups": [{"happen_at": day, "amount": days[day]} for day in sorted(days)],
            "total": sum(days.values()),
        }

    amounts = defaultdict(Decimal)
    labels = {None: {"name": "未分类", "sign": "x"}}
    for entry in await query.prefetch_related("tags"):
        tag = primary_tag(entry)
        key = tag.pk if tag else None
        if tag:
            labels[key] = {"name": tag.name, "sign": tag.sign}
        amounts[key] += entry.amount
    groups = [
        {"tag_id": key, "tag": labels[key], "amount": amount}
        for key, amount in amounts.items()
    ]
    return {
        "groups": sorted(groups, key=lambda group: group["amount"], reverse=True),
        "total": sum(amounts.values()),
    }


class ItemModel(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    tag_ids: list[int] = Field(default_factory=list, max_length=1)
    kind: EnumType
    happen_at: datetime

    @field_validator("happen_at")
    @classmethod
    def normalize_time(cls, value: datetime) -> datetime:
        return ledger_time(value).astimezone(UTC)


@item.post("/items", summary="新增item")
async def item_create(item_form: ItemModel, user: CurrentUser):
    async with in_transaction():
        tag = None
        if item_form.tag_ids:
            tag = (
                await Tag.filter(
                    pk=item_form.tag_ids[0], user=user, kind=item_form.kind.value
                )
                .select_for_update()
                .first()
            )
            if not tag:
                raise HTTPException(422, "标签不存在或与收支类型不符，请重新选择")
        entry = await Item.create(
            user=user, **item_form.model_dump(exclude={"tag_ids"})
        )
        if tag:
            await entry.tags.add(tag)
        await entry.fetch_related("tags")
        return {"resource": resource(entry)}
