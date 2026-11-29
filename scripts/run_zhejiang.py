# -*- coding: utf-8 -*-
"""浙江/杭州真实数据端到端演示：三场次 × 三个画像。先运行 scripts/import_zhejiang.py。"""
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from app.db import SessionLocal
from app.models import Exam, Position, MajorCatalog, AuditCase, ScoreLine, RegStats
from app.engine.matcher import match_profile

PROFILES = {
    "A 法学硕士应届男（杭州户籍，法职A证，26岁）": {
        "edu": "硕士研究生", "degree": "硕士", "major_text": "诉讼法学",
        "is_fresh": True, "political": "群众", "hukou": "杭州", "gender": "男",
        "age": 26, "grassroots_years": 0, "certs": ["法律职业资格证书"], "est_score": 140},
    "B 计算机本科往届男（杭州户籍，3年基层，28岁）": {
        "edu": "本科", "degree": "学士", "major_text": "计算机科学与技术",
        "is_fresh": False, "political": "群众", "hukou": "杭州", "gender": "男",
        "age": 28, "grassroots_years": 3, "certs": ["英语四级"], "est_score": 135},
    "C 会计学本科女（杭州户籍，2年工作，27岁）": {
        "edu": "本科", "degree": "学士", "major_text": "会计学",
        "is_fresh": False, "political": "群众", "hukou": "杭州", "gender": "女",
        "age": 27, "grassroots_years": 2, "certs": [], "est_score": 130},
}


def main():
    db = SessionLocal()
    try:
        ctx_base = {"province": "zhejiang",
                    "catalog": db.query(MajorCatalog).filter_by(province="zhejiang", year=2027).all(),
                    "audit_cases": db.query(AuditCase).filter_by(province="zhejiang").all()}
        exams = db.query(Exam).filter_by(province="zhejiang").all()
        if not exams:
            print("请先运行 python scripts/import_zhejiang.py")
            return
        for exam in exams:
            positions = db.query(Position).filter_by(exam_id=exam.id).all()
            print("\n" + "#" * 78)
            print(f"场次: {exam.name} | 岗位 {len(positions)} 个")
            for label, profile in PROFILES.items():
                results = match_profile(profile, positions, ctx_base)
                n = {s: sum(1 for r in results if r["status"] == s) for s in ("PASS", "UNCERTAIN", "FAIL")}
                print(f"\n  画像 {label} → 可报{n['PASS']} / 存疑{n['UNCERTAIN']} / 不可{n['FAIL']}")
                shown = 0
                for r in results:
                    if r["status"] != "PASS" or shown >= 6:
                        continue
                    p = db.get(Position, r["position_id"])
                    extra = ""
                    if p.interview_ratio:
                        extra += f" 面试比例{p.interview_ratio:g}:1"
                    reg = db.query(RegStats).filter_by(position_id=p.id).first()
                    if reg:
                        extra += f" 已报名{reg.approved_count}人"
                    risks = ("  风险:" + "/".join(r["risk_flags"][:2])) if r["risk_flags"] else ""
                    print(f"    [可报] {p.org_name} · {p.position_name or ''} ({p.region}) "
                          f"招{p.quota}人{extra}{risks}")
                    shown += 1
        print("\n" + "#" * 78)
        print("免责声明：镜像数据仅供参考；存疑项务必致电招录单位确认，报考资格以官方审核为准。")
    finally:
        db.close()


if __name__ == "__main__":
    main()
