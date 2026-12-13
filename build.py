# -*- coding: utf-8 -*-
"""把拉取到的 JSON 打包成列式 + gzip 数据集，注入 HTML 模板生成单文件看板。"""
import base64
import gzip
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")

CAMPUS_FIELDS = [
    "companyName", "industry", "companyNature", "recruitmentBatch", "type",
    "positionName", "workLocation", "graduateYear", "educationRequirement",
    "recordTime", "deadline", "clickCount", "announcementUrl", "applicationMethod",
]
CAMPUS_DICT = {"industry", "companyNature", "recruitmentBatch", "type",
               "graduateYear", "educationRequirement"}

CIVIL_FIELDS = [
    "announcementTitle", "category", "province", "workLocation",
    "educationRequirement", "majorRequirement", "recordDate", "deadline",
    "recruitmentNumber", "positionCount", "clickCount", "announcementUrl",
]
CIVIL_DICT = {"category", "province", "educationRequirement"}

EDU_BASE = ["大专", "本科", "硕士", "博士"]

# 省级下拉的规范取值：值为数据中实际出现的 token（用于包含匹配），
# 标签为展示名。港澳台按中国官方表述标注。
PROVINCE_OPTS = [
    ("全国", "全国"),
    ("北京", "北京"), ("天津", "天津"), ("河北", "河北"), ("山西", "山西"),
    ("内蒙古", "内蒙古"), ("辽宁", "辽宁"), ("吉林", "吉林"), ("黑龙江", "黑龙江"),
    ("上海", "上海"), ("江苏", "江苏"), ("浙江", "浙江"), ("安徽", "安徽"),
    ("福建", "福建"), ("江西", "江西"), ("山东", "山东"), ("河南", "河南"),
    ("湖北", "湖北"), ("湖南", "湖南"), ("广东", "广东"), ("广西", "广西"),
    ("海南", "海南"), ("重庆", "重庆"), ("四川", "四川"), ("贵州", "贵州"),
    ("云南", "云南"), ("西藏", "西藏"), ("陕西", "陕西"), ("甘肃", "甘肃"),
    ("青海", "青海"), ("宁夏", "宁夏"), ("新疆", "新疆"),
    ("台湾", "中国台湾"), ("香港", "中国香港"), ("澳门", "中国澳门"),
    ("海外", "海外"),
]


def norm_graduate_year(values):
    """把 '25/26届'、'届'、'2届' 这类脏值收敛为 '25届' 形式的 token。"""
    out = set()
    for v in values:
        for tok in re.split(r"[/、,，]", (v or "").replace("届", "")):
            tok = tok.strip()
            if re.fullmatch(r"\d{2}", tok):
                out.add(tok + "届")
    return sorted(out, key=lambda x: int(x.replace("届", "")))


def province_opts(values):
    """只保留规范省级取值，并剔除数据里混入的城市级脏值。"""
    present = set(values)
    keep = []
    for value, label in PROVINCE_OPTS:
        if value in present:
            keep.append({"value": value, "label": label})
    return keep


