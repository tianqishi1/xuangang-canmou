# -*- coding: utf-8 -*-
"""浙江/杭州真实数据导入：2027 省考（杭州+省属驻杭）· 2027 国考（工作地点杭州）· 2026 杭州市属事业编。

数据源（data/real/）：
- zhejiang_2027_raw.json / guokao_2027_zj_raw.json：scripts/fetch_zhejiang.py 抓取（华图职位库镜像）
- hangzhou_sydw_2026.xls：2026 杭州市市属事业单位统一公开招聘计划表（官方附件镜像）
- zhejiang_catalog.xlsx：浙江省公务员录用考试专业参考目录（省政府 OSS 官方原件）

用法：python scripts/import_zhejiang.py
幂等：已导入的场次/目录自动跳过。所有岗位 parse_status=auto（待人工审核）。
"""
import datetime as dt
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from app.db import SessionLocal, ensure_schema
from app.models import Exam, Position, MajorCatalog, RegStats
from app.pipeline.zhejiang import (load_catalog_xlsx, seed_catalog, extract_zhejiang)

REAL = os.path.join(HERE, "data", "real")
CATALOG_FILE = os.path.join(REAL, "zhejiang_catalog.xlsx")
SYDW_FILE = os.path.join(REAL, "hangzhou_sydw_2026.xls")

EXAMS = [
    {"name": "浙江省2027年度考试录用公务员（杭州岗位）", "province": "zhejiang", "year": 2027,
     "type": "省考", "reg_start": dt.date(2026, 11, 6), "reg_end": dt.date(2026, 11, 11)},
    {"name": "中央机关及其直属机构2027年度考试录用公务员（杭州岗位）", "province": "zhejiang", "year": 2027,
     "type": "国考", "reg_start": dt.date(2026, 10, 15), "reg_end": None},
    {"name": "2026年杭州市市属事业单位统一公开招聘", "province": "zhejiang", "year": 2026,
     "type": "事业", "reg_start": None, "reg_end": None},
]


def _f(v):
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _ratio(v):
    m = re.search(r"([0-9.]+)\s*[:：]\s*([0-9.]+)", str(v or ""))
    return float(m.group(1)) / float(m.group(2)) if m and float(m.group(2)) else None


def _clean_num_prefix(text):
    return re.sub(r"(?m)^\s*\d+[.、．]\s*", "", str(text or ""))


def _org_level_shengkao(org, scope):
    if scope == "shengzhi_hangzhou":
        return "省级"
    if re.search(r"区|县|市（", org):
        return "县级"
    if "杭州市" in org:
        return "市级"
    return None


def build_shengkao_rows(payload):
    rows = []
    for i, d in enumerate(payload["positions"]):
        scope = d.get("_scope", "hangzhou")
        org = d.get("招录机关名称", "")
        rows.append({
            "_kind": "shengkao", "_source_row": i + 1,
            "org_name": org, "org_level": _org_level_shengkao(org, scope),
            "region": "杭州" if scope == "hangzhou" else "省属（杭州）",
            "quota": d.get("招录人数") or d.get("_list", {}).get("招考人数"),
            "major_req": d.get("专业要求"), "edu_req": d.get("学历要求"),
            "degree_req": d.get("学位要求"), "other_req": "", "remark": d.get("备注"),
            "position_name": d.get("职位名称"), "position_desc": d.get("职位简介"),
            "exam_kind": d.get("职位小类") or d.get("职位大类"),
            "gender_req": d.get("性别要求"), "political_req": d.get("政治面貌要求"),
            "identity_req": d.get("现有身份要求"), "age_req": d.get("年龄要求"),
            "physical_test": d.get("是否体能测评"), "psych_test": d.get("是否加试心理测评"),
            "major_test": d.get("是否加试专业"),
            "full_code": d.get("职位代码"), "interview_ratio": None,
            "_location_inferred": d.get("_location_inferred", False),
            "_source_url": d.get("_source_url"),
        })
    return rows


def build_guokao_rows(payload):
    rows = []
    for i, d in enumerate(payload["positions"]):
        loc = d.get("工作地点", "")
        if "杭州" not in loc:
            continue
        org = d.get("部门名称", "")
        bureau = d.get("用人司局", "")
        rows.append({
            "_kind": "guokao", "_source_row": i + 1,
            "org_name": org, "org_level": d.get("机构层级"),
            "region": loc, "quota": d.get("招考人数"),
            "major_req": d.get("专业"), "edu_req": d.get("学历"), "degree_req": d.get("学位"),
            "other_req": "", "remark": d.get("备注"),
            "position_name": d.get("招考职位"),
            "position_desc": (f"用人司局：{bureau}。" if bureau and bureau != org else "") + (d.get("职位简介") or ""),
            "exam_kind": d.get("考试类别"),
            "political_req": d.get("政治面貌"), "grassroots_req": d.get("基层工作最低年限"),
            "service_project_req": d.get("服务基层项目工作经历"),
            "major_test": d.get("是否在面试阶段组织专业能力测试"),
            "full_code": d.get("职位代码"), "interview_ratio": _ratio(d.get("面试人员比例")),
            "_applicants": _f(d.get("报名人数")), "_source_url": d.get("_source_url"),
        })
    return rows


