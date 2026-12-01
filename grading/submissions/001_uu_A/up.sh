#!/bin/sh
set -eu
cd "$(dirname "$0")"
test -f .env || { echo "请按 NOTES.md 创建并配置本地 .env"; exit 1; }
project_name=$(printenv COMPOSE_medqa_a_NAME || echo "medqa_a")
exec docker compose -p "$project_name" up -d --build --wait