def load(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as fh:
        return json.load(fh)


def pack(rows, fields, dict_fields, opts):
    dicts, enc = {}, {}
    for f in fields:
        if f in dict_fields:
            vals = sorted({(r.get(f) or "").strip() for r in rows})
            enc[f] = {v: i for i, v in enumerate(vals)}
            dicts[f] = vals
    data = []
    for r in rows:
        row = []
        for f in fields:
            v = r.get(f)
            if f in dict_fields:
                row.append(enc[f].get((v or "").strip(), 0))
            else:
                row.append(v if v is not None else "")
        data.append(row)
    return {
        "fields": fields,
        "dicts": dicts,
        "opts": opts,
        "meta": {},
        "data": data,
    }


def gz_b64(pack_obj):
    raw = json.dumps(pack_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    comp = gzip.compress(raw, 9)
    print(f"    原始 {len(raw)/1048576:.1f} MB -> gzip {len(comp)/1048576:.2f} MB -> "
          f"base64 {len(base64.b64encode(comp))/1048576:.2f} MB")
    return base64.b64encode(comp).decode("ascii")


def write_csv(name, rows, fields, headers):
    import csv
    path = os.path.join(DATA, name)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(headers)
        for r in rows:
            w.writerow([r.get(f, "") for f in fields])
    print(f"  写出 {path}  ({os.path.getsize(path)/1048576:.2f} MB)")


def load_job_data():
    """收集 job/ 目录下要内嵌进看板的求职数据。

    任何一项缺失都不该让整个构建失败——数据看板本身仍要能出。
    缺什么就在看板对应页签里表现为「暂无数据」。
    """
    import glob
    out = {"profile": None, "ledger": None, "resumes": [], "applies": {}, "accounts": None}

    p = os.path.join(BASE, "job", "profile.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            out["profile"] = json.load(fh)

    p = os.path.join(BASE, "job", "ledger.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            out["ledger"] = json.load(fh)

    # 账号库：优先用导出文件（含分层汇总），没有就现场从 accounts.json 派生。
    # 看板要展示 1000+ 站点，但页面里只渲染分层后的 Top，避免拖慢渲染。
    p = os.path.join(BASE, "job", "accounts_export.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            out["accounts"] = json.load(fh)
    else:
        p = os.path.join(BASE, "job", "accounts.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                acc = json.load(fh)
            sites = acc.get("sites", {})
            types = {}
            for s in sites.values():
                t = s.get("siteType", "待确认")
                types[t] = types.get(t, 0) + 1
            out["accounts"] = {
                "updatedAt": acc.get("updatedAt", ""),
                "total": len(sites),
                "ready": sum(1 for s in sites.values() if s.get("status") in ("已注册", "已登录")),
                "statusFlow": ["未注册", "待验证", "已注册", "已登录"],
                "typeSummary": types,
                "sites": sites,
            }

    for p in sorted(glob.glob(os.path.join(BASE, "job", "resumes", "*.md"))):
        name = os.path.basename(p)
        if name.startswith("_"):
            continue
        with open(p, encoding="utf-8") as fh:
            out["resumes"].append({"file": name[:-3], "md": fh.read()})

    for p in sorted(glob.glob(os.path.join(BASE, "job", "apply", "*.json"))):
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
            out["applies"][str(d.get("jobId"))] = d

    return out


def main():
    meta = load("meta.json")
    campus = load("campus.json")
    civil = load("civil.json")
    print(f"读入 校招 {len(campus)} 条 / 公考 {len(civil)} 条")

    write_csv("校招信息_全量.csv", campus, CAMPUS_FIELDS,
              ["企业/公司", "行业", "企业性质", "招聘批次", "类型", "岗位/专业", "工作地点",
               "毕业届", "学历要求", "录入日期", "截止日期", "点击量", "公告链接", "网申/投递方式"])
    write_csv("公考事业编_全量.csv", civil, CIVIL_FIELDS,
              ["公告标题", "公告类别", "省份", "工作地点", "学历要求", "专业要求",
               "录入日期", "截止日期", "招聘人数", "岗位数", "点击量", "公告链接"])

    gy = norm_graduate_year([r.get("graduateYear") for r in campus])
    c_opts = {
        "industry": sorted({(r.get("industry") or "").strip() for r in campus} - {""}),
        "companyNature": [n for n in meta["nature_options"]],
        "recruitmentBatch": sorted({(r.get("recruitmentBatch") or "").strip() for r in campus} - {""}),
        "graduateYear": gy,
        "educationRequirement": EDU_BASE,
        "type": ["校招", "实习"],
    }
    v_opts = {
        "category": sorted({(r.get("category") or "").strip() for r in civil} - {""}),
        "province": province_opts([(r.get("province") or "").strip() for r in civil]),
        "educationRequirement": EDU_BASE + ["其他"],
    }
    for k, v in c_opts.items():
        print(f"    校招 {k}: {len(v)} 项")
    for k, v in v_opts.items():
        print(f"    公考 {k}: {len(v)} 项")

    print("  打包校招")
    cp = pack(campus, CAMPUS_FIELDS, CAMPUS_DICT, c_opts)
    cp["meta"] = {"fetched_at": meta["fetched_at"], "count": len(campus)}
    c_b64 = gz_b64(cp)

    print("  打包公考事业编")
    vp = pack(civil, CIVIL_FIELDS, CIVIL_DICT, v_opts)
    vp["meta"] = {"fetched_at": meta["fetched_at"], "count": len(civil)}
    v_b64 = gz_b64(vp)

    job = load_job_data()
    n_led = (job["ledger"] or {}).get("total", 0)
    acc = job["accounts"] or {}
    print(f"  内嵌求职数据：台账 {n_led} 条，简历 {len(job['resumes'])} 份，"
          f"网申草案 {len(job['applies'])} 份，档案 "
          f"{'已载入' if job['profile'] else '缺失'}")
    if acc:
        print(f"    账号库：{acc.get('total', 0)} 个站点，已注册 {acc.get('ready', 0)} 个")
    else:
        print("    账号库：未生成（跑 python job/accounts.py --sync --export）")

    payload = json.dumps({"campus": c_b64, "civil": v_b64, "job": job},
                         ensure_ascii=False)
    tpl_path = os.path.join(BASE, "template.html")
    with open(tpl_path, encoding="utf-8") as fh:
        tpl = fh.read()
    html = tpl.replace("__PAYLOAD__", payload)

    out = os.path.join(BASE, "校招驿站数据看板.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(html)
    print(f"\n生成 {out}  ({os.path.getsize(out)/1048576:.2f} MB)")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
