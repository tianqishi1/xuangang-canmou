# -*- coding: utf-8 -*-
"""抓取浙江/杭州公考职位数据（华图职位库镜像，原始数据为官方职位表）。

数据源：
- 省考：zj.gwyzwb.com（2027 浙江省考职位库）→ 杭州 550 岗 + 省属驻杭单位
- 国考：www.gwyzwb.com（2027 国考职位库）→ 浙江全部单位详情（含工作地点/报名人数），导入时过滤杭州

输出（data/real/）：
- zhejiang_2027_raw.json   省考杭州+省属详情（含来源 URL）
- guokao_2027_zj_raw.json  国考浙江详情（含来源 URL）

用法：python scripts/fetch_zhejiang.py [--force]
仅标准库；并发 6，失败重试 3 次。镜像数据仅供参考，报考以官方原件为准。
"""
import concurrent.futures as cf
import html
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL = os.path.join(HERE, "data", "real")
ZJ = "https://zj.gwyzwb.com"
GK = "https://www.gwyzwb.com"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}
OTHER_CITIES = ["宁波", "温州", "嘉兴", "湖州", "绍兴", "金华", "衢州", "舟山", "台州", "丽水"]


def fetch(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            if i == tries - 1:
                print(f"  FAIL {url}: {e}", flush=True)
                return None
            time.sleep(1.5 * (i + 1))


def strip_tags(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def parse_js_rows(text):
    m = re.search(r"let tabletxt = `(.*?)`", text or "", re.S)
    if not m:
        return []
    rows = []
    for chunk in m.group(1).split("^"):
        parts = chunk.split("#")
        if len(parts) >= 7 and re.fullmatch(r"\d+/\d+", parts[6].strip()):
            rows.append({"岗位代码": parts[0].strip(), "招录机关名称": parts[1].strip(),
                         "职位名称": parts[2].strip(), "学历要求": parts[3].strip(),
                         "专业要求": parts[4].strip(), "招考人数": parts[5].strip(),
                         "_detail": parts[6].strip()})
    return rows


def parse_detail(html_text):
    out = {}
    for k, v in re.findall(r'<td class="tbtt">(.*?)</td><td[^>]*>(.*?)</td>', html_text or "", re.S):
        out[strip_tags(k)] = strip_tags(v)
    return out


def parse_unit_rows(html_text):
    """国考单位页：岗位代码/名称/学历/专业/招考人数/报名人数 + 详情链接。"""
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", html_text or "", re.S):
        if "data-label='岗位代码：'" not in tr:
            continue
        row = {}
        for label, val in re.findall(r"data-label='([^']+)：'[^>]*>(.*?)</td>", tr, re.S):
            row[label.rstrip("：")] = strip_tags(val)
        m = re.search(r"href='\.\./2027/(\d+)\.html'", tr)
        if m:
            row["_detail_id"] = m.group(1)
            rows.append(row)
    return rows


def fetch_details(items, base, id_key, label):
    """items: 含 _detail（形如 2027/N）或 _detail_id 的行；并发取详情并合并。"""
    def one(row):
        did = row.get(id_key)
        url = f"{base}/2027/{did}.html" if id_key == "_detail_id" else f"{base}/{row['_detail']}.html"
        d = parse_detail(fetch(url))
        if d:
            d["_source_url"] = url
            d["_list"] = {k: v for k, v in row.items() if not k.startswith("_")}
            return d
        return None
    out, done = [], 0
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for r in ex.map(one, items):
            done += 1
            if done % 100 == 0:
                print(f"  {label}: {done}/{len(items)}", flush=True)
            if r:
                out.append(r)
    print(f"  {label}: 完成 {len(out)}/{len(items)}", flush=True)
    return out


def shengzhi_in_hangzhou(org_name):
    """省属单位驻杭州判定：名称含杭州→是；含其他城市→否；无城市标注（省级机关）→推断驻杭。"""
    if "杭州" in org_name:
        return True, False
    if any(c in org_name for c in OTHER_CITIES):
        return False, False
    return True, True  # 省级机关默认驻杭州（推断）


def main():
    force = "--force" in sys.argv
    os.makedirs(REAL, exist_ok=True)

    # ---- 省考 ----
    out_zj = os.path.join(REAL, "zhejiang_2027_raw.json")
    if os.path.exists(out_zj) and not force:
        print("省考数据已存在，跳过（--force 重抓）")
    else:
        print("抓取 2027 浙江省考（杭州 + 省属）...")
        hz_rows = parse_js_rows(fetch(f"https://ah.huatu.com/zw/zjgwy/hangzhouzw/2027.js"))
        sz_rows = parse_js_rows(fetch(f"https://ah.huatu.com/zw/zjgwy/shengzhizw/2027.js"))
        print(f"  杭州列表 {len(hz_rows)} 岗，省属列表 {len(sz_rows)} 岗")
        hz = fetch_details(hz_rows, ZJ, "_detail", "杭州")
        for d in hz:
            d["_scope"] = "hangzhou"
        sz_all = fetch_details(sz_rows, ZJ, "_detail", "省属")
        sz = []
        for d in sz_all:
            ok, inferred = shengzhi_in_hangzhou(d.get("招录机关名称", ""))
            if ok:
                d["_scope"] = "shengzhi_hangzhou"
                d["_location_inferred"] = inferred
                sz.append(d)
        print(f"  省属驻杭 {len(sz)} 岗（其中推断 {sum(1 for d in sz if d['_location_inferred'])}）")
        payload = {"exam": "浙江省2027年度考试录用公务员", "source": "zj.gwyzwb.com（华图职位库镜像）",
                   "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"), "positions": hz + sz}
        with open(out_zj, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        print(f"  saved {out_zj}: {len(hz) + len(sz)} 岗")

    # ---- 国考 ----
    out_gk = os.path.join(REAL, "guokao_2027_zj_raw.json")
    if os.path.exists(out_gk) and not force:
        print("国考数据已存在，跳过（--force 重抓）")
    else:
        print("抓取 2027 国考浙江职位...")
        zj_page = fetch(f"{GK}/zhejiang/")
        units = re.findall(r"href='\.\./zhejiang/(2027_\d+)\.html'><h4>(.*?)</h4>", zj_page or "")
        print(f"  浙江招录单位 {len(units)} 个")
        all_rows = []
        for uid, uname in units:
            rows = parse_unit_rows(fetch(f"{GK}/zhejiang/{uid}.html"))
            for r in rows:
                r["_unit"] = uname
            all_rows.extend(rows)
        print(f"  浙江职位 {len(all_rows)} 个，开始取详情...")
        details = fetch_details(all_rows, GK, "_detail_id", "国考浙江")
        payload = {"exam": "中央机关及其直属机构2027年度考试录用公务员",
                   "source": "www.gwyzwb.com（华图职位库镜像）",
                   "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"), "positions": details}
        with open(out_gk, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        hz_n = sum(1 for d in details if "杭州" in d.get("工作地点", ""))
        print(f"  saved {out_gk}: {len(details)} 岗（工作地点含杭州 {hz_n}）")


if __name__ == "__main__":
    main()


