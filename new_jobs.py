# -*- coding: utf-8 -*-
"""
增量对比：对比本次抓取与上一次的岗位 ID 集合，输出「本次新增岗位」清单。

    python new_jobs.py

首次运行只建立基线（不输出清单）；之后每次抓取并 merge 之后运行一次。

安全护栏：若 meta.json 的总量交叉校验未通过，则只打印警告、不更新基线，
避免一次失败/残缺的抓取把基线弄脏，导致后续所有增量判断都失真。
"""
import csv
import json
import os
import sys
from datetime import date

import analyze  # 画像判定与关键词逻辑的唯一来源，避免两处逻辑分叉

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
STATE = os.path.join(DATA, "_seen_ids.json")
OUT_DIR = os.path.join(DATA, "新增岗位")
NEW_RATIO_WARN = 0.25   # 新增量超过总量的 25% 视为可疑（多半是基线丢失或抓取失败）


def read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_state():
    if not os.path.exists(STATE):
        return None
    return read(STATE)


def save_state(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, STATE)


def load_meta():
    p = os.path.join(DATA, "meta.json")
    return read(p) if os.path.exists(p) else {}


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["数据源", "是否画像命中", "企业 / 公告标题", "岗位 / 专业方向", "工作地点",
                    "届别", "学历要求", "招聘批次", "企业性质", "录入日期", "截止日期",
                    "剩余天数", "公告链接", "网申链接"])
        for r, hit in rows:
            w.writerow([
                r.get("source"),
                "★" if hit else "",
                r.get("companyName") or r.get("announcementTitle"),
                r.get("positionName") or "",
                r.get("workLocation"),
                r.get("graduateYear") or "",
                r.get("educationRequirement"),
                r.get("recruitmentBatch") or "",
                r.get("companyNature") or "",
                r.get("recordTime") or r.get("recordDate"),
                r.get("deadline"),
                analyze.dl_days(r.get("deadline")) if analyze.dl_days(r.get("deadline")) is not None
                else "尽快投递",
                r.get("announcementUrl"),
                r.get("applicationMethod") or "",
            ])
    print(f"    -> {os.path.basename(path)}  {os.path.getsize(path)/1024:.0f} KB, {len(rows)} 行")


def main():
    campus = read(os.path.join(DATA, "campus.json"))
    civil = read(os.path.join(DATA, "civil.json"))
    meta = load_meta()
    state = load_state()
    today = date.today().isoformat()

    os.makedirs(OUT_DIR, exist_ok=True)

    # ---- 护栏：抓取完整性未通过就不动基线
    cc = meta.get("count_check") or {}
    broken = [k for k in ("campus_local", "campus_official", "civil_local", "civil_official")
              if cc.get(k) is None]
    mismatch = (not broken and
                (cc["campus_local"] != cc["campus_official"] or
                 cc["civil_local"] != cc["civil_official"]))
    if broken or mismatch:
        print("!! 抓取完整性校验未通过（见 meta.json 的 count_check），本次不更新基线。")
        print(f"   {cc}")
        print("   先重跑 `python fetch.py` 直到 merge 阶段显示总量校验通过。")
        return 1

    cur = {
        "campus": {"ids": sorted(r["id"] for r in campus), "date": today,
                   "total": len(campus)},
        "civil": {"ids": sorted(r["id"] for r in civil), "date": today, "total": len(civil)},
    }

    if state is None:
        save_state(cur)
        print(f"首次运行：已建立基线（校招 {len(campus)} 条，公考事业编 {len(civil)} 条）。")
        print("下次抓取并 merge 之后运行本脚本，即可输出「本次新增岗位」清单。")
        return 0

    print(f"上次基线 {state['campus'].get('date')}：校招 {state['campus']['total']} 条，"
          f"公考事业编 {state['civil']['total']} 条")

    old_campus = set(state["campus"]["ids"])
    old_civil = set(state["civil"]["ids"])
    new_campus = [r for r in campus if r["id"] not in old_campus]
    new_civil = [r for r in civil if r["id"] not in old_civil]

    # 可疑增量：占比过高多半意味着基线丢失或抓取不完整
    for label, new, total in (("校招", new_campus, len(campus)),
                              ("公考事业编", new_civil, len(civil))):
        ratio = len(new) / total if total else 0
        if ratio > NEW_RATIO_WARN:
            print(f"  !! {label} 新增 {len(new)} 条（占 {ratio:.0%}），占比异常。")
            print("     多半是站点大面积重建数据或本地基线失效，本次不更新基线。")
            print("     若确认要重建基线，删除 data/_seen_ids.json 后重跑。")
            return 1

    rows = []
    for r in new_campus:
        rows.append((r, analyze.campus_profile_hit(r)))
    for r in new_civil:
        rows.append((r, analyze.civil_profile_hit(r)))
    rows.sort(key=lambda x: (not x[1], str(x[0].get("deadline"))))

    out_all = os.path.join(OUT_DIR, f"{today}_全部新增.csv")
    write_csv(out_all, rows)

    hits = [x for x in rows if x[1]]
    if hits:
        out_hit = os.path.join(OUT_DIR, f"{today}_画像命中.csv")
        write_csv(out_hit, hits)

    n_hit_c = sum(1 for r in new_campus if analyze.campus_profile_hit(r))
    n_hit_v = sum(1 for r in new_civil if analyze.civil_profile_hit(r))
    print(f"\n本次新增：校招 {len(new_campus)} 条（画像命中 {n_hit_c}），"
          f"公考事业编 {len(new_civil)} 条（画像命中 {n_hit_v}）")
    if not rows:
        print("没有新增岗位。")

    save_state(cur)
    print(f"基线已更新为 {today}（校招 {len(campus)}，公考事业编 {len(civil)}）")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
