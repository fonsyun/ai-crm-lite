"""
汽车金融 AI Agent v2.1（修复版）
修复内容：
- profile_extractor 改为智能合并 + 多层状态保护
- 推荐一次后不会再重复触发
- PROFILE_PROMPT 加强状态保留指令
"""

import json, re, os, sqlite3, numpy as np
from typing import TypedDict, Literal
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver
from langchain_openai import ChatOpenAI
from langchain_community.embeddings import DashScopeEmbeddings
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage

# ============================================================
# 从 .env 加载密钥
# ============================================================
def _load_env():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())
_load_env()

API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
QWEN_KEY = os.environ.get("QWEN_EMBEDDING_KEY", "")
QWEN_EMB_URL = os.environ.get("QWEN_EMBEDDING_URL", "")

# ============================================================
# State
# ============================================================
class CRMState(TypedDict):
    messages: list
    user_input: str
    response: str
    recommendation: str | None
    profile: dict | None
    suggestions: list | None

llm = ChatOpenAI(model="deepseek-chat", api_key=API_KEY, base_url="https://api.deepseek.com/v1", temperature=0.8)
llm_strict = ChatOpenAI(model="deepseek-chat", api_key=API_KEY, base_url="https://api.deepseek.com/v1", temperature=0.2)

# ============================================================
# DB 读取产品
# ============================================================
def _load_products_from_db() -> list[dict]:
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crm.db")
    try:
        conn = sqlite3.connect(db_path)
        rows = conn.execute("SELECT model, plan_name, down_payment, term, rate, monthly, price_range, min_down FROM products ORDER BY model, term").fetchall()
        conn.close()
        if not rows: return []
        products = {}
        for r in rows:
            m = r[0]
            if m not in products:
                products[m] = {"model": m, "price_range": r[6] or "", "min_down": r[7] or "", "plans": [], "terms": []}
            if r[1]:
                products[m]["plans"].append({"name": r[1], "down": r[2] or "", "term": r[3] or 0, "rate": r[4] or 0, "monthly": r[5] or ""})
                if r[3] and r[3] not in products[m]["terms"]:
                    products[m]["terms"].append(r[3])
        return list(products.values())
    except Exception as e:
        print(f"[agent] DB error: {e}")
        return []

def get_products(): return _load_products_from_db()

# ============================================================
# RAG 向量匹配 — 通义千问 text-embedding-v4 + 文件缓存
# ============================================================
_embeddings = None
_emb_vectors = None
_emb_products = None
_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_emb_cache.pkl")

def _products_hash() -> str:
    """计算产品数据指纹，数据变了就重新生成"""
    import hashlib
    raw = json.dumps(get_products(), ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode()).hexdigest()

def _init_embeddings():
    global _embeddings, _emb_vectors, _emb_products
    if _embeddings is not None: return

    phash = _products_hash()
    # 尝试从磁盘缓存加载
    try:
        import pickle
        if os.path.exists(_CACHE_FILE):
            with open(_CACHE_FILE, "rb") as f:
                cache = pickle.load(f)
            if cache.get("hash") == phash:
                _embeddings = DashScopeEmbeddings(dashscope_api_key=QWEN_KEY, model="text-embedding-v4")
                _emb_vectors = cache["vectors"]
                _emb_products = cache["products"]
                print(f"[RAG] 从缓存加载，{len(_emb_vectors)} 个车型向量")
                return
    except Exception as e:
        print(f"[RAG] 缓存加载失败: {e}")

    # 重新生成
    print(f"[RAG] 生成新向量索引，{len(get_products())} 个车型...")
    _embeddings = DashScopeEmbeddings(dashscope_api_key=QWEN_KEY, model="text-embedding-v4")
    _emb_vectors = []
    _emb_products = {}
    for p in get_products():
        desc = "; ".join([f"{pl['name']} {pl['term']}期" for pl in p.get("plans", [])[:3]])
        text = f"{p['model']} | 价格{p['price_range']} | 首付{p['min_down']} | {desc}"
        _emb_vectors.append((p["model"], _embeddings.embed_query(text)))
        _emb_products[p["model"]] = p

    # 写缓存
    try:
        import pickle
        with open(_CACHE_FILE, "wb") as f:
            pickle.dump({"hash": phash, "vectors": _emb_vectors, "products": _emb_products}, f)
        print(f"[RAG] 缓存已保存 → {_CACHE_FILE}")
    except Exception as e:
        print(f"[RAG] 缓存写入失败: {e}")

