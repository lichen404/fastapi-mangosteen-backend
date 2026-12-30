import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from tortoise.transactions import in_transaction

from core import deps
from models import Item, Tag, User
from schemas import Tag_Pydantic, TagIn_Pydantic

CurrentUser = Annotated[User, Depends(deps.get_current_user)]
tag = APIRouter(tags=["标签相关"])


@tag.get("/tags/{pk}", summary="查询标签")
async def get_tag(pk: int, current_user: CurrentUser):
    record = await Tag.get_or_none(pk=pk, user=current_user)
    if not record:
        raise HTTPException(404, "标签不存在")
    data = await Tag_Pydantic.from_tortoise_orm(record)
    return {"resource": data}


@tag.get(
    "/tags",
    summary="标签列表",
)
async def item_list(
    kind: Literal["expenses", "income"],
    current_user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    page: Annotated[int, Query(ge=1)] = 1,
):
    skip = (page - 1) * limit
    base_filter = Tag.filter(user=current_user, kind=kind)
    tags, count = await asyncio.gather(
        Tag_Pydantic.from_queryset(
            base_filter.offset(skip).limit(limit).order_by("-id")
        ),
        base_filter.count(),
    )
    return {
        "pager": {"count": count, "page": page, "per_page": limit},
        "resources": tags,
    }


async def save_tag(user: User, form: TagIn_Pydantic, pk: int | None = None) -> Tag:
    name = form.name.strip()
    if not name:
        raise HTTPException(422, "标签名不能为空")
    if not form.kind:
        raise HTTPException(422, "请选择收支类型")

    async with in_transaction():
        # Lock a row that exists even for the user's first tag. Existing duplicate
        # names and their ledger entries must remain intact.
        await User.filter(pk=user.pk).select_for_update().get()
        tags = Tag.filter(user=user, kind=form.kind)
        current = None
        if pk is not None:
            current = await tags.filter(pk=pk).select_for_update().first()
            if not current:
                raise HTTPException(404, "标签不存在")

        if current is None or current.name.strip() != name:
            names = await tags.values_list("name", flat=True)
            if any(existing.strip() == name for existing in names):
                raise HTTPException(409, "该收支类型下已存在同名标签")

        if current is None:
            return await Tag.create(user=user, kind=form.kind, name=name, sign=form.sign)
        current.name = name
        current.sign = form.sign
        await current.save(update_fields=["name", "sign", "updated_at"])
        return current


@tag.post("/tags", summary="新增标签")
async def tag_create(tag_from: TagIn_Pydantic, user: CurrentUser):
    record = await save_tag(user, tag_from)
    return {"resource": await Tag_Pydantic.from_tortoise_orm(record)}


@tag.put("/tags/{pk}", summary="编辑标签")
async def tag_update(pk: int, tag_form: TagIn_Pydantic, user: CurrentUser):
    await save_tag(user, tag_form, pk)
    return JSONResponse(status_code=200, content="")


@tag.delete("/tags/{pk}", summary="删除标签")
async def tag_delete(pk: int, user: CurrentUser, with_items: bool = False):
    async with in_transaction():
        tag_record = await Tag.filter(pk=pk, user=user).select_for_update().first()
        if not tag_record:
            raise HTTPException(404, "标签不存在")
        if with_items:
            ids = await tag_record.items.all().values_list("id", flat=True)
            if ids:
                await Item.filter(user=user, id__in=ids).delete()
        await tag_record.delete()
    return JSONResponse(status_code=200, content="")
