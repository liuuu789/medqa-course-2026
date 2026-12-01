# 方案 B 运行说明

当前先完善系统，不做正式提交。验收评分依据为指定的 D1–D7 文档。

## 环境与配置
Python 3.11、Docker Desktop；Windows 使用 WSL2。
所有命令在 Trae 内置终端运行。config.py 是唯一运行配置入口。
新环境将 .env.example 复制为 .env，填入连接与认证配置；已有 .env 时跳过复制。
模板只有键名，空值采用配置默认值。真实 .env 不提交、不打包。
B 必须填写 LLM_BASE_URL、LLM_API_KEY、LLM_MODEL，故障态不能算正常问答通过。

## Windows
在方案目录执行：
    .\up.ps1 -ProjectName medqa_本地编号
    .\verify.ps1
    .\.venv\Scripts\python.exe acceptance.py --runtime
没有宿主 venv 可进入容器执行：
    docker compose -p medqa_本地编号 exec -T api python acceptance.py --runtime
宿主 venv 需用 Python 3.11 创建并安装 requirements.txt。

## macOS
在方案目录执行：
    COMPOSE_PROJECT_NAME=medqa_本地编号 sh up.sh
    sh verify.sh
    python3 acceptance.py --runtime
macOS 尚未实测；缺该平台日志不能算跨平台通过。
本地默认端口 8001；A/B 串行验收，Docker 对外端口见 compose。
验证恢复使用 down 再 up，不加 -v；加 -v 会删除数据库卷。

## 同步和审核
目录监听、API、定时同步共用带锁幂等入口。
完整疾病 HTML 放入 data/inbox/。KB_REQUIRE_REVIEW=true 时进入 kb_pending，不进入检索。
POST /admin/kb/review/{doc_id} 批准并同步。
logs/kb_sync.log 记录 scanned/added/skipped/failed/elapsed_ms。
需要实际验证新实体热更新及修改文件旧索引替换，不能只看返回的 added 数。

## 备份
默认 BACKUP_DRY_RUN=true，敏感扫描包含待备份 JSONL，命中即拦截。
排除真实 .env、权重、模型卷、数据库卷、原始问句日志。
历史备份包未重写，不能当作整改后证据。
私有仓库与 Deploy Key 尚未验证；本轮不推送。
配置代码、词典、语料、题库/切块导出与仅含计数的日志摘要会进入备份包。

## 手机与 APP
/mobile 是移动 H5；尚需真实 APP 壳及设备运行证据。
PWA 在手机局域网通常需要受信 HTTPS，HTTP IP 不保证可安装。
网页六区块存在也不等于手机安装和 APP 测试已通过。

## 验收边界
acceptance.py 明确输出 PENDING 并返回非零，不冒称全量 PASS。
原文引用 S1–S4 却未定义四个独立编号，需要评卷人明确映射。
Docker 引擎本轮初查未启动，尚缺容器冷启动、恢复、故障注入和真实性能证据。
缺 macOS、手机、APP、Trae 全程及私有仓库回滚证据。
B 首次 CPU 全量编码历史记录约 90 分钟，必须解决统一环境 10 分钟复现门槛。
A 的 token F1=1.0 来自同模板切分，不能替代独立问句实体级评测。
现有语料是教学模拟资料，不能当作已经核验的权威医疗来源。


## 在线LLM配置
在Trae终端进入medqa-rag目录：
    .\.venv\Scripts\python.exe configure_llm.py
输入服务商兼容API地址和模型名，密钥使用隐藏输入，只写本地.env。
没有密钥会退出，不编造或写入占位密钥。不要在聊天、截图或命令行参数中放密钥。
重启API后验证：
    .\.venv\Scripts\python.exe configure_llm.py --check
连接测试会发送一条最小“连接成功”请求；不发送医疗问句或患者资料。


## DeepSeek当前预设（2026-11-19核对官方文档）
地址：https://api.deepseek.com
模型：deepseek-flash
thinking.type=disabled，由LLM_THINKING集中配置，避免短答案预算被思考内容耗尽。
服务商地址和模型名已写入本机.env；真实密钥没有生成、显示或替换。
在Trae终端运行（只需隐藏输入密钥，保存后自动验证）：
    .\.venv\Scripts\python.exe configure_llm.py --key-only --verify
官方依据：https://api-docs.deepseek.com/quick_start/agent_integrations/
请求字段：https://api-docs.deepseek.com/api/create-chat-completion/


## 权威模式（2026-11-19）
默认KB_USE_AUTHORITY=true。A只查询kb_scope=authoritative且active的图关系；
B只检索med_authority_v1中source_checked资料，实体过滤降级仍保留来源过滤。
原11235条模拟语料及旧向量集合保留，默认问答不混用模拟知识。
已登记WHO的高血压、糖尿病、季节性流感、哮喘、偏头痛、癫痫六篇中文资料，摘编26个段落；
这是小规模来源可追溯基线，不声称已覆盖所有疾病。
运行python -m kb.authority首次核对并导入；重复运行验证幂等；
python -m kb.authority --refresh重新抓取，锚点变化则阻止发布并要求复核。
GET /admin/sources查看URL、发布时间、获取时间、哈希、核对者及临床审查状态。
POST /admin/sources/sync同步登记资料。目录中的未知HTML不能自动成为权威事实，
需登记可信原文、填写结构化摘编与锚点后再核对发布。
A四类基础模板可用；其余五类在权威模式下未覆盖则明确empty，属于待扩展验收。
权威页面公开可访问不等于允许任意商业再发布，许可链接随来源登记保存。
网页已展示原文链接与版本；mobile/android为APP源码，仍需SDK构建与真实设备验收。