def match_products(profile: dict) -> str:
    """车型关键词优先匹配 + embedding 兜底"""
    _init_embeddings()
    model = profile.get("intent_model", "")
    needs = profile.get("key_needs", "")
    budget = profile.get("budget", "")
    term = profile.get("loan_term_preference", "")

    # 第一步：关键词匹配车型名，提取数字/英文/中文关键词
    all_products = {p["model"]: p for p in get_products()}
    keyword_matches = []
    if model:
        # 提取用户说的车型关键词
        keywords = re.findall(r'[一-鿿]+|[a-zA-Z0-9]+', model)
        for prod_name in all_products:
            score = sum(1 for kw in keywords if kw.lower() in prod_name.lower())
            if score > 0:
                keyword_matches.append((prod_name, score))
        keyword_matches.sort(key=lambda x: x[1], reverse=True)

    # 第二步：有精确匹配 → 只用匹配到的车型
    if keyword_matches:
        candidates = [m for m, s in keyword_matches[:5]]
        # 对匹配到的车型做 embedding 排序
        query = f"{model} {needs} 预算{budget} {term}"
        q_vec = np.array(_embeddings.embed_query(query))
        ranked = []
        for cn in candidates:
            vec = None
            for m, v in _emb_vectors:
                if m == cn: vec = v; break
            if vec is not None:
                e = np.array(vec)
                sim = np.dot(q_vec, e) / (np.linalg.norm(q_vec) * np.linalg.norm(e) + 1e-8)
                ranked.append((cn, sim))
            else:
                ranked.append((cn, 0.5))
        ranked.sort(key=lambda x: x[1], reverse=True)
        scored = [(m, s) for m, s in ranked]
    else:
        # 第三步：没有关键词匹配 → 纯 embedding
        query = f"{model} {needs} 预算{budget} {term}"
        q_vec = np.array(_embeddings.embed_query(query))
        scored = []
        for m, v in _emb_vectors:
            e = np.array(v)
            scored.append((m, np.dot(q_vec, e) / (np.linalg.norm(q_vec) * np.linalg.norm(e) + 1e-8)))
        scored.sort(key=lambda x: x[1], reverse=True)

    # 输出结果：客户明确说了首付就用客户的，不说才用产品默认
    customer_down = profile.get("down_payment", "")
    lines = []
    for model_name, score in scored[:3]:
        if score < 0.3 and model and not keyword_matches: continue
        p = _emb_products.get(model_name)
        if not p: continue
        lines.append(f"\n**{p['model']}** | 售价{p['price_range']} | 最低首付{p['min_down']}")
        plans = p.get("plans", [])
        if term:
            try:
                t = int(''.join(filter(str.isdigit, str(term))) or '0')
                plans = sorted(plans, key=lambda pl: abs(pl["term"] - t) if pl["term"] else 999)
            except: pass
        for i, pl in enumerate(plans[:4]):
            r = f"{pl['rate']}%" if pl.get("rate", 0) > 0 else "免息"
            show_down = customer_down if customer_down else pl['down']
            lines.append(f"  {i+1}. {pl['name']} | 首付{show_down} | {pl['term']}期 | {r} | 月供{pl['monthly']}")

    if not lines:
        available = [p["model"] for p in get_products()[:8]]
        return f"未匹配到车型。可用产品：{', '.join(available)}"
    return "\n".join(lines)

PROMOTIONS = "2026年6月：品牌AFree限时降息至3.8%(36期)；品牌D01首付降至5%起；置换享0.5%利率优惠；团购3台以上VIP利率。"

# ============================================================
# JSON 提取
# ============================================================
def extract_json(text: str) -> dict | None:
    for pat in [r'\{[^{}]*"name"[^{}]*\}', r'\{[^{}]*"intent_model"[^{}]*\}', r'\{.*?\}']:
        m = re.search(pat, text, re.DOTALL)
        if m:
            try: return json.loads(m.group(0))
            except: pass
    return None

