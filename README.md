# 介绍
>仿 [山竹记账全栈版](https://xiedaimala.com/courses/89c07499-0174-40e3-81ce-a9eca822de40) Rails后端
使用(Python): FastAPI + Tortoise ORM + PostgreSQL (原先为 SQLite, 已迁移支持 Postgres)  



## 功能清单
- [x] 登录
- [x] 发送验证码
- [x] 添加标签
- [x] 删除标签
- [x] 修改标签
- [x] item 新增
- [x] item 查询
- [x] 图表接口

## 优化
- [x] 利用 redis 实现验证码过期清除
- [x] 数据库金额字段优化为 Decimal
- [x] 统计接口性能优化 (数据库聚合)

## 接口文档地址
[文档](http://123.57.27.189:3000/docs)

## Docker 部署 (使用 Postgres + Redis)
1. 安装Docker-compose
2. `git clone https://github.com/lichen404/fastapi-mangosteen-backend.git`
3. `cd fastapi-mangosteen-backend`
4. 创建 .env 文件
  ```bash
  SECRET_KEY=secret
  MAIL_FROM=your-account@qq.com
  MAIL_PASSWORD=qq邮箱申请的smtp授权码
  # Compose 内的后端通过服务名连接数据库。本机直接运行后端时改为 localhost。
  POSTGRES_HOST=postgres
  POSTGRES_PORT=5432
  POSTGRES_DB=mangosteen
  POSTGRES_USER=mangosteen
  POSTGRES_PASSWORD=mangosteen
  ```
5. 执行 `docker-compose up -d --build`
   > 容器会等待 PostgreSQL 就绪，执行 `aerich upgrade`，成功后再启动服务。
6. 访问 http://localhost:3000/docs

### 本地开发使用 Postgres
直接在本机运行后端时，可设置环境变量或在 `.env` 中添加：
```bash
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
POSTGRES_DB=mangosteen
POSTGRES_USER=mangosteen
POSTGRES_PASSWORD=mangosteen
```
### 迁移 (Aerich)
新建或更新本地 PostgreSQL 数据库时，在后端根目录运行
```bash
poetry run aerich upgrade
```
之后模型变更：
```bash
poetry run aerich migrate
poetry run aerich upgrade
```

### 邮件耗时

登录页发送验证码时，后端优先使用 QQ SMTP 的 465 端口，建连失败时改用 587 STARTTLS。发件账号需要能使用 QQ SMTP。每个进程最多保留一个空闲连接，120 秒后释放。日志中用同一个请求 ID 关联 Redis 耗时 `redis_ms`、连接准备耗时 `setup_ms` 和 SMTP 提交耗时 `send_ms`。返回成功表示 SMTP 已接受邮件，实际收件时间取决于邮件投递。

### 前端对接
访问 `http://localhost:3000/openapi.json` 获取接口文档，可将其保存为 `openapi.json` 提供给前端 Copilot 使用。