def build_sydw_rows(path):
    import xlrd
    wb = xlrd.open_workbook(path)
    ws = next(s for s in wb.sheets() if s.nrows > 10)
    header = [str(c).strip() for c in ws.row_values(3)]
    idx = {name: header.index(name) for name in header if name}
    rows = []
    for rn in range(4, ws.nrows):
        vals = ws.row_values(rn)
        def g(col):
            i = idx.get(col)
            return str(vals[i]).strip() if i is not None and i < len(vals) and vals[i] is not None else ""
        org = g("招聘单位")
        if not org:
            continue
        rows.append({
            "_kind": "sydw", "_source_row": int(_f(g("序号")) or rn),
            "org_name": org, "org_level": "市级", "region": "杭州",
            "quota": g("招聘人数"), "major_req": g("专业要求"),
            "edu_req": g("学历"), "degree_req": g("学位"),
            "other_req": _clean_num_prefix(g("其他要求")), "remark": "",
            "position_name": g("招聘岗位"),
            "position_desc": f"{g('岗位类别')}·{g('岗位等级')}（主管：{g('主管单位（部门）')}）",
            "gender_req": g("性别要求"), "age_req": g("年龄要求"),
            "interview_ratio": _ratio(g("经笔试入围比例")),
            "major_test": "是" if g("是否设置专业（业务、技能、心理素质）测试") == "是" else "否",
            "full_code": None,
        })
    return rows


def import_rows(db, rows, exam_id, catalog, source_file):
    created = review = 0
    for row in rows:
        tree, risks, service = extract_zhejiang(row, catalog)
        has_review = _has_review(tree)
        p = Position(
            exam_id=exam_id, org_name=row["org_name"], org_level=row.get("org_level"),
            region=row.get("region"), quota=int(_f(row.get("quota")) or 1),
            service_years=service, major_req_raw=row.get("major_req"),
            edu_req_raw=row.get("edu_req"), degree_req_raw=row.get("degree_req"),
            other_req_raw=row.get("other_req"), remark_raw=row.get("remark"),
            cond_json=tree, risk_flags=risks, parse_status="auto",
            source_row=row.get("_source_row"), position_name=row.get("position_name"),
            position_desc=row.get("position_desc"), exam_kind=row.get("exam_kind"),
            full_code=row.get("full_code"), interview_ratio=row.get("interview_ratio"),
            source_file=source_file,
        )
        db.add(p)
        db.flush()
        if row.get("_applicants") is not None:
            db.add(RegStats(position_id=p.id, date=dt.date.today(),
                            approved_count=int(row["_applicants"]), source_url=row.get("_source_url")))
        created += 1
        review += int(has_review)
    db.commit()
    return {"created": created, "need_manual_review": review}


def _has_review(node):
    if not node:
        return False
    if node.get("op") == "manual_review":
        return True
    return any(_has_review(c) for c in node.get("children", []))


def main():
    ensure_schema()
    db = SessionLocal()
    report = {"generated_at": dt.datetime.now().isoformat(timespec="seconds")}
    try:
        # 专业目录（2026/2027 两个年度共用同一官方目录骨架）
        if db.query(MajorCatalog).filter_by(province="zhejiang").count() == 0:
            entries = load_catalog_xlsx(CATALOG_FILE)
            n_cls, n_major = seed_catalog(db, entries, years=(2026, 2027))
            report["catalog"] = {"classes": len(entries), "class_rows": n_cls, "major_rows": n_major}
        else:
            report["catalog"] = "already imported"
        catalog = db.query(MajorCatalog).filter_by(province="zhejiang", year=2027).all()

        sources = {
            EXAMS[0]["name"]: (build_shengkao_rows(json.load(open(os.path.join(REAL, "zhejiang_2027_raw.json"), encoding="utf-8"))), "zhejiang_2027_raw.json"),
            EXAMS[1]["name"]: (build_guokao_rows(json.load(open(os.path.join(REAL, "guokao_2027_zj_raw.json"), encoding="utf-8"))), "guokao_2027_zj_raw.json"),
            EXAMS[2]["name"]: (build_sydw_rows(SYDW_FILE), "hangzhou_sydw_2026.xls"),
        }
        for spec in EXAMS:
            exam = db.query(Exam).filter_by(name=spec["name"]).first()
            if not exam:
                exam = Exam(**spec)
                db.add(exam)
                db.commit()
            if db.query(Position).filter_by(exam_id=exam.id).count() == 0:
                rows, src = sources[spec["name"]]
                report[spec["type"]] = import_rows(db, rows, exam.id, catalog, src)
            else:
                report[spec["type"]] = "already imported"
            report[spec["type"] + "_total"] = db.query(Position).filter_by(exam_id=exam.id).count()

        out = os.path.join(REAL, "zhejiang_import_report.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print("report saved:", out)
    finally:
        db.close()


if __name__ == "__main__":
    main()