# ============================================================
# Prompts（已修复）
# ============================================================
SYSTEM_PROMPT = """你是"小金"，汽车金融智能顾问。

**工作流程**：
1. 优先快速收集三个关键信息：意向车型、首付能力、期望分期数
2. 三个关键信息齐了 → 说一句"正在为您匹配方案..."然后立刻接着问客户个人信息（姓名、年龄、职业、收入、购车用途），不要在"匹配方案"这句话上结束，方案推荐由系统后台自动完成，你只需要继续收集信息
3. 不要等方案生成，直接继续聊
4. 车型只围绕汽车品牌（品牌A、东风品牌C、东风品牌B、东风品牌D）

**严格规则**：
- 关键信息齐了后绝对不要再问车型/首付/期限，只收集个人信息（姓名、手机号、年龄、职业、收入、用途）
- 每轮对话都要提至少一个具体问题引导客户继续聊
- 保持对话自然，像真人销售顾问"""

RECOMMEND_PROMPT = """你是汽车金融贷款顾问。下方产品数据是从数据库RAG搜索的真实在售方案，你必须逐字照抄其中的数字，禁止自己编造任何利率、首付、月供。

客户画像：{profile}
真实产品数据（只能从这里选方案，数字原样复制）：{products}
当月促销：{promos}

输出结构：

## 客户画像分析
2-3句总结客户需求。

## 推荐方案
从上方产品数据中选2-3个最匹配的方案：

### 方案一：<车型> <方案名称>
- **车型**：复制产品数据中的model
- **首付**：复制down | **期限**：复制term期 | **利率**：复制rate
- **月供**：复制monthly
- **推荐理由**：1-2句

（方案二、方案三同上格式）


## 下一步
引导客户选择

**数字来源规则（违反即错误）：**
- 车型、利率、月供：从上方产品数据原样复制，没有就写"详询顾问"
- 首付：如果客户画像中明确给出了首付金额，优先用客户说的；客户没提才用产品数据
- 期限：优先匹配客户偏好的期限，找不到接近的再推荐其他期限
- 严禁捏造任何数字。**"""

# ==================== 已加强保护指令 ====================
PROFILE_PROMPT = """从对话中提取客户画像，只输出一个JSON对象（不要```标记，不要任何解释）。

JSON格式：{{"name":"","phone":"","age":"","occupation":"","intent_model":"","budget":"","monthly_income":0,"down_payment":"","loan_term_preference":"","risk_level":"低/中/高","confidence":0.0,"key_needs":"","info_complete":false,"key_info_collected":false,"selected_plan":"","status":"new"}}

字段说明：
- name: 客户姓名，没提到就空字符串
- phone: 手机号，没提到就空字符串
- age: 年龄，没提到就空字符串
- occupation: 职业，没提到就空字符串
- intent_model: 意向车型（品牌AFree/东风品牌C/东风品牌B/东风品牌D等），没提到就空字符串
- budget: 预算范围，如"25-35万"，没提到就空字符串
- monthly_income: 月收入数字（万），如2.5，没提到就0
- down_payment: 首付金额，如"10万"，没提到就空字符串
- loan_term_preference: 期望贷款期限，如"36期"或"36个月"，没提到就空字符串
- risk_level: 根据收入稳定性判断 "低"/"中"/"高"
- confidence: 信息完整度 0.0-1.0
- key_needs: 购车用途或关键需求简述
- info_complete: 姓名+车型+预算 都有则为 true
- key_info_collected: 车型+首付+期限 三项都有则为 true
- selected_plan: 空字符串
- status: "new"(首次对话)/"active"(跟进中)/"recommended"(已推方案)/"selected"(已选方案)

示例：
客户说"我想买品牌AFree，首付8万，分36期" → intent_model:"品牌AFree", down_payment:"8万", loan_term_preference:"36期", key_info_collected:true, status:"active"

对话：
{history}"""

