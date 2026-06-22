# 汽车金融 CRM — 完整审计报告

> 审计日期：2026-06-18

---

## 一、项目概述

**汽车金融 CRM**（又名"数字区域经理看板"）是一个 AI 驱动的潜在客户管理系统，专为汽车金融（品牌A / 东风品牌C / 东风品牌B / 东风品牌D）打造。通过对话式 AI 与客户互动，提取金融画像，匹配合适的贷款方案，并通过管理看板向区域经理展示所有潜在客户及 AI 生成的洞察。

---

## 二、技术栈

| 层 | 技术 | 用途 |
|---|---|---|
| AI 编排 | **LangGraph** + MemorySaver | 有状态多节点 Agent，checkpoint 持久化会话 |
| 大模型 | **DeepSeek** (`deepseek-chat`) | 对话(t=0.8) + 画像提取(t=0.2) + 推荐方案生成(t=0.8) |
| 向量检索 | **通义千问** `text-embedding-v4` | RAG 语义匹配车型产品，余弦相似度排序 |
| 后端 | **FastAPI** + uvicorn :8000 | 唯一后端，AI 对话 + 看板 API |
| 数据库 | **SQLite** `crm.db` | 2 张表：`leads`(17列) + `products`(11列) |
| 前端 | 原生 HTML/CSS/JS | `chat.html`(对话) + `CRM-dashboard.html`(看板 SPA) |
| 产品数据 | **openpyxl** 解析 .xlsx | 2 个 Excel 文件 → 65 条产品记录，18 款车型 |

---

## 三、文件清单

| 文件 | 行数 | 角色 |
|---|---|---|
| `agent.py` | 364 | AI 引擎核心：4 节点 + 条件路由 + RAG 产品匹配 + 画像状态保护 |
| `app.py` | 273 | FastAPI 唯一后端：8 个 API 端点 + 数据库初始化 + 画像持久化 |
| `chat.html` | ~260 | AI 对话前端：折叠推荐卡片 + markdown 渲染 + 快捷回复 |
| `CRM-dashboard.html` | ~350 | 管理看板 SPA：3 页面(线索列表/客户画像/AI 分析中心) |
| `product_loader.py` | 215 | Excel 产品解析器：openpyxl 读取 + 合并单元格处理 + 月供计算 |
| `sync_products.py` | 64 | 产品同步脚本：xlsx → SQLite `products` 表 |
| `.env` | 3 | 密钥配置：DeepSeek API Key + 通义千问 Key/URL |
| `crm.db` | - | SQLite 数据库文件 |

### 产品数据文件（`products/` 目录）

| 文件 | 内容 |
|---|---|
| `2026年5-6月东风品牌B金融产品清单.xlsx` | 东风品牌B贷款方案 |
| `2026年6月东风品牌C(常网)金融产品清单.xlsx` | 东风品牌C贷款方案 |
| `2026年6月品牌A执行文件.pdf` | 品牌A产品文件（PDF，未被解析） |

---

## 四、架构图

