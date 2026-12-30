#!/bin/bash
set -euo pipefail

echo "应用数据库迁移..."
poetry run aerich upgrade
echo "启动应用..."
exec poetry run python main.py
