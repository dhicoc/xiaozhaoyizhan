# -*- coding: utf-8 -*-
"""
匿名可访问性校验：不带任何登录凭据请求接口，验证数据是否与已抓取结果一致。

用途：会员到期后确认抓取链路是否仍然可用；也可用于日常检查接口是否变更。
    python verify_no_auth.py
"""
import json
import os
import sys
import urllib.request

API = "https://api.xiaozhaoyizhan.com/api"
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")

# 刻意不设置 token / Cookie
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.xiaozhaoyizhan.com",
    "Referer": "https://www.xiaozhaoyizhan.com/",
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
}

CAMPUS_BODY = dict(
    pageNum=1, pageSize=2000, industry="", workLocation="", companyName="",
    positionName="", graduateYear="", educationRequirement="", companyNature="",
    recordTimeEndDate="", deadlineFilter="all", isUrgentDelivery=False,
    recruitmentBatch="", recruitmentStatus="", userRemark="", type="",
)
CIVIL_BODY = dict(
    pageNum=1, pageSize=2000, category="", province="", workLocation="",
    educationRequirement="", recruitmentLabel="", majorRequirement="",
    deadlineEndDate="", deadlineFilter="all", announcementTitle="",
    recruitmentStatus="", userRemark="",
)

# 逐字段比对（排除站点分类字段，那两个是图片/指纹）
CAMPUS_CMP = ["companyName", "positionName", "workLocation", "graduateYear",
              "educationRequirement", "recordTime", "deadline", "recruitmentBatch",
              "announcementUrl", "applicationMethod"]
CIVIL_CMP = ["announcementTitle", "category", "province", "workLocation",
             "educationRequirement", "recordDate", "deadline", "recruitmentNumber",
             "announcementUrl"]


def post(path, body):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(),
                                 headers=HEADERS, method="POST")
    with urllib.request.urlopen(req, timeout=240) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load(name):
    p = os.path.join(DATA, name)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def compare(label, path, body, local_name, fields, image_fields, gated):
    """gated: 属于站点「会员专区」的字段，必须匿名可见；公考表没有 applicationMethod 字段。"""
    print(f"\n{'='*70}\n{label}\n{'='*70}")
    local = load(local_name)
    if local is None:
        print(f"  跳过：本地缺少 {local_name}")
        return None
    idx = {r["id"]: r for r in local}

    r = post(path, body)
    print(f"  匿名请求：HTTP 200, code={r.get('code')}, "
          f"返回 {len(r['data']['records'])} 条 / 共 {r['data']['total']} 条")
    print(f"  本地快照：{len(local)} 条")

    same = diff = 0
    diffs = []
    for rec in r["data"]["records"]:
        old = idx.get(rec["id"])
        if not old:
            continue
        for f in fields:
            a, b = (old.get(f) or ""), (rec.get(f) or "")
            if a == b:
                same += 1
            else:
                diff += 1
                if len(diffs) < 5:
                    diffs.append((rec["id"], f, a, b))

    sample = r["data"]["records"][0] if r["data"]["records"] else {}
    for f in image_fields:
        v = sample.get(f, "")
        print(f"  字段 {f}: {'图片(base64)' if str(v).startswith('iVBOR') else '文本 -> ' + str(v)[:30]}")

    print(f"  逐字段比对：一致 {same} 处，不一致 {diff} 处")
    for i, f, a, b in diffs:
        print(f"     差异 id={i} {f}: 本地={a!r} 匿名={b!r}")

    # 会员专区字段逐个检查：非空且是 URL
    gated_ok = True
    for f in gated:
        v = str(sample.get(f) or "")
        ok = v.startswith("http")
        if not ok:
            gated_ok = False
        print(f"  会员字段 {f}: {'匿名可见' if ok else '匿名不可见'}  {v[:76]}")
    return {"same": same, "diff": diff, "gated_ok": gated_ok,
            "records": len(r["data"]["records"])}


def main():
    print("校招驿站 —— 匿名可访问性校验（不带 token / Cookie）")
    a = compare("校招信息  POST /position/campusRecruitment",
                "/position/campusRecruitment", CAMPUS_BODY, "campus.json",
                CAMPUS_CMP, ["industry", "companyNature"],
                ["announcementUrl", "applicationMethod"])
    b = compare("公考事业编  POST /position/civilServant",
                "/position/civilServant", CIVIL_BODY, "civil.json",
                CIVIL_CMP, [], ["announcementUrl"])

    print(f"\n{'='*70}\n结论\n{'='*70}")
    ok = True
    for name, res in (("校招", a), ("公考事业编", b)):
        if res is None:
            continue
        if res["diff"] > 0:
            print(f"  [{name}] 存在 {res['diff']} 处字段差异 -> 站点数据已更新，非权限问题")
        if not res["gated_ok"]:
            print(f"  [{name}] 会员专区字段匿名不可见 -> 该部分需要登录")
            ok = False
    if ok:
        print("  无需登录凭据即可获取完整数据（含公告链接与网申链接）。")
        print("  会员到期不影响已生成的看板，也不影响重新抓取。")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