```
                              ┌─────────────────┐
                              │    DeepSeek      │
                              │  deepseek-chat   │
                              └────────┬────────┘
                                       │ HTTP
                                       ▼
┌──────────┐  HTTP     ┌────────────────────────────────────────┐
│  用户     │────────►│                                        │
│  chat    │◄────────│           FastAPI (app.py)              │
│  .html   │         │           port 8000                     │
└──────────┘         │                                        │
                     │  ┌──────────────────────────────────┐  │
┌──────────┐  HTTP   │  │   LangGraph Agent (agent.py)    │  │
│  经理     │───────►│  │                                  │  │
│  CRM-    │◄───────│  │  chat_agent                     │  │
│  dashboard│        │  │    → profile_extractor           │  │
│  .html   │         │  │    → [route_after_profile]      │  │
└──────────┘         │  │       ├─ recommend → recommend_  │  │
                     │  │       │              agent       │  │
                     │  │       └─ skip → suggestion_      │  │
                     │  │                  generator       │  │
                     │  │                    → END         │  │
                     │  │  + MemorySaver (状态检查点)      │  │
                     │  └──────────────┬───────────────────┘  │
                     │                 │                      │
                     │                 ▼                      │
                     │  ┌────────────────────────────┐        │
                     │  │   SQLite (crm.db)          │        │
                     │  │   - products (贷款产品)    │        │
                     │  │   - leads (客户线索)       │        │
                     │  └────────────────────────────┘        │
                     │                 ▲                      │
                     └─────────────────┼──────────────────────┘
                                       │
                             ┌─────────┴──────────┐
                             │  DashScope          │
                             │  Embeddings         │
                             │ (text-embedding-v4) │
                             │  RAG 产品向量匹配   │
                             └────────────────────┘

┌──────────────────────────────────────┐
│  product_loader.py + sync_products.py│
│                                      │
│  products/*.xlsx  ──►  SQLite        │
│  (Excel 产品清单)      products 表    │
└──────────────────────────────────────┘
```

### 数据流

```
【产品数据流】
  products/*.xlsx  ──(product_loader.py 解析)──►  Python dicts
  Python dicts     ──(sync_products.py 写入)──►  crm.db.products 表
  crm.db.products  ──(agent.py _load_products_from_db)──►  RAG 向量索引

【对话/线索数据流】
  用户消息  ──(chat.html POST /api/chat)──►  FastAPI app.py
    FastAPI ──(agent.invoke)──►  LangGraph StateGraph
      chat_agent:          DeepSeek 生成对话回复
      profile_extractor:   LLM 提取17字段画像JSON → 4层保护智能合并
      route_after_profile: 代码检测三要素(车型+首付+期限) → 推荐/跳过
      recommend_agent:     RAG匹配 + DeepSeek生成详细方案
      suggestion_generator: DeepSeek生成3条客户回复建议
    FastAPI ──(每轮 _save_profile)──►  crm.db.leads 表
    FastAPI ──(recommendation 非空)──►  UPDATE leads.recommendation

【看板数据流】
  CRM-dashboard.html ──(fetch /api/leads, /api/stats, 每5秒)──►  FastAPI
    FastAPI ──(SQLite 查询)──►  线索列表 + KPI 统计

```

---

## 五、数据库 Schema

### `leads` 表（客户线索）

| 列名 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `id` | INTEGER PK | autoincrement | 主键 |
| `chat_id` | TEXT UNIQUE | - | 会话标识符 |
| `name` | TEXT | '客户' | 客户姓名 |
| `intent_model` | TEXT | NULL | 意向车型，如"品牌AFree" |
| `budget` | TEXT | NULL | 预算范围，如"25-35万" |
| `monthly_income` | REAL | NULL | 月收入（万元） |
| `down_payment` | TEXT | NULL | 首付金额/比例，如"10万" |
| `loan_term_preference` | TEXT | NULL | 期望贷款期限，如"36期" |
| `risk_level` | TEXT | NULL | 风险等级: 低/中/高 |
| `confidence` | REAL | NULL | AI 置信度 0.0-1.0 |
| `key_needs` | TEXT | NULL | 关键需求简述 |
| `info_complete` | INTEGER | 0 | 信息完整标记 |
| `raw_json` | TEXT | NULL | LLM 提取的完整画像 JSON（含 age/occupation 等扩展字段） |
| `recommendation` | TEXT | NULL | AI 生成的推荐方案全文 |
| `status` | TEXT | 'new' | new / active / recommended / selected |
| `created_at` | TIMESTAMP | CURRENT_TIMESTAMP | 创建时间 |
| `updated_at` | TIMESTAMP | CURRENT_TIMESTAMP | 最后更新时间 |

### `products` 表（金融产品）

