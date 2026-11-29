# -*- coding: utf-8 -*-
"""浙江/杭州职位规范化：把省考·国考·事业编三种官方表式归一到引擎条件树。

红线不变：无法判定 → UNCERTAIN/manual_review，绝不假阳性 PASS。
- 省考专业栏带学历层次前缀（「研究生所学专业要求为：…」），按前缀锁定目录层次；
- 事业编专业栏以「；」分隔、具体专业带「专业」后缀，清洗后走同一引擎；
- 年龄/性别/政治面貌/现有身份/基层年限等独立栏 → 显式条件叶子；
- 英语四六级按学历分层的要求 → 人工确认（引擎不做条件分支）。
"""
import re
from app.pipeline.cond_extract import extract_conditions, split_items, _num

STAGE_OF = {"研究生": "1", "本科": "2", "专科": "3"}
MAJOR_PREFIX = re.compile(r"(研究生|本科|专科)所学专业要求为[：:]")
AGE_BASE = re.compile(r"(?:18|22|25)?至([0-9]{2})周岁|([0-9]{2})周岁(?:以下|及以下)")
AGE_RELAX = re.compile(r"放宽至([0-9]{2})周岁")
GENDER_FIX = re.compile(r"(?:要求|限)(男性|女性)")
CLAUSE_NUM = re.compile(r"(?<![\d])\d{1,2}[.、．](?!\d)")


def _strip_numbering(text):
    """去掉「1.」「2、」等条款序号，避免干扰子句识别。"""
    return CLAUSE_NUM.sub("", text)
CET_CONDITIONAL = re.compile(r"本科[^。；]{0,25}四级[^。；]{0,35}研究生[^。；]{0,25}六级")


def load_catalog_xlsx(path):
    """官方《浙江省公务员录用考试专业参考目录》→ [(层次, 门类, 大类, [专业名])]（保序去重）。"""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    order, bucket = [], {}
    for r in ws.iter_rows(values_only=True):
        if not r or len(r) < 5 or not r[1] or str(r[1]).strip() not in STAGE_OF:
            continue
        stage = str(r[1]).strip()
        menlei, dalei, name = str(r[2] or "").strip(), str(r[3] or "").strip(), str(r[4] or "").strip()
        if not dalei or not name:
            continue
        key = (stage, dalei)
        if key not in bucket:
            bucket[key] = {"menlei": menlei, "names": []}
            order.append(key)
        if name not in bucket[key]["names"]:
            bucket[key]["names"].append(name)
    return [(k[0], bucket[k]["menlei"], k[1], bucket[k]["names"]) for k in order]


def seed_catalog(db, entries, province="zhejiang", years=(2026, 2027)):
    """合成代码与江苏同构：层次(1位)+大类序号(3位)+专业序号(2位)，前缀即祖先关系。"""
    from app.models import MajorCatalog
    n_cls = n_major = 0
    for year in years:
        idx_of = {}
        for stage, menlei, dalei, names in entries:
            key = (stage, dalei)
            if key not in idx_of:
                idx_of[key] = len([k for k in idx_of if k[0] == stage]) + 1
            cls_code = f"{STAGE_OF[stage]}{idx_of[key]:03d}"
            db.add(MajorCatalog(province=province, year=year, code=cls_code,
                                name=dalei, level="专业类", parent_code=None))
            n_cls += 1
            for j, name in enumerate(names, start=1):
                db.add(MajorCatalog(province=province, year=year, code=f"{cls_code}{j:02d}",
                                    name=name, level="专业", parent_code=cls_code))
                n_major += 1
    db.commit()
    return n_cls, n_major


def parse_major_req(raw):
    """省考/国考专业栏 → (清洗后文本, 强制层次 or None)。多前缀混合 → None+complex。"""
    t = str(raw or "").strip()
    prefixes = MAJOR_PREFIX.findall(t)
    if not prefixes:
        return t, None
    if len(set(prefixes)) > 1:
        # 多层次的代码都保留：合成代码首位即层次，画像专业按自身层次定位，不会跨层误配
        return MAJOR_PREFIX.sub("", t).strip("：: 、"), "all"
    stage = STAGE_OF[prefixes[0]]
    return MAJOR_PREFIX.sub("", t).strip("：: 、"), stage


def sydw_major_clean(raw):
    """事业编专业栏：「法学理论专业；法律专业；法学类」→「法学理论、法律、法学类」。"""
    items = []
    for it in split_items(str(raw or "")):
        it = it.strip()
        if not it:
            continue
        if not it.endswith("类") and it.endswith("专业"):
            it = it[:-2]
        if it and it not in items:
            items.append(it)
    return "、".join(items)


def parse_age(raw):
    """年龄栏 → (上限 or None, 放宽提示 or None)。无法解析返回 (None, None) 由调用方转人工。"""
    t = str(raw or "")
    if not t.strip() or "不限" in t:
        return None, None
    m = AGE_BASE.search(t)
    base = int(m.group(1) or m.group(2)) if m else None
    relax = AGE_RELAX.search(t)
    note = f"特定人群年龄可放宽至{relax.group(1)}周岁（需人工确认适用条件）" if relax else None
    return base, note


def _strip_certs(children, names):
    children[:] = [c for c in children
                   if not (c.get("field") == "cert" and c.get("value") in names)]


