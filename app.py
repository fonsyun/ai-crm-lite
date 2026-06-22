"""
东风汽车金融 CRM — FastAPI 后端
LangGraph Agent 驱动 AI 对话 + 看板 API
"""
import json
import os
import uuid
import sqlite3

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from langchain_core.messages import HumanMessage

from agent import build_agent

app = FastAPI(title="东风汽车金融 CRM")
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crm.db")
agent = build_agent()


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            model TEXT NOT NULL,
            plan_name TEXT,
            down_payment TEXT,
            term INTEGER,
            rate REAL,
            monthly TEXT,
            price_range TEXT,
            min_down TEXT,
            source_file TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT UNIQUE,
            name TEXT DEFAULT '客户',
            intent_model TEXT, budget TEXT, monthly_income REAL,
            down_payment TEXT, loan_term_preference TEXT,
            risk_level TEXT, confidence REAL, key_needs TEXT,
            info_complete INTEGER DEFAULT 0, raw_json TEXT,
            recommendation TEXT,
            status TEXT DEFAULT 'new',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # 给旧表补 recommendation 列（如果不存在）
    try:
        conn.execute("ALTER TABLE leads ADD COLUMN recommendation TEXT")
    except:
        pass
    # 接管相关列
    try:
        conn.execute("ALTER TABLE leads ADD COLUMN takeover INTEGER DEFAULT 0")
    except:
        pass
    try:
        conn.execute("ALTER TABLE leads ADD COLUMN alert TEXT")
    except:
        pass
    # 接管消息表
    conn.execute("""
        CREATE TABLE IF NOT EXISTS takeover_msgs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()


init_db()


def _save_profile(session_id: str, profile: dict):
    print(f"[SAVE] session={session_id[:20]} name={profile.get('name','?')} model={profile.get('intent_model','?')} budget={profile.get('budget','?')} collected={profile.get('key_info_collected')}")
    try:
        conn = get_db()
        raw = json.dumps(profile, ensure_ascii=False)
        status = profile.get("status", "active")
        name = profile.get("name") or "客户"
        existing = conn.execute("SELECT id FROM leads WHERE chat_id=?",(session_id,)).fetchone()
        if existing:
            conn.execute("""UPDATE leads SET name=?,intent_model=?,budget=?,monthly_income=?,
                down_payment=?,loan_term_preference=?,risk_level=?,confidence=?,key_needs=?,
                info_complete=?,raw_json=?,status=?,updated_at=CURRENT_TIMESTAMP
                WHERE chat_id=?""", (
                name, profile.get("intent_model",""),
                profile.get("budget",""), profile.get("monthly_income"),
                profile.get("down_payment",""), profile.get("loan_term_preference",""),
                profile.get("risk_level",""), profile.get("confidence",0),
                profile.get("key_needs",""),
                1 if profile.get("info_complete") else 0, raw, status,
                session_id))
        else:
            conn.execute("INSERT INTO leads (chat_id,name,intent_model,budget,monthly_income,down_payment,loan_term_preference,risk_level,confidence,key_needs,info_complete,raw_json,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                session_id, name, profile.get("intent_model",""),
                profile.get("budget",""), profile.get("monthly_income"),
                profile.get("down_payment",""), profile.get("loan_term_preference",""),
                profile.get("risk_level",""), profile.get("confidence",0),
                profile.get("key_needs",""),
                1 if profile.get("info_complete") else 0, raw, status))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[save err] {e}")


# ============================================================
# Pages
# ============================================================
@app.get("/", response_class=HTMLResponse)
def dashboard():
    return open("CRM-dashboard.html", encoding="utf-8").read()


@app.get("/chat", response_class=HTMLResponse)
def chat_page():
    return open("chat.html", encoding="utf-8").read()


# ============================================================
# Chat
# ============================================================
class ChatRequest(BaseModel):
    message: str
    session_id: str = ""

@app.post("/api/chat")
def chat(body: ChatRequest):
    user_input = body.message.strip()
    session_id = body.session_id or str(uuid.uuid4())

    if not user_input:
        return {"ok": False, "error": "empty message"}

    # 检查是否被接管
    conn = get_db()
    takeover_row = conn.execute("SELECT takeover FROM leads WHERE chat_id=?", (session_id,)).fetchone()
    conn.close()
    if takeover_row and takeover_row[0]:
        # 接管模式：客户消息存入消息表，等待经理回复
        conn = get_db()
        conn.execute("INSERT INTO takeover_msgs (chat_id, role, content) VALUES (?,'customer',?)",
                     (session_id, user_input))
        conn.commit()
        conn.close()
        return {"ok": True, "session_id": session_id, "response": "", "takeover": True}

    config = {"configurable": {"thread_id": session_id}}
    state = agent.get_state(config)
    prev = state.values.get("messages", []) if state and state.values else []

    result = agent.invoke({
        "messages": prev + [HumanMessage(content=user_input)],
        "user_input": user_input,
    }, config)

    response = result.get("response", "")
    profile = result.get("profile")

    # 每轮都更新画像到看板（实时）—— 即使只有部分信息
    if profile and isinstance(profile, dict):
        _save_profile(session_id, profile)
        print(f"[profile] {profile.get('name','客户')} | {profile.get('intent_model','--')} | key_info={profile.get('key_info_collected')}")

    # 满意度/转人工检测：每次对话后检查客户情绪
    try:
        from agent import llm_strict
        alert_prompt = """判断客户是否表现出不满意或要求转人工。只输出"是"或"否"。

客户消息：""" + user_input + """

出现以下情况输出"是"：
- 明确要求转人工、找真人、找经理
- 表达强烈不满、愤怒、失望（如"太差了""没用""烦死了""能不能换人"）
- 多次说"不懂""不明白""算了""随便吧"
其他情况输出"否"。"""
        alert_resp = llm_strict.invoke([HumanMessage(content=alert_prompt)])
        if alert_resp.content and alert_resp.content.strip().startswith("是"):
            conn = get_db()
            conn.execute("UPDATE leads SET alert='客户情绪异常，建议人工介入', updated_at=CURRENT_TIMESTAMP WHERE chat_id=? AND alert IS NULL", (session_id,))
            conn.commit()
            conn.close()
            print(f"[ALERT] session={session_id[:20]} 触发满意度预警")
    except Exception as e:
        print(f"[alert err] {e}")

    # 如果本轮生成了推荐方案，同步写入 DB
    recommendation = result.get("recommendation")
    if recommendation:
        try:
            conn = get_db()
            conn.execute("UPDATE leads SET recommendation=?, updated_at=CURRENT_TIMESTAMP WHERE chat_id=?",
                         (recommendation, session_id))
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[save rec err] {e}")

    return {"ok": True, "session_id": session_id, "response": response,
            "profile": profile,
            "recommendation": recommendation,
            "suggestions": result.get("suggestions", [])}


@app.post("/api/recommend")
def recommend(body: ChatRequest):
    """独立推荐接口——返回进度信息"""
    import time
    steps = []
    t0 = time.time()

    steps.append({"msg": "读取产品数据库...", "pct": 10})
    from agent import get_products
    products = get_products()
    steps.append({"msg": f"加载 {len(products)} 个车型", "pct": 30})

    steps.append({"msg": "向量搜索匹配车型...", "pct": 50})
    from agent import match_products, _init_embeddings
    _init_embeddings()
    config = {"configurable": {"thread_id": body.session_id}}
    # 用全局 agent 实例读取 state，不能 new 一个（MemorySaver 不一样）
    state = agent.get_state(config)
    p = state.values.get("profile", {}) if state and state.values else {}

    products_text = match_products(p)
    steps.append({"msg": "生成推荐方案...", "pct": 80})

    if products_text:
        from agent import RECOMMEND_PROMPT, PROMOTIONS, llm
        from langchain_core.messages import HumanMessage
        prompt = RECOMMEND_PROMPT.format(
            profile=json.dumps(p, ensure_ascii=False, indent=2),
            products=products_text, promos=PROMOTIONS)
        rec = llm.invoke([HumanMessage(content=prompt)])
        # 把推荐方案存到看板
        conn = get_db()
        conn.execute("UPDATE leads SET recommendation=?, status='recommended', updated_at=CURRENT_TIMESTAMP WHERE chat_id=?", (rec.content, body.session_id))
        conn.commit()
        conn.close()
        steps.append({"msg": f"完成 ({time.time()-t0:.1f}s)", "pct": 100})
        return {"ok": True, "recommendation": rec.content, "steps": steps}

    return {"ok": False, "error": "not ready"}


# ============================================================
# 人工接管
# ============================================================
class TakeoverRequest(BaseModel):
    session_id: str
    message: str = ""

@app.post("/api/takeover/start")
def takeover_start(body: TakeoverRequest):
    """客户经理接管会话，AI 停止回复"""
    conn = get_db()
    conn.execute("UPDATE leads SET takeover=1, updated_at=CURRENT_TIMESTAMP WHERE chat_id=?", (body.session_id,))
    conn.commit()
    conn.close()
    return {"ok": True}

@app.post("/api/takeover/stop")
def takeover_stop(body: TakeoverRequest):
    """客户经理结束接管，AI 恢复"""
    conn = get_db()
    conn.execute("UPDATE leads SET takeover=0, updated_at=CURRENT_TIMESTAMP WHERE chat_id=?", (body.session_id,))
    conn.commit()
    # 清空接管消息
    conn = get_db()
    conn.execute("DELETE FROM takeover_msgs WHERE chat_id=?", (body.session_id,))
    conn.commit()
    conn.close()
    return {"ok": True}

@app.get("/api/takeover/messages/{chat_id}")
def takeover_messages(chat_id: str):
    """客户轮询：获取经理发送的消息"""
    conn = get_db()
    rows = conn.execute(
        "SELECT id, role, content, created_at FROM takeover_msgs WHERE chat_id=? ORDER BY id",
        (chat_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]

@app.post("/api/takeover/send")
def takeover_send(body: TakeoverRequest):
    """经理发送消息给客户"""
    conn = get_db()
    conn.execute("INSERT INTO takeover_msgs (chat_id, role, content) VALUES (?,'manager',?)",
                 (body.session_id, body.message))
    conn.commit()
    conn.close()
    return {"ok": True}

@app.post("/api/takeover/suggestions")
def takeover_suggestions(body: TakeoverRequest):
    """根据客户最后一条消息，给经理生成智能回复建议"""
    conn = get_db()
    row = conn.execute(
        "SELECT content FROM takeover_msgs WHERE chat_id=? AND role='customer' ORDER BY id DESC LIMIT 1",
        (body.session_id,)).fetchone()
    conn.close()
    if not row:
        return {"ok": True, "suggestions": ["请耐心等待，正在为您查询~", "收到您的消息，马上回复您", "感谢您的耐心，我马上处理"]}

    customer_msg = row[0]
    try:
        from agent import llm_strict
        from langchain_core.messages import HumanMessage
        sug_prompt = """你是东风汽车金融的资深客户经理。客户刚才发来了一条消息，你需要快速回复。请生成3条适合直接发给客户的回复，用客服口吻，自然亲切，20字以内。

客户消息：""" + customer_msg + """

回复原则：
1. 优先安抚客户情绪，让客户感到被重视
2. 如果能直接回答就简洁回答
3. 如果需要查询就说"正在查询"
4. 严禁问句，必须是陈述句或安抚语

输出JSON：{"suggestions": ["回复1", "回复2", "回复3"]}"""
        resp = llm_strict.invoke([HumanMessage(content=sug_prompt)])
        r = json.loads(resp.content) if resp.content else {}
        return {"ok": True, "suggestions": r.get("suggestions", [])}
    except Exception as e:
        print(f"[tk sug err] {e}")
        return {"ok": True, "suggestions": ["收到您的消息，马上处理~", "请稍等，正在为您查询", "感谢您的反馈，已记录"]}

@app.post("/api/takeover/dismiss_alert")
def dismiss_alert(body: TakeoverRequest):
    """经理确认预警，清除alert"""
    conn = get_db()
    conn.execute("UPDATE leads SET alert=NULL, updated_at=CURRENT_TIMESTAMP WHERE chat_id=?", (body.session_id,))
    conn.commit()
    conn.close()
    return {"ok": True}

@app.get("/api/takeover/status/{chat_id}")
def takeover_status(chat_id: str):
    """查询接管状态"""
    conn = get_db()
    row = conn.execute("SELECT takeover FROM leads WHERE chat_id=?", (chat_id,)).fetchone()
    conn.close()
    return {"takeover": bool(row and row[0])}


# ============================================================
# Dashboard APIs
# ============================================================
@app.get("/api/leads")
def get_leads():
    conn = get_db()
    rows = conn.execute("""SELECT id,chat_id,name,intent_model,budget,confidence,status,
        recommendation,takeover,alert,created_at,updated_at,
        CAST((julianday('now')-julianday(updated_at))*86400 AS INTEGER) AS seconds_ago
        FROM leads ORDER BY updated_at DESC""").fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/api/leads/{lead_id}")
def get_lead(lead_id: int):
    conn = get_db()
    row = conn.execute("SELECT * FROM leads WHERE id=?",(lead_id,)).fetchone()
    conn.close()
    if not row: raise HTTPException(404, "not found")
    return dict(row)


@app.get("/api/stats")
def get_stats():
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    today = conn.execute("SELECT COUNT(*) FROM leads WHERE date(created_at)=date('now')").fetchone()[0]
    avg = conn.execute("SELECT AVG(confidence) FROM leads WHERE confidence>0").fetchone()[0] or 0
    conn.close()
    return {"total_leads": total, "today_new": today, "avg_confidence": round(avg*100,1)}


@app.post("/api/demo/inject")
def demo_inject():
    demos = [
        {"name":"张先生","intent_model":"岚图FREE","budget":"25-35万","monthly_income":2.5,"down_payment":"8万","loan_term_preference":"36个月","risk_level":"低","confidence":0.88,"key_needs":"家庭用车","info_complete":True},
        {"name":"李女士","intent_model":"东风马赫M9","budget":"40-50万","monthly_income":4.0,"down_payment":"15万","loan_term_preference":"48个月","risk_level":"低","confidence":0.92,"key_needs":"商务出行","info_complete":True},
        {"name":"王先生","intent_model":"问界M7","budget":"30-40万","monthly_income":3.0,"down_payment":"10万","loan_term_preference":"36个月","risk_level":"中","confidence":0.81,"key_needs":"犹豫中","info_complete":False},
        {"name":"陈小姐","intent_model":"岚图FREE","budget":"20-30万","monthly_income":1.8,"down_payment":"5万","loan_term_preference":"36个月","risk_level":"中","confidence":0.79,"key_needs":"首次购车","info_complete":False},
    ]
    conn = get_db()
    conn.execute("DELETE FROM leads")
    for p in demos:
        conn.execute("""INSERT OR REPLACE INTO leads (chat_id,name,intent_model,budget,monthly_income,down_payment,loan_term_preference,risk_level,confidence,key_needs,info_complete,raw_json,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'active')""",
            (f"demo_{p['name']}", p['name'], p['intent_model'], p['budget'], p['monthly_income'],
             p['down_payment'], p['loan_term_preference'], p['risk_level'], p['confidence'],
             p['key_needs'], 1 if p['info_complete'] else 0, json.dumps(p, ensure_ascii=False)))
    conn.commit()
    conn.close()
    return {"ok": True, "injected": len(demos)}


@app.get("/health")
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    print("Dongfeng CRM (FastAPI + LangGraph) -> http://localhost:8000")
    uvicorn.run(app, host="0.0.0.0", port=8000)