| 列名 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `id` | INTEGER PK | autoincrement | 主键 |
| `model` | TEXT NOT NULL | - | 车型名称 |
| `plan_name` | TEXT | NULL | 方案名称，如"DFYP-免息产品" |
| `down_payment` | TEXT | NULL | 首付比例，如"0%"、"15%" |
| `term` | INTEGER | NULL | 期限（月）：12/24/36/48/60 |
| `rate` | REAL | NULL | 年利率(%)，0=免息 |
| `monthly` | TEXT | NULL | 月供估算，如"约4166" |
| `price_range` | TEXT | NULL | 车辆价格区间 |
| `min_down` | TEXT | NULL | 最低首付比例 |
| `source_file` | TEXT | NULL | 来源 Excel 文件名 |
| `updated_at` | TIMESTAMP | CURRENT_TIMESTAMP | 更新时间 |

**当前数据：** 65 行，覆盖 18 款车型，来源 2 个 Excel 文件。

---

## 六、API 端点

### FastAPI（端口 8000）

| 方法 | 路径 | 请求体 | 响应 | 说明 |
|---|---|---|---|---|
| GET | `/` | - | HTML | CRM 看板页面 |
| GET | `/chat` | - | HTML | AI 对话页面 |
| POST | `/api/chat` | `{message, session_id}` | `{ok, session_id, response, profile, recommendation, suggestions}` | **主对话接口**，驱动整个 LangGraph |
| POST | `/api/recommend` | `{message, session_id}` | `{ok, recommendation, steps[{msg,pct}]}` | 独立推荐接口（带进度） |
| GET | `/api/leads` | - | `[{id, chat_id, name, intent_model, budget, confidence, status, recommendation, ...}]` | 线索列表（按更新时间降序） |
| GET | `/api/leads/{id}` | - | `{...全字段...}` | 单条线索详情 |
| GET | `/api/stats` | - | `{total_leads, today_new, avg_confidence}` | KPI 统计 |
| POST | `/api/demo/inject` | - | `{ok, injected:4}` | 注入 4 条演示数据 |
| GET | `/health` | - | `{status:"ok"}` | 健康检查 |

---

## 七、LangGraph Agent 详解

### 状态定义 (`CRMState`)

```python
class CRMState(TypedDict):
    messages: list           # LangChain 消息历史
    user_input: str          # 当前用户输入
    response: str            # AI 对话回复
    recommendation: str|None # 推荐方案文本
    profile: dict|None       # 客户画像 JSON
    suggestions: list|None   # 快捷回复建议
```

### 节点

#### 1. `chat_agent`（agent.py:247）
- **LLM：** DeepSeek, temperature=0.8
- **输入：** SYSTEM_PROMPT + 最近 30 条消息历史
- **输出：** `state["response"]` = AI 对话回复
- **副作用：** `state["recommendation"] = None`（清除上轮残留）

#### 2. `profile_extractor`（agent.py:255）
- **LLM：** DeepSeek, temperature=0.2
- **输入：** PROFILE_PROMPT + 最近 30 条消息历史
- **输出：** 17 字段 JSON 画像
- **合并策略（4 层保护）：**
  - L1: 旧 status=recommended/selected → 强制保留
  - L2: 新提取 key_info_collected=true → 保留
  - L3: 历史含系统标记 → 强制 recommended
  - L4 (兜底): 代码检测 intent_model+down_payment+loan_term 三要素齐全 → key_info=true, status→active

#### 3. `recommend_agent`（agent.py:292）
- **触发：** `route_after_profile` 返回 "recommend"
- **流程：** RAG 匹配产品 → DeepSeek 生成详细方案
- **副作用：** 写入系统标记消息到历史 + status="recommended"

#### 4. `suggestion_generator`（agent.py:314）
- **LLM：** DeepSeek, temperature=0.2
- **输出：** 3 条客户口吻的快捷回复建议

### 路由（agent.py:324）

```
route_after_profile(state):
  ├─ status = recommended/selected  →  "skip"
  ├─ 三要素代码检测齐全              →  "recommend"
  ├─ LLM key_info_collected = true  →  "recommend"
  └─ 否则                           →  "skip"
```