SUGGESTION_PROMPT = """你是正在咨询汽车金融的客户。只看最近两轮对话，生成3条你最可能回复的简短消息。

**核心规则：**
1. **只看小金最后一条消息里问了什么，只回答那些问题，严禁主动提及小金没问的内容。**
2. 小金问个人情况，就只答个人情况；小金问购车贷款，就只答购车贷款
3. 购车贷款相关时，车型仅限东风旗下：品牌A、东风品牌B、东风品牌D、东风品牌C
4. 3条回复给不同选择方向，每条25字以内，陈述语气

示例——
小金问："您叫什么名字？今年多大？做什么工作？"
→ [
  "我叫张伟，今年32岁，在深圳做IT。",
  "李娜，28岁，在一家设计公司上班。",
  "王磊，35岁，自己做点小生意。"
]

小金问："您看中哪个方案？首付多少？打算分几期？"
→ [
  "比较喜欢方案一限时降息那个，首付10%，分24期。",
  "首付10万没问题，你帮我推荐个车型，分2年还。",
  "分36期，首付你觉得多少合适，车型都行。"
]
输出格式：严格只输出JSON
{{"suggestions": ["回复1", "回复2", "回复3"]}}

最近对话：
{history}"""

# ============================================================
# Nodes（已修复）
# ============================================================
def _history(state, n=30):
    return "\n".join([("客户:" if isinstance(m, HumanMessage) else "小金:") + str(m.content)
                       for m in state["messages"][-n:]])

def chat_agent(state: CRMState) -> CRMState:
    # 每轮新消息进来，清掉上一轮的推荐，防止残留
    state["recommendation"] = None
    msgs = [SystemMessage(content=SYSTEM_PROMPT)] + state["messages"][-30:]
    resp = llm.invoke(msgs)
    state["response"] = resp.content
    # 把小金的回复写入消息历史，后续节点（suggestion等）才能读到
    state["messages"].append(resp)
    return state

# ==================== 已修复：智能合并 + 多层保护 ====================
def profile_extractor(state: CRMState) -> CRMState:
    history_text = _history(state)
    resp = llm_strict.invoke([
        HumanMessage(content=PROFILE_PROMPT.format(history=history_text))
    ])
    new_profile = extract_json(resp.content) or {}
    old_profile = state.get("profile") or {}

    # 智能合并
    merged = {**old_profile, **new_profile}

    # 保护机制0（预提取）：从最新用户消息直接正则抓三要素，填补LLM遗漏
    last_user_msg = ""
    for m in reversed(state["messages"]):
        if isinstance(m, HumanMessage):
            last_user_msg = m.content
            break
    # 车型匹配：从产品库加载已知车型，在最新消息中查找
    if not merged.get("intent_model"):
        try:
            known = get_products()
            for p in known:
                m = p.get("model", "")
                if m and m in last_user_msg:
                    merged["intent_model"] = m
                    break
        except:
            pass
    # 首付匹配：数字+万 或 百分比
    if not merged.get("down_payment"):
        dm = re.search(r'(\d+[\d.]*\s*万)|(首付\s*\d+[\d.]*)|(\d+[\d.]*\s*%)', last_user_msg)
        if dm: merged["down_payment"] = dm.group(0).replace('首付','').strip()
    # 期限匹配：数字+期/个月/年
    if not merged.get("loan_term_preference"):
        tm = re.search(r'(\d+\s*期)|(\d+\s*个?\s*月)|(\d+\s*年)', last_user_msg)
        if tm: merged["loan_term_preference"] = tm.group(0).strip()

    # 保护机制1：一旦进入 recommended/selected，强制保留
    if old_profile.get("status") in ("recommended", "selected"):
        merged["status"] = old_profile["status"]
        merged["key_info_collected"] = True

    # 保护机制2：新提取明确为 True 时保留
    if new_profile.get("key_info_collected") is True:
        merged["key_info_collected"] = True

    # 保护机制3：历史中出现推荐标记，强制设为 recommended
    history_text = _history(state)
    if "[系统已为客户生成贷款方案]" in history_text:
        merged["status"] = "recommended"
        merged["key_info_collected"] = True

    # 保护机制4（兜底）：代码层面直接检测三要素是否齐全，不依赖LLM判断
    if (merged.get("intent_model") and merged.get("down_payment")
            and merged.get("loan_term_preference")):
        merged["key_info_collected"] = True
        # 状态自动升级：new → active（除非已经是 recommended/selected）
        if merged.get("status") not in ("recommended", "selected"):
            merged["status"] = "active"

    state["profile"] = merged
    return state

