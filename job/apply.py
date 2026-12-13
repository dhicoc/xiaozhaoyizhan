# -*- coding: utf-8 -*-
"""
网申预填助手。

    python job/apply.py --id 158581            # 生成某岗位的完整填写草案
    python job/apply.py --id 158581 --json     # 输出 JSON（供看板消费）
    python job/apply.py --gaps                 # 汇总所有岗位共性的档案缺口
    python job/apply.py --id 158581 --open     # 用浏览器打开网申页面（不自动提交）

职责边界（重要）：
  本模块只负责「准备答案」和「把网申页面打开」，**不做提交**。
  提交是不可逆的外部副作用，必须由本人按下按钮。

预填策略：主流 ATS 的表单字段名差异太大（北森 / Moka / 智联 / 中华英才 / 企业自建），
所以这里不做「猜测式自动填」，而是产出一份**字段名 → 应填值**的对照表，
你照着填比 AI 盲填更准也更快；同时也作为后续写自动化适配器的输入契约。
"""
import argparse
import json
import os
import subprocess
import sys
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import profile_schema as ps

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
JOB = os.path.join(BASE, "job")
HIT_JSON = os.path.join(DATA, "画像命中_2027届本科计算机_江浙沪皖.json")
PROFILE = os.path.join(JOB, "profile.json")
OUT_DIR = os.path.join(JOB, "apply")


def load_json(p, label):
    if not os.path.exists(p):
        raise SystemExit(f"{label}不存在：{p}")
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def find_hit(job_id):
    hits = load_json(HIT_JSON, "画像命中清单（先跑 python analyze.py）")
    hit = next((r for r in hits if str(r["id"]) == str(job_id)), None)
    if hit is None:
        raise SystemExit(f"画像命中清单里找不到 ID {job_id}")
    return hit


def build_draft(profile, job):
    """产出填写草案：每条含 字段名 / 应填值 / 来源 / 是否需要人工补。

    顺序：岗位相关字段排最前（这些是本次投递特有的，先填最不容易漏），
    再按 FORM_FIELDS 的顺序排档案字段。
    """
    rows = []
    # 岗位相关：直接来自岗位数据，不属于档案
    rows.append({
        "formNames": ["应聘岗位 / 意向岗位"],
        "value": job.get("positionName") or "",
        "profilePath": "(本次岗位)",
        "source": "job",
        "required": True,
        "note": "填这个岗位名；不是档案里的通用求职意向",
        "needInput": False,
    })
    rows.append({
        "formNames": ["期望工作地点"],
        "value": job.get("workLocation") or "",
        "profilePath": "(本次岗位)",
        "source": "job",
        "required": False,
        "note": "可参考该岗位实际工作地填写",
        "needInput": False,
    })

    # 档案字段：通用求职意向与「应聘岗位」语义重合，跳过以免出现两个同名格
    skip = {"intent.targetPositions"}
    for path, names, required, note in ps.FORM_FIELDS:
        if path in skip:
            continue
        f = ps.get(profile, path)
        known = isinstance(f, dict) and f.get("source") != ps.SRC_UNKNOWN
        label = names[0]
        if path == "intent.targetCities":
            label = "期望城市（档案值）"
            note = (note + "；本次岗位在 " + (job.get("workLocation") or "未知")
                    + "，若与该岗位不符请以岗位为准")
        rows.append({
            "formNames": names,
            "label": label,
            "value": (f.get("value") if isinstance(f, dict) else "") or "",
            "profilePath": path,
            "source": (f.get("source") if isinstance(f, dict) else ps.SRC_UNKNOWN),
            "required": required,
            "note": note,
            "needInput": not known,
        })
    return rows


def render_text(draft, job, profile):
    name = ps.get(profile, "identity.name")
    name = name.get("value") if isinstance(name, dict) else ""
    out = []
    out.append("=" * 74)
    out.append(f"网申填写草案  {job.get('companyName')}")
    out.append(f"岗位：{(job.get('positionName') or '')[:60]}")
    out.append(f"截止：{job.get('deadline')}　投递入口：{job.get('applicationMethod') or '见公告'}")
    out.append("=" * 74)

    ok = [r for r in draft if not r["needInput"]]
    miss = [r for r in draft if r["needInput"]]

    out.append(f"\n【可直接填写】{len(ok)} 项")
    out.append(f"  {'网申字段':22s} 应填内容")
    out.append("  " + "-" * 68)
    for r in ok:
        label = r.get("label") or r["formNames"][0]
        val = r["value"].replace("\n", " ")
        if len(val) > 44:
            val = val[:44] + "…"
        out.append(f"  {label:22s} {val}")

    if miss:
        out.append(f"\n【需要先补档案】{len(miss)} 项")
        out.append(f"  {'网申字段':22s} 档案路径（用 --set 补录）")
        out.append("  " + "-" * 68)
        for r in miss:
            mark = "★" if r["required"] else " "
            label = r.get("label") or r["formNames"][0]
            out.append(f" {mark}{label:22s} {r['profilePath']}")
            if r["note"]:
                out.append(f"   {'':22s} └ {r['note']}")
        out.append(f"\n  补录命令示例：")
        r0 = next((r for r in miss if r["required"]), miss[0])
        out.append(f'    python job/profile.py --set {r0["profilePath"]} "..."')

    out.append("\n" + "-" * 74)
    out.append("提醒：学历/届别/专业名称这三项是最容易填错又最难改的，提交前务必再核一遍。")
    out.append("     简历文件在 job/resumes/ 下，网申上传附件时直接用它。")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="网申预填助手")
    ap.add_argument("--id", help="岗位 ID")
    ap.add_argument("--json", action="store_true", help="同时输出 JSON")
    ap.add_argument("--open", action="store_true", help="用浏览器打开网申页面")
    ap.add_argument("--gaps", action="store_true", help="汇总所有岗位共性的档案缺口")
    args = ap.parse_args()

    profile = load_json(PROFILE, "档案（先跑 python job/profile.py）")

    if args.gaps:
        print("网申高频必填但档案仍缺失的字段：")
        for path, names, required, note in ps.FORM_FIELDS:
            f = ps.get(profile, path)
            if isinstance(f, dict) and f.get("source") == ps.SRC_UNKNOWN and required:
                print(f"  ★ {path:32s} {' / '.join(names[:2])}")
                if note:
                    print(f"      └ {note}")
        return

    if not args.id:
        ap.error("需要 --id，或 --gaps")

    job = find_hit(args.id)
    draft = build_draft(profile, job)
    print(render_text(draft, job, profile))

    os.makedirs(OUT_DIR, exist_ok=True)
    payload = {
        "jobId": str(job["id"]),
        "company": job.get("companyName"),
        "position": job.get("positionName"),
        "deadline": job.get("deadline"),
        "announcementUrl": job.get("announcementUrl"),
        "applicationMethod": job.get("applicationMethod"),
        "draft": draft,
        "missingCount": sum(1 for r in draft if r["needInput"]),
    }
    if args.json:
        p = os.path.join(OUT_DIR, f"{job['id']}.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        print(f"\n已写出 JSON：{p}")

    if args.open:
        url = job.get("applicationMethod") or job.get("announcementUrl")
        if not url:
            print("\n该岗位没有网申链接，只有公告页。")
        else:
            print(f"\n正在打开：{url}")
            print("（只打开页面，不自动填写、不提交）")
            webbrowser.open(url)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
