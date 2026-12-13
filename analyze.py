# -*- coding: utf-8 -*-
"""对抓取结果做画像匹配与统计，输出终端可读的汇总。"""
import json
import os
import re
import sys
from collections import Counter

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")

JZHW = ["上海", "南京", "无锡", "徐州", "常州", "苏州", "南通", "连云港", "淮安", "盐城", "扬州",
        "镇江", "泰州", "宿迁", "杭州", "宁波", "温州", "嘉兴", "湖州", "绍兴", "金华", "衢州",
        "舟山", "台州", "丽水", "合肥", "芜湖", "蚌埠", "淮南", "马鞍山", "淮北", "铜陵", "安庆",
        "黄山", "滁州", "阜阳", "宿州", "六安", "亳州", "池州", "宣城"]
JZHW_PROV = ["上海", "江苏", "浙江", "安徽"]

# 与看板「我的画像」预设保持一致
POS_KW = ["测试", "安全", "开发", "软件", "运维", "算法", "数据", "网络", "信息", "计算机",
          "IT", "系统", "研发", "后端", "前端", "渗透", "等保"]
MAJOR_KW = ["计算机", "软件工程", "信息安全", "网络空间安全", "网络工程", "电子信息",
            "信息与计算科学", "人工智能", "数据科学", "物联网", "通信工程"]


def load(n):
    with open(os.path.join(DATA, n), encoding="utf-8") as fh:
        return json.load(fh)


def dl_days(s):
    """距今天数。必须用当天日期，不能写死——否则自动化跑起来后倒计时会全错。"""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s or "")
    if not m:
        return None
    from datetime import date
    y, mo, d = map(int, m.groups())
    return (date(y, mo, d) - date.today()).days


def term_hit(hay, t):
    """与看板一致的关键词匹配：纯 ASCII 词按词边界，中文按包含。"""
    if not t:
        return True
    if re.fullmatch(r"[\x00-\x7f]+", t):
        return re.search(r"(?<![A-Za-z0-9])" + re.escape(t) + r"(?![A-Za-z0-9])",
                         hay, re.IGNORECASE) is not None
    return t.lower() in hay.lower()


def hit_any(text, kws):
    t = text or ""
    return any(term_hit(t, k) for k in kws)


def hit_loc(text, names):
    t = text or ""
    return any(n in t for n in names)


def is_open(r):
    """未截止：无明确截止日期（尽快投递）或截止日 >= 今天。"""
    n = dl_days(r.get("deadline"))
    return n is None or n >= 0


# ---- 画像判定：唯一权威实现，看板预设与增量对比都从这里取 --------------------
def campus_profile_hit(r):
    """2027届 + 本科 + 江浙沪皖 + 计算机/测试/安全/开发类。"""
    if "27届" not in (r.get("graduateYear") or ""):
        return False
    if "本科" not in (r.get("educationRequirement") or ""):
        return False
    if not hit_loc(r.get("workLocation"), JZHW):
        return False
    return hit_any(r.get("positionName"), POS_KW)


def civil_profile_hit(r):
    """江浙沪皖 + 计算机/信息安全类专业。"""
    if not hit_loc(r.get("province"), JZHW_PROV):
        return False
    return hit_any(r.get("majorRequirement"), MAJOR_KW)


def bar(title, counter, n=15):
    print(f"\n{title}")
    if not counter:
        print("  （无数据）")
        return
    total = sum(counter.values()) or 1
    top = counter.most_common(n)
    peak = top[0][1] or 1
    for k, v in top:
        print(f"  {k:24s} {v:7d}  {v/total*100:5.1f}%  {'#'*int(v/peak*36)}")


def main():
    campus = load("campus.json")
    civil = load("civil.json")
    meta = load("meta.json")

    print("=" * 74)
    print(f"校招驿站数据汇总  快照 {meta['fetched_at']}")
    print(f"校招信息 {len(campus)} 条 | 公考事业编 {len(civil)} 条")
    print("=" * 74)

    bar("【校招】招聘批次分布", Counter(r["recruitmentBatch"] for r in campus), 12)
    bar("【校招】企业性质分布", Counter(r["companyNature"] for r in campus), 10)
    bar("【校招】行业 TOP", Counter(r["industry"] for r in campus), 12)
    bar("【校招】届别分布", Counter(r["graduateYear"] for r in campus), 10)
    bar("【校招】工作地点 TOP", Counter(
        c for r in campus for c in (r["workLocation"] or "").split("/") if c), 20)

    # 画像匹配
    prof = [r for r in campus if campus_profile_hit(r)]

    print("\n" + "=" * 74)
    print(f"【画像命中】2027届 + 本科 + 江浙沪皖 + 计算机/测试/安全/开发类岗位")
    print(f"  -> {len(prof)} 条")
    print(f"\n  其中未截止 {sum(1 for r in prof if is_open(r))} 条")
    bar("  命中企业 TOP 25", Counter(r["companyName"] for r in prof), 25)

    # 大厂/央国企/银行
    big = ["中国", "银行", "电网", "烟草", "电信", "移动", "联通", "华为", "中兴", "腾讯", "阿里",
           "字节", "百度", "美团", "京东", "海康", "网易", "小米", "大疆", "拼多多", "蚂蚁", "快手", "滴滴", "中电", "国网"]
    c_big = Counter()
    for r in prof:
        for b in big:
            if b in r["companyName"]:
                c_big[b] += 1
    bar("  命中企业关键词分布", c_big, 25)

    # 公考
    bar("【公考】公告类别分布", Counter(r["category"] for r in civil), 20)
    bar("【公考】省份 TOP", Counter(r["province"] for r in civil), 15)
    civ_prof = [r for r in civil if civil_profile_hit(r)]
    print(f"\n【公考画像命中】江浙沪皖 + 计算机/信息安全类专业 -> {len(civ_prof)} 条")
    bar("  公考命中类别", Counter(r["category"] for r in civ_prof), 15)

    # 近 7 天新增 / 即将截止
    recent = [r for r in campus if r["recordTime"] >= "2026-09-04"]
    print(f"\n【近期】校招 2026-09-04 以来新增 {len(recent)} 条")
    soon = [r for r in campus if (dl_days(r["deadline"]) is not None and 0 <= dl_days(r["deadline"]) <= 7)]
    print(f"【紧迫】校招 7 天内截止 {len(soon)} 条；尽快投递/无固定截止 "
          f"{sum(1 for r in campus if not re.match(r'^\d{4}-', r['deadline'] or ''))} 条")

    # 导出画像命中清单
    out = os.path.join(DATA, "画像命中_2027届本科计算机_江浙沪皖.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(prof, fh, ensure_ascii=False, indent=1)
    print(f"\n画像命中清单已导出：{out}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