def extract_zhejiang(row, catalog):
    """row 需含 _kind: shengkao/guokao/sydw。返回 (cond_tree, risk_flags, service_years)。"""
    kind = row.get("_kind", "shengkao")
    risks = []
    major_raw = row.get("major_req") or ""
    forced = None
    if kind == "sydw":
        major_clean = sydw_major_clean(major_raw)
    else:
        major_clean, forced = parse_major_req(major_raw)
    # 层次锁定：用合成学历栏驱动 parse_major 的层次过滤
    edu_for_major = re.sub(r"本科或(?:硕士)?研究生", "本科及以上", str(row.get("edu_req") or ""))
    if forced in ("1", "2", "3"):
        edu_for_major = {"1": "硕士研究生", "2": "本科", "3": "大专"}[forced]
    elif forced == "all":
        edu_for_major = "不限"

    remark = GENDER_FIX.sub(r"\1", _strip_numbering(str(row.get("remark") or "")))
    remark = re.sub(r"20\d{2}届(?:高校)?毕业生", "应届毕业生", remark)
    remark = re.sub(r"(男性|女性)报考", r"\1", remark)
    if "参照公务员法管理" in remark:
        risks.append("参照公务员法管理单位（参公）")
        remark = remark.replace("参照公务员法管理", "")
    other_req = _strip_numbering(str(row.get("other_req") or ""))
    base_row = dict(row)
    base_row["major_req"] = major_clean
    base_row["edu_req"] = edu_for_major
    base_row["remark"] = remark
    tree, risks0, service = extract_conditions(base_row, catalog)
    risks.extend(risks0)
    children = tree["children"] if tree else []

    # 英语四六级按学历分层 → 撤掉自动证书叶子，转人工
    if CET_CONDITIONAL.search(remark):
        _strip_certs(children, {"英语四级", "英语六级"})
        children.append({"field": "other", "op": "manual_review",
                         "value": "英语等级要求按本科/研究生分层（四级/六级），需人工确认"})

    # 独立栏 → 显式叶子
    g = str(row.get("gender_req") or "").strip()
    if g in ("男", "女"):
        children.append({"field": "gender", "op": "==", "value": g})
    pol = str(row.get("political_req") or "").strip()
    if pol and pol not in ("不限", "无限制", "无"):
        allowed = []
        if "中共党员" in pol or "党员" in pol:
            allowed.append("中共党员")
        if "共青团员" in pol:
            allowed.append("共青团员")
        if allowed:
            children.append({"field": "political", "op": "in", "value": allowed})
        else:
            children.append({"field": "other", "op": "manual_review", "value": f"政治面貌要求：{pol}"})
    ident = str(row.get("identity_req") or "").strip()
    if ident and ident not in ("不限", "无限制", "无"):
        if "应届" in ident:
            children.append({"field": "is_fresh", "op": "==", "value": True})
        else:
            children.append({"field": "other", "op": "manual_review", "value": f"现有身份要求：{ident}"})
    age_max, relax_note = parse_age(row.get("age_req"))
    if age_max:
        children.append({"field": "age", "op": "<=", "value": age_max})
    elif str(row.get("age_req") or "").strip() and "不限" not in str(row.get("age_req")):
        children.append({"field": "other", "op": "manual_review", "value": f"年龄要求：{row.get('age_req')}"})
    if relax_note:
        risks.append(relax_note)
    # 国考基层年限独立栏
    gr = str(row.get("grassroots_req") or "").strip()
    if gr and gr not in ("无限制", "不限", "无"):
        m = re.search(r"([0-9一两二三四五六七八九十]+)年", gr)
        n = _num(m.group(1)) if m else None
        if n is not None:
            children.append({"field": "grassroots_years", "op": ">=", "value": n})
        else:
            children.append({"field": "other", "op": "manual_review", "value": f"基层工作最低年限：{gr}"})
    # 国考服务基层项目独立栏
    proj = str(row.get("service_project_req") or "").strip()
    if proj and proj not in ("无限制", "不限", "无"):
        children.append({"field": "other", "op": "manual_review", "value": f"服务基层项目要求：{proj}"})
    # 学位「与最高学历相对应」→ 按学历派生（撤掉 parse_degree 的人工叶子）
    deg = str(row.get("degree_req") or "")
    if "与最高学历相对应" in deg:
        children[:] = [x for x in children if not (
            x.get("op") == "manual_review" and str(x.get("value", "")).startswith("学位要求：与最高学历相对应"))]
    has_degree = any(c.get("field") == "degree" for c in children)
    if not has_degree and "与最高学历相对应" in deg:
        # 学位与报考学历对应即可：允许本科报考 → 学士即可（取最低学历层次派生）
        edu = str(row.get("edu_req") or "")
        val = ("学士" if "本科" in edu else "硕士" if ("研究生" in edu or "硕士" in edu)
               else "博士" if "博士" in edu else None)
        if val:
            children.append({"field": "degree", "op": ">=", "value": val})
    # 测评/加试提示
    for key, label in (("physical_test", "需体能测评（人民警察等）"),
                       ("psych_test", "需心理测评"), ("major_test", "面试含专业能力测试")):
        if str(row.get(key) or "").strip() == "是":
            risks.append(label)
    if row.get("_location_inferred"):
        risks.append("省属机关驻杭州为推断（省级机关默认驻省会），报考前需确认")
    tree = {"op": "AND", "children": children} if children else None
    return tree, risks, service


