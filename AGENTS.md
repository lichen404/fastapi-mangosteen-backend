# 山竹记账后端

本文件适用于本仓库。以下命令均在仓库根目录执行。

## 代码入口

- `main.py` 启动 Uvicorn。`api/__init__.py` 创建 FastAPI 应用，管理 Redis 和邮件连接的生命周期、限流、CORS 和异常处理。`api/v1/__init__.py` 汇总 `api/v1/endpoints/` 下的路由，对外前缀为 `/api/v1`。
- `models/` 放 Tortoise ORM 模型，`schemas/` 放共享 Pydantic 模型。端点也有专用请求和响应模型。应用配置见 `core/config.py`，PostgreSQL（asyncpg）连接和 Aerich 配置入口见 `settings.py`。

## 修改约定

- 通过 `core/deps.py` 的 `get_current_user` 解析 Bearer JWT 中的 `user_id`。账目和标签的读写都要限定当前用户，包括按 ID 查找关联对象。
- 邮箱验证码登录沿用 `mail.py` 和 `login.py` 的流程。保留 SlowAPI 限流、Redis 五分钟有效期、失败次数限制和原子单次消费。用 `aiosmtplib` 发送失败时只清理本次验证码。
- 沿用中文接口说明和错误提示。分页返回 `pager` 和 `resources`，单条资源用 `resource`，登录、余额和统计各有响应结构。FastAPI 的 `HTTPException` 由应用包装为 `error`。改接口时核对 `/openapi.json` 和实际响应。
- 金额输入为正数，最多两位小数。计算用 `Decimal`，保留现有响应的数字类型。余额为 `income` 减 `expenses`。参考 `item.py` 的 `Sum` 聚合和 `prefetch_related("tags")`，避免逐条查库。
- 复用 `ledger_time` 和 `period_items`。按北京时间解释无时区输入和划分日期，转 UTC 查询，含起点、不含终点，跨度须大于零且不超过 366 天。
- 新账目最多关联一个同用户、同收支类型的标签。历史多标签数据沿用 `primary_tag`，列表和统计每笔只计一次。保留写入事务及标签校验。

## 开发与验证

- 使用 Python 3.12 和 Poetry，运行 `poetry install`。按配置准备本地环境变量、PostgreSQL 和 Redis，运行 `poetry run python main.py`，开发模式默认热重载。
- 运行 `poetry run python -m unittest discover -s tests -v`。账本测试用内存 SQLite，邮件测试模拟 SMTP。Redis 集成测试仅在设置 `TEST_REDIS_URL` 时运行，使用隔离的测试实例。涉及 PostgreSQL 特有行为时另在开发库验证。
- 改表结构时在开发库执行 `poetry run aerich migrate`，检查 `migrations/models/` 的变更后再执行 `poetry run aerich upgrade`。已有 Aerich 配置，无需重新初始化。容器的 `init.sh` 依赖镜像中的迁移文件。

## 边界

只改任务涉及的后端文件。不要输出或提交 `.env`、令牌、验证码和邮件凭据。未经明确要求，不改部署配置、不操作生产库、不部署。

## 指引维护

- 当项目架构、技术栈、目录结构、开发测试命令或长期开发约定发生变化时，在同一任务中核对实际代码与配置，并同步更新本仓库的 AGENTS.md。普通功能增删或临时任务细节不必记录；仅更新发生变化的长期指引，保留其他仍适用的规则。
