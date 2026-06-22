"""
产品知识库加载器 v2
适配东风金融产品清单真实格式（合并单元格 + 万元系数 + 车型映射）
"""
import json, os, re, glob

PRODUCTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "products")


def _fill_merge(ws) -> list[list]:
    """处理 openpyxl 合并单元格：把合并区域的值向下/右填充"""
    rows = [[cell.value for cell in row] for row in ws.iter_rows()]
    for merge in ws.merged_cells.ranges:
        r0, r1 = merge.min_row - 1, merge.max_row - 1
        c0, c1 = merge.min_col - 1, merge.max_col - 1
        val = rows[r0][c0]
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                if rows[r][c] is None:
                    rows[r][c] = val
    return rows


def load_from_excel(filepath: str) -> dict:
    """解析东风金融产品清单 Excel，返回 {model_name: [plans]}"""
    import openpyxl
    wb = openpyxl.load_workbook(filepath, data_only=True)

    # 1. 读取车型映射表（第二个 sheet）
    model_map = {}  # code -> full_name
    for sn in wb.sheetnames:
        if sn != wb.sheetnames[0]:
            ws2 = wb[sn]
            for row in ws2.iter_rows(min_row=2, values_only=True):
                if row[1] and row[2]:
                    code = str(row[1]).strip()
                    name = str(row[2]).strip()
                    model_map[code] = name

    # 2. 读取产品清单（第一个 sheet）
    ws = wb.worksheets[0]
    rows = _fill_merge(ws)
    if len(rows) < 3:
        return {}

    # 找表头行（含"产品类型"或"适用车型"）
    header_row = None
    for i, r in enumerate(rows):
        if r and any(str(c or "").strip() in ("产品类型", "适用车型") for c in r):
            header_row = i
            break
    if header_row is None:
        return {}

    headers = [str(h).strip() if h else "" for h in rows[header_row]]

    # 列索引
    def col(*names):
        for i, h in enumerate(headers):
            if any(n in h for n in names):
                return i
        return -1

    col_model = col("适用车型")
    col_prod = col("产品名称")
    col_min_down = col("车身最低首付")
    col_term = col("融资期限")
    col_rate = col("产品利率", "租息率")
    col_cust_rate = col("客户年化利率")
    col_monthly = col("万元系数")
    col_range = col("融资范围")

    products = {}  # model -> {info, plans}

    for row in rows[header_row + 1:]:
        if not row or len(row) < max(col_model, col_rate, col_term) + 1:
            continue

        model_code = str(row[col_model] or "").strip()
        if not model_code:
            continue

        # 车型代码 → 全名
        model_name = model_map.get(model_code, model_code)

        # 利率（优先客户实际利率，没有则用产品利率）
        rate_raw = row[col_cust_rate] if col_cust_rate >= 0 else None
        if rate_raw is None or str(rate_raw).strip() in ("", "-", "0", "0.0"):
            rate_raw = row[col_rate] if col_rate >= 0 else 0
        rate = _parse_rate(str(rate_raw))

        # 期限
        term_raw = row[col_term] if col_term >= 0 else 0
        try:
            term = int(float(str(term_raw)))
        except:
            term = 0
        if term == 0:
            continue

        # 首付（小数 0.15 → "15%"）
        down_raw = row[col_min_down] if col_min_down >= 0 else 0
        try:
            down_num = float(str(down_raw))
            if down_num < 1:
                down = f"{int(down_num * 100)}%"
            else:
                down = f"{int(down_num)}%"
        except:
            down = str(down_raw or "").strip()

        # 月供（万元系数 → 月供估算）
        monthly_raw = row[col_monthly] if col_monthly >= 0 else None
        if monthly_raw:
            try:
                x = float(str(monthly_raw))
                # 万元系数 × 贷款万元 → 月供。贷款金额按价格区间中值 50% 估
                monthly = f"约{int(x * 10)}"  # 贷10万为例
            except:
                monthly = str(monthly_raw)
        else:
            monthly = ""

        # 产品名称
        prod_name = str(row[col_prod] or "").strip() if col_prod >= 0 else ""

        # 融资范围
        price_range = str(row[col_range] or "").strip() if col_range >= 0 else ""

        if model_name not in products:
            products[model_name] = {
                "model": model_name,
                "price_range": price_range,
                "min_down": down,
                "terms": [],
                "plans": [],
            }

        products[model_name]["terms"].append(term)
        products[model_name]["terms"] = sorted(set(products[model_name]["terms"]))

        plan = {
            "name": prod_name,
            "down": down,
            "term": term,
            "rate": rate,
            "monthly": monthly,
        }
        if plan["name"] and plan not in products[model_name]["plans"]:
            products[model_name]["plans"].append(plan)

    # 保留所有方案（含免息 rate=0）
    for m in products:
        products[m]["plans"] = products[m]["plans"][:8]  # 最多保留8个方案

    return products


def load_all() -> list[dict]:
    """加载 products/ 下所有文件，合并"""
    all_catalog = {}

    for f in sorted(glob.glob(os.path.join(PRODUCTS_DIR, "*"))):
        ext = os.path.splitext(f)[1].lower()
        fname = os.path.basename(f)
        if ext in (".xlsx", ".xls"):
            try:
                result = load_from_excel(f)
                for v in result.values():
                    v["_file"] = fname
                all_catalog.update(result)
                total_plans = sum(len(v["plans"]) for v in result.values())
                print(f"[loader] {os.path.basename(f)} -> {len(result)} models, {total_plans} plans")
            except Exception as e:
                import traceback
                print(f"[loader] Error {os.path.basename(f)}: {e}")
                traceback.print_exc()
        elif ext == ".json":
            try:
                data = json.load(open(f, encoding="utf-8"))
                for p in data:
                    all_catalog[p["model"]] = p
                print(f"[loader] {os.path.basename(f)} -> {len(data)} products")
            except Exception as e:
                print(f"[loader] Error {os.path.basename(f)}: {e}")

    if not all_catalog:
        return []

    return list(all_catalog.values())


def load_all_flat() -> list[dict]:
    """加载为 agent.py 的 PRODUCTS 格式"""
    return load_all()


def _parse_rate(s: str) -> float:
    """解析利率：'4.5%' → 4.5, '0.072' → 7.2, '前2年4.6%后3年8%' → 4.6"""
    s = str(s).strip()
    nums = re.findall(r'(\d+\.?\d*)\s*%?', s)
    if nums:
        for n in nums:
            v = float(n)
            if 1 < v < 20:   # 百分比形式，如 4.5
                return v
            if 0.001 < v < 1:  # 小数形式，如 0.072 → 7.2%
                return round(v * 100, 2)
    return 0


if __name__ == "__main__":
    products = load_all()
    print(f"\nTotal: {len(products)} models loaded")
    for p in products[:5]:
        print(json.dumps(p, ensure_ascii=False, indent=2)[:400])
