# -*- coding: utf-8 -*-
"""浙江/杭州管线测试：规范化函数 + 目录种子 + 三表式条件抽取端到端。"""
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.pipeline.zhejiang import (parse_major_req, sydw_major_clean, parse_age,
                                   load_catalog_xlsx, seed_catalog, extract_zhejiang)
from app.engine.conditions import eval_node
from scripts.fetch_zhejiang import shengzhi_in_hangzhou

REAL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "real")


def _cat():
    """合成浙江目录（代码与真实种子同构：层次+大类序号+专业序号）。"""
    rows = [
        ("1001", "法学类", "专业类"), ("100101", "法学理论", "专业"),
        ("100106", "诉讼法学", "专业"), ("100109", "法律（法学）", "专业"),
        ("100110", "法律", "专业"),
        ("2001", "法学类", "专业类"), ("200101", "法学", "专业"),
        ("2009", "计算机类", "专业类"), ("200901", "计算机科学与技术", "专业"),
        ("200902", "软件工程", "专业"),
        ("1012", "计算机科学与技术类", "专业类"), ("101201", "计算机应用技术", "专业"),
        ("2012", "工商管理类", "专业类"), ("201203", "会计学", "专业"),
    ]
    return [SimpleNamespace(code=c, name=n, level=l) for c, n, l in rows]


def test_major_prefix_stage():
    assert parse_major_req("研究生所学专业要求为：法学类") == ("法学类", "1")
    assert parse_major_req("本科所学专业要求为：计算机类、软件工程") == ("计算机类、软件工程", "2")
    assert parse_major_req("计算机类") == ("计算机类", None)
    text, stage = parse_major_req("本科所学专业要求为：法学类；研究生所学专业要求为：法学")
    assert stage == "all"


def test_sydw_major_clean():
    assert sydw_major_clean("法学理论专业；宪法学与行政法学专业；法律专业") == "法学理论、宪法学与行政法学、法律"
    assert sydw_major_clean("法学类；中国语言文学类") == "法学类、中国语言文学类"


def test_parse_age():
    base, note = parse_age("年龄要求18至38周岁（2027年硕士以上应届毕业生放宽至43周岁）")
    assert base == 38 and note and "43" in note
    assert parse_age("35周岁以下") == (35, None)
    assert parse_age("不限") == (None, None)


def test_shengzhi_hangzhou_filter():
    assert shengzhi_in_hangzhou("浙江省第三监狱（杭州钱塘区）") == (True, False)
    assert shengzhi_in_hangzhou("浙江省第一监狱（衢州衢江区）") == (False, False)
    assert shengzhi_in_hangzhou("浙江省财政厅") == (True, True)


def _shengkao_row(**kw):
    row = {"_kind": "shengkao", "org_name": "杭州市上城区人民法院", "region": "杭州",
           "quota": "2", "edu_req": "硕士研究生及以上", "degree_req": "硕士及以上",
           "major_req": "研究生所学专业要求为：诉讼法学、法律（法学）",
           "identity_req": "2027年应届毕业生", "political_req": "不限",
           "gender_req": "", "age_req": "年龄要求18至38周岁",
           "remark": "1.须取得A类法律职业资格证书；2.要求男性。", "other_req": ""}
    row.update(kw)
    return row


def test_shengkao_pass_and_fail():
    cat = _cat()
    tree, risks, service = extract_zhejiang(_shengkao_row(), cat)
    profile = {"edu": "硕士研究生", "degree": "硕士", "major_text": "诉讼法学",
               "is_fresh": True, "gender": "男", "age": 26, "political": "群众",
               "certs": ["法律职业资格证书"], "hukou": "杭州", "grassroots_years": 0}
    ctx = {"catalog": cat, "audit_cases": [], "profile_edu": profile["edu"]}
    assert eval_node(tree, profile, ctx).status == "PASS"
    # 女性 → 性别 FAIL（备注「要求男性」已规范化）
    assert eval_node(tree, dict(profile, gender="女"), ctx).status == "FAIL"
    # 非应届 → FAIL
    assert eval_node(tree, dict(profile, is_fresh=False), ctx).status == "FAIL"
    # 缺证书 → FAIL
    assert eval_node(tree, dict(profile, certs=[]), ctx).status == "FAIL"
    # 超龄 → FAIL
    assert eval_node(tree, dict(profile, age=40), ctx).status == "FAIL"
    # 专业不在名单（法学理论 ≠ 诉讼法学/法律（法学））→ FAIL
    assert eval_node(tree, dict(profile, major_text="法学理论"), ctx).status == "FAIL"


def test_shengkao_stage_lock():
    """本科「法学」不能命中研究生层次的法学类要求（层次锁定）。"""
    cat = _cat()
    row = _shengkao_row(major_req="研究生所学专业要求为：法学类", edu_req="硕士研究生及以上",
                        degree_req="硕士及以上", remark="", identity_req="不限")
    tree, _, _ = extract_zhejiang(row, cat)
    ctx = {"catalog": cat, "audit_cases": [], "profile_edu": "本科"}
    res = eval_node(tree, {"edu": "本科", "degree": "学士", "major_text": "法学",
                           "age": 25, "gender": "男"}, ctx)
    assert res.status in ("FAIL", "UNCERTAIN")  # 绝不假阳性 PASS


