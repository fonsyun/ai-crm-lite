"""
产品同步工具
把 products/ 文件夹里的 Excel 一键导入 SQLite
用法：python sync_products.py          # 全量刷新
      python sync_products.py --merge  # 追加（不删旧数据）
"""
import sqlite3, os, sys, glob, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from product_loader import load_all

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crm.db")
MERGE = "--merge" in sys.argv

conn = sqlite3.connect(DB)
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

if not MERGE:
    conn.execute("DELETE FROM products")
    print("[sync] Cleared old products")

products = load_all()
if not products:
    print("[sync] No product files found in products/")
    sys.exit(1)

count = 0
for p in products:
    model = p["model"]
    for plan in p.get("plans", []):
        conn.execute(
            "INSERT INTO products (model, plan_name, down_payment, term, rate, monthly, price_range, min_down, source_file) VALUES (?,?,?,?,?,?,?,?,?)",
            (model, plan.get("name",""), plan.get("down",""),
             plan.get("term",0), plan.get("rate",0), plan.get("monthly",""),
             p.get("price_range",""), p.get("min_down",""),
             os.path.basename(p.get("_file","")))
        )
        count += 1
    # 即使没有 plans，也存一条车型记录
    if not p.get("plans"):
        conn.execute(
            "INSERT INTO products (model, price_range, min_down, source_file) VALUES (?,?,?,?)",
            (model, p.get("price_range",""), p.get("min_down",""),
             os.path.basename(p.get("_file","")))
        )
        count += 1

conn.commit()
conn.close()
print(f"[sync] Done: {count} rows, {len(products)} models")
print(f"[sync] No restart needed — agent reads DB live")