### Graph 结构

```
chat_agent → profile_extractor → [route_after_profile]
                                    ├─ recommend → recommend_agent ─┐
                                    └─ skip ────────────────────────→ suggestion_generator → END
```

### RAG 产品匹配 (`match_products`, agent.py:94)

1. 通义千问 `text-embedding-v4` 为 65 条产品生成向量索引
2. 用户画像（车型+需求+预算+期限）→ 嵌入向量
3. 余弦相似度排序 → Top 3 车型
4. 按用户期限偏好排序方案

---

## 八、前端页面

### `chat.html` — AI 对话

- **URL：** `/chat`
- **角色：** "小金"，深色奢华主题，香槟金配色
- **功能：**
  - 打字动画
  - 折叠推荐卡片（点击展开，默认显示"请查看您的专属产品！"）
  - Markdown → HTML 渲染（## / ### / - / ** / *）
  - 快捷回复按钮（LLM 生成）
  - 画像已生成徽章
  - 图片占位槽（+车型图 / +方案对比 / +更多）
- **API：** `POST /api/chat`
- **入门按钮：** 🚗 家庭用车 / 💰 15万预算 / 🏢 商务轿车

### `CRM-dashboard.html` — 管理看板 SPA

- **URL：** `/`
- **布局：** 左侧边栏 + 3 页面
- **页面 1 — 实时线索看板：**
  - 4 个 KPI 卡片（今日/活跃/总数/置信度）
  - 线索表格（客户→车型→预算→置信度条→状态→活跃时间）
  - 快速录入表单 + Demo 数据按钮
  - 每 5 秒自动刷新
- **页面 2 — 客户画像详情：**
  - 下拉选择线索
  - 基本信息（姓名/年龄/职业/车型/收入/风险）
  - 贷款信息（预算/首付/期限/置信度）
  - AI 推荐方案卡片（从 DB `recommendation` 字段渲染）
- **页面 3 — AI 分析中心：**
  - 平均转化意向 / 累计客户线索
  - 占位：转化漏斗 / 意图热力图 / 流失预警

---

## 九、关键设计决策

1. **单后端架构：** FastAPI(:8000) 统一处理 AI 对话 + 看板 API，无外部依赖
2. **代码层兜底检测：** 不依赖 LLM 判断三要素，直接代码检查 `intent_model + down_payment + loan_term_preference`，确保推荐可靠触发
3. **4 层状态保护：** profile_extractor 中老状态保护 + LLM 新提取保护 + 历史标记检测 + 代码兜底，防止状态回退
4. **RAG 语义匹配：** 通义千问 embedding 做中文语义级产品匹配，而非简单关键字
5. **每轮画像持久化：** 无论信息是否完整，每次对话都更新 DB，确保看板实时性
6. **折叠推荐卡：** 推荐方案默认折叠，用户主动点击展开，避免信息轰炸
7. **推荐内容裁剪：** 自动去除 LLM 开场白，只保留 `##` 起始的结构化方案

---

## 十、已知问题

| # | 问题 | 严重度 | 建议 |
|---|---|---|---|
| 1 | API 端点无认证，数据裸奔 | **高** | 加 JWT 或 API Key 验证 |
| 2 | `.env` 密钥在代码仓库中 | **高** | `.gitignore` 确保不提交 |
| 3 | 无 `requirements.txt`，新人无法安装依赖 | 中 | 生成 `pip freeze > requirements.txt` |
| 4 | LLM 推荐偶有幻觉（非东风品牌车型） | 低 | prompt 加强约束 |
| 5 | 产品数据中车型名含换行符/重复 | 低 | `product_loader.py` 清洗逻辑加强 |
| 6 | LLM 偶尔提取不到 name 字段 | 低 | 已有 raw_json 兜底，影响可控 |
| 7 | 品牌A PDF 文件未被解析 | 低 | 补充 PDF 解析或手动录入品牌A产品 |