def test_cet_conditional_manual_review():
    cat = _cat()
    row = _shengkao_row(remark="本科生大学英语四级考试425分及以上，研究生大学英语六级考试425分及以上。",
                        identity_req="不限")
    tree, _, _ = extract_zhejiang(row, cat)
    certs = [c for c in tree["children"] if c.get("field") == "cert"]
    assert not certs  # 分层英语要求不得自动断言证书
    profile = {"edu": "硕士研究生", "degree": "硕士", "major_text": "诉讼法学",
               "is_fresh": True, "gender": "男", "age": 26, "certs": ["英语六级"]}
    ctx = {"catalog": cat, "audit_cases": [], "profile_edu": profile["edu"]}
    assert eval_node(tree, profile, ctx).status == "UNCERTAIN"


def test_guokao_degree_and_grassroots():
    cat = _cat()
    row = {"_kind": "guokao", "org_name": "国家税务总局浙江省税务局", "region": "浙江省杭州市",
           "quota": "1", "edu_req": "本科或硕士研究生", "degree_req": "与最高学历相对应的学位",
           "major_req": "计算机科学与技术、软件工程", "political_req": "不限",
           "grassroots_req": "2年", "service_project_req": "无限制",
           "remark": "限2027届高校毕业生；在本单位最低服务年限为5年（含试用期）。", "other_req": ""}
    tree, risks, service = extract_zhejiang(row, cat)
    assert service == 5
    profile = {"edu": "本科", "degree": "学士", "major_text": "计算机科学与技术",
               "is_fresh": True, "grassroots_years": 3, "age": 24, "gender": "男", "certs": []}
    ctx = {"catalog": cat, "audit_cases": [], "profile_edu": profile["edu"]}
    assert eval_node(tree, profile, ctx).status == "PASS"  # 学士对应本科学历即可
    assert eval_node(tree, dict(profile, grassroots_years=0), ctx).status == "FAIL"


def test_sydw_uncertain_on_stage_major():
    cat = _cat()
    row = {"_kind": "sydw", "org_name": "杭州市人大事务服务保障中心", "region": "杭州",
           "quota": "1", "edu_req": "硕士研究生以上", "degree_req": "硕士以上",
           "major_req": "法学理论专业；法律专业", "gender_req": "不限制",
           "age_req": "38周岁以下",
           "other_req": "具有2年以上工作经历；本科专业须为法学类专业。", "remark": ""}
    tree, _, _ = extract_zhejiang(row, cat)
    profile = {"edu": "硕士研究生", "degree": "硕士", "major_text": "法学理论",
               "age": 30, "gender": "女", "grassroots_years": 2, "certs": []}
    ctx = {"catalog": cat, "audit_cases": [], "profile_edu": profile["edu"]}
    res = eval_node(tree, profile, ctx)
    assert res.status == "UNCERTAIN"  # 「本科专业须为法学类」引擎不自动判定
    assert any("本科专业" in c.get("value", "") for c in tree["children"]
               if c.get("op") == "manual_review")


@pytest.mark.skipif(not os.path.exists(os.path.join(REAL, "zhejiang_catalog.xlsx")),
                    reason="官方目录文件未下载")
def test_official_catalog_seed_and_match(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base
    from app.models import MajorCatalog
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    entries = load_catalog_xlsx(os.path.join(REAL, "zhejiang_catalog.xlsx"))
    assert len(entries) > 300
    n_cls, n_major = seed_catalog(db, entries, years=(2027,))
    assert n_major > 4000
    cat = db.query(MajorCatalog).all()
    # 研究生诉讼法学 → 法学类要求 PASS
    row = _shengkao_row(major_req="研究生所学专业要求为：法学类", remark="", identity_req="不限")
    tree, _, _ = extract_zhejiang(row, cat)
    ctx = {"catalog": cat, "audit_cases": [], "profile_edu": "硕士研究生"}
    res = eval_node(tree, {"edu": "硕士研究生", "degree": "硕士", "major_text": "诉讼法学",
                           "age": 26, "gender": "男"}, ctx)
    assert res.status == "PASS"
    # 本科法学 → 本科法学类要求 PASS
    row2 = _shengkao_row(major_req="本科所学专业要求为：法学类", edu_req="本科及以上",
                         degree_req="学士及以上", remark="", identity_req="不限")
    tree2, _, _ = extract_zhejiang(row2, cat)
    ctx2 = {"catalog": cat, "audit_cases": [], "profile_edu": "本科"}
    res2 = eval_node(tree2, {"edu": "本科", "degree": "学士", "major_text": "法学",
                             "age": 25, "gender": "女"}, ctx2)
    assert res2.status == "PASS"
    db.close()
