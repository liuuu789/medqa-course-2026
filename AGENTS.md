# AGENTS.md

## 项目
- 名称：第6章_基于数据挖掘的医药问答系统
- 形态：课程/演示项目，同一题目两个独立方案并行实现，互不依赖
- 方案 A（知识图谱）：`medqa-kg/` — MongoDB 7.0 + Neo4j 5.26 Community + FastAPI + 自训练 NER/意图模型
- 方案 B（向量 RAG）：`medqa-rag/` — Qdrant + Ollama `qwen3-embedding:0.6b` + MongoDB 7.0 + FastAPI + 在线 OpenAI 兼容 LLM
- 初始化日期：2026-11-13

## 技术约束
- Python 3.11（宿主机 venv 与容器 `python:3.11-slim` 一致）
- 依赖只写下限；验收机执行 `pip freeze > requirements.lock.txt`
- 图库用官方 `neo4j` driver，禁止 `py2neo`；所有写操作参数化 Cypher
- 配置只从 `config.py` 读，禁止在代码里散落连接串与模型路径
- 固定 tag：`mongo:7.0`、`neo4j:5.26-community`；`qdrant` / `ollama` 上线前锁 tag
- 备份默认 `BACKUP_DRY_RUN=true`，推送前必须过敏感扫描
- 外部密钥只放 `.env`（不入库、不进镜像）

## 不在范围内
- 方案 A：向量库、大语言模型、在线生成 API、GPU 直通、Redis、py2neo
- 方案 B：本地 4B/27B 生成模型、GPU 直通、LlamaIndex/LangChain、sparse 编码、rerank、Redis、Neo4j

## 常用命令
- 起服务：`.\up.ps1`（Windows）/ `./up.sh`（macOS）
- 验证：`.\verify.ps1 | Tee-Object "logs\verify-$(Get-Date -Format yyyyMMdd-HHmm).log"`
- 宿主 venv：`medqa-kg\.venv\Scripts\Activate.ps1`、`medqa-rag\.venv\Scripts\Activate.ps1`

## 约定
- 中文注释，标识符英文
- 命令统一在 Trae 内置终端执行
- Windows 用 PowerShell 5 语法