def recommend_agent(state: CRMState) -> CRMState:
    p = state.get("profile", {})
    products = match_products(p)
    if products:
        prompt = RECOMMEND_PROMPT.format(
            profile=json.dumps(p, ensure_ascii=False, indent=2),
            products=products, promos=PROMOTIONS)
        rec = llm.invoke([HumanMessage(content=prompt)])
        state["recommendation"] = rec.content

        # 写入系统标记消息
        state["messages"].append(AIMessage(
            content="[系统已为客户生成贷款方案，请继续自然收集客户身份信息，不再重复推荐产品]"
        ))
        
        # 强制标记状态（双重保险）
        if state.get("profile"):
            state["profile"]["status"] = "recommended"
            state["profile"]["key_info_collected"] = True

    return state

def suggestion_generator(state: CRMState) -> CRMState:
    # 只取小金最后一句话，不喂客户消息防止带偏
    clean = [m for m in state["messages"] if not (isinstance(m, AIMessage) and m.content.startswith("[系统"))]
    last_ai = [m for m in clean if not isinstance(m, HumanMessage)]
    if not last_ai: last_ai = clean[-1:]
    def _strip_md(text):
        return re.sub(r'\*\*|__|\*|_|#{1,6}\s*|`', '', str(text))
    stripped = _strip_md(last_ai[-1].content)
    short_history = "小金:" + stripped
    prompt = SUGGESTION_PROMPT.format(history=short_history)
    resp = llm_strict.invoke([HumanMessage(content=prompt)])
    r = extract_json(resp.content)
    state["suggestions"] = r.get("suggestions", []) if r else []
    return state

# ============================================================
# Routing（已增强兜底）
# ============================================================
def route_after_profile(state: CRMState) -> str:
    p = state.get("profile", {})

    # 已推过 → 跳过
    if p.get("status") in ("recommended", "selected"):
        return "skip"

    # 代码层面兜底检测三要素（不依赖 LLM 的 key_info_collected 判断）
    has_model = bool(p.get("intent_model"))
    has_down = bool(p.get("down_payment"))
    has_term = bool(p.get("loan_term_preference"))
    if has_model and has_down and has_term:
        return "recommend"

    # LLM 判断
    if p.get("key_info_collected"):
        return "recommend"
    return "skip"

# ============================================================
# 独立推荐函数（保持不变）
# ============================================================
def run_recommend(session_id: str) -> str | None:
    """独立推荐函数——/api/recommend 调用，不阻塞对话"""
    config = {"configurable": {"thread_id": session_id}}
    agent = build_agent()
    state = agent.get_state(config)
    if not state or not state.values:
        return None
    p = state.values.get("profile", {})
    if not p or not p.get("key_info_collected"):
        return None
    products = match_products(p)
    if not products:
        return None
    prompt = RECOMMEND_PROMPT.format(
        profile=json.dumps(p, ensure_ascii=False, indent=2),
        products=products, promos=PROMOTIONS)
    rec = llm.invoke([HumanMessage(content=prompt)])
    return rec.content

# ============================================================
# Build
# ============================================================
def build_agent():
    g = StateGraph(CRMState)
    g.add_node("chat_agent", chat_agent)
    g.add_node("profile_extractor", profile_extractor)
    g.add_node("recommend_agent", recommend_agent)  # 保留节点定义，但不接入主流程
    g.add_node("suggestion_generator", suggestion_generator)
    g.set_entry_point("chat_agent")
    g.add_edge("chat_agent", "profile_extractor")
    # 推荐不再阻塞对话——前端收到画像后单独调 /api/recommend
    g.add_edge("profile_extractor", "suggestion_generator")
    g.add_edge("suggestion_generator", END)
    return g.compile(checkpointer=MemorySaver())