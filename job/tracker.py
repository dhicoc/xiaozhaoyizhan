# -*- coding: utf-8 -*-
"""
投递台账：Markdown 为事实来源，JSON 为看板消费格式。

    python job/tracker.py --import            # 从画像命中清单导入候选（默认前 50 条）
    python job/tracker.py --import --top 100  # 导入更多
    python job/tracker.py --add <岗位ID>      # 单独加入某个岗位
    python job/tracker.py                     # 查看台账
    python job/tracker.py --set <岗位ID> 已投递 --note "9/14 网申提交"
    python job/tracker.py --set <岗位ID> 笔试 --event "2026-09-20 14:00 线上笔试"
    python job/tracker.py --due               # 只看 7 天内截止的
    python job/tracker.py --export            # 导出看板消费的 JSON

为什么 Markdown 是事实来源：你能直接读、直接改，AI 也能直接改，
还能丢进 git 看每次变更。JSON 只是给看板渲染用的派生物。
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
JOB = os.path.join(BASE, "job")
LEDGER = os.path.join(JOB, "投递台账.md")
LEDGER_JSON = os.path.join(JOB, "ledger.json")
HIT_JSON = os.path.join(DATA, "画像命中_2027届本科计算机_江浙沪皖.json")

# 状态流转顺序：越靠后越"终态"
STATUS_FLOW = ["待投递", "已投递", "笔试", "面试", "offer", "已拒", "已挂", "放弃"]
ACTIVE = ["待投递", "已投递", "笔试", "面试"]
TERMINAL = ["offer", "已拒", "已挂", "放弃"]

# 指纹用的岗位名截断长度。所有构造指纹的地方都必须用这一个常量，
# 否则同一岗位会因切片不同算出不同指纹，跨入口去重直接失效。
FINGERPRINT_LEN = 40

HEADER = """# 秋招投递台账

> 本文件是投递记录的事实来源，可直接编辑。状态取值：{statuses}
> 由 `python job/tracker.py` 维护，看板「投递台账」页签读取的是同源数据。
"""


def dl_days(s):
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s or "")
    if not m:
        return None
    y, mo, d = map(int, m.groups())
    return (date(y, mo, d) - date.today()).days


def load_hits():
    if not os.path.exists(HIT_JSON):
        raise SystemExit(f"画像命中清单不存在：{HIT_JSON}\n先跑 python analyze.py")
    with open(HIT_JSON, encoding="utf-8") as fh:
        return json.load(fh)


# 表头识别：任一行首格落在这些名字里，就判定为表头而非数据。
# 台账列历史上从「岗位ID」扩到「台账ID」，两代名字都保留，避免漏判。
HEADER_TOKENS = {"台账ID", "岗位ID", "ID", "id"}
SEP_CHARS = set("-: |")


def _is_header_row(cells):
    """表头行 / 分隔行判定。表头被当数据读进来会污染台账与统计。"""
    if not cells:
        return True
    first = cells[0].strip()
    if first in HEADER_TOKENS:
        return True
    # Markdown 分隔行：|---|:--:|---| 之类，去掉 - : 空格后为空
    if first and set(first) <= SEP_CHARS:
        return True
    return False


def parse_ledger(path=LEDGER):
    """解析 Markdown 表格为记录列表。"""
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 9:
                continue
            if _is_header_row(cells):
                continue
            rows.append({
                "id": cells[0],
                "jobId": cells[1],
                "company": cells[2],
                "position": cells[3],
                "city": cells[4],
                "deadline": cells[5],
                "status": cells[6],
                "event": cells[7],
                "note": cells[8],
                "updated": cells[9] if len(cells) > 9 else "",
            })
    return rows


def find_row(rows, key):
    """按指纹 id 或原始岗位 ID 查找台账行。两种 id 用户都可能拿到。"""
    k = str(key)
    return next((r for r in rows
                 if r["id"] == k or r.get("jobId") == k), None)


def write_ledger(rows, path=LEDGER):
    """按状态分组重写 Markdown，保持可读。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    groups = {}
    for r in rows:
        groups.setdefault(r["status"], []).append(r)

    lines = [HEADER.format(statuses=" / ".join(STATUS_FLOW)), ""]
    cols = ["台账ID", "岗位ID", "企业 / 公告", "岗位 / 方向", "地点", "截止", "状态",
            "日程", "备注", "更新时间"]
    sep = "|" + "|".join(["---"] * len(cols)) + "|"

    ordered = [s for s in STATUS_FLOW if s in groups]
    for s in ordered:
        items = groups[s]
        lines.append(f"## {s}（{len(items)}）")
        lines.append("")
        lines.append("| " + " | ".join(cols) + " |")
        lines.append(sep)
        for r in sorted(items, key=lambda x: (x["deadline"] or "9999")):
            vals = [r["id"], r.get("jobId", ""), r["company"], r["position"], r["city"],
                    r["deadline"], r["status"], r["event"], r["note"], r["updated"]]
            vals = [(v or "").replace("|", "／").replace("\n", " ") for v in vals]
            lines.append("| " + " | ".join(vals) + " |")
        lines.append("")

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    os.replace(tmp, path)


def row_from_campus(r):
    """从画像命中清单的记录构造台账行。

    id 用与增量追加同一套指纹，而不是原始数字岗位 ID——
    两个入口（--import 与 --add-new）必须共享同一个去重键，
    否则同一岗位会以两种 id 被重复收进台账。
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    company = r.get("companyName") or ""
    position = (r.get("positionName") or "")[:60]
    return {
        "id": fingerprint(company, position, r.get("announcementUrl") or ""),
        "jobId": str(r["id"]),
        "company": company,
        "position": position,
        "city": r.get("workLocation") or "",
        "deadline": r.get("deadline") or "尽快投递",
        "status": "待投递",
        "event": "",
        "note": "",
        "updated": now,
    }


def cmd_import(top):
    hits = load_hits()
    rows = parse_ledger()
    have = {r["id"] for r in rows} | {r.get("jobId") for r in rows}

    # 只导入未截止的，按剩余天数排序（越快截止越靠前）
    open_hits = [r for r in hits if (dl_days(r.get("deadline")) is None
                                     or dl_days(r.get("deadline")) >= 0)]
    open_hits.sort(key=lambda r: (dl_days(r.get("deadline")) is None,
                                  dl_days(r.get("deadline")) or 10**6))
    added = 0
    for r in open_hits:
        if added >= top:
            break
        row = row_from_campus(r)
        if row["id"] in have or row["jobId"] in have:
            continue
        rows.append(row)
        have.add(row["id"])
        have.add(row["jobId"])
        added += 1
    write_ledger(rows)
    print(f"已从画像命中清单导入 {added} 条（清单共 {len(hits)} 条，未截止 {len(open_hits)} 条）")
    print(f"台账：{LEDGER}（当前共 {len(rows)} 条）")


def cmd_add(job_id):
    hits = load_hits()
    hit = next((r for r in hits if str(r["id"]) == str(job_id)), None)
    if hit is None:
        raise SystemExit(f"画像命中清单里找不到 ID {job_id}")
    rows = parse_ledger()
    row = row_from_campus(hit)
    if find_row(rows, row["id"]) or find_row(rows, row["jobId"]):
        raise SystemExit(f"岗位 {job_id} 已在台账中")
    rows.append(row)
    write_ledger(rows)
    print(f"已加入：{hit.get('companyName')} ｜ {hit.get('deadline')}")


def cmd_set(job_id, status, note, event):
    rows = parse_ledger()
    target = find_row(rows, job_id)
    if target is None:
        raise SystemExit(f"台账里找不到 ID {job_id}")
    if status and status not in STATUS_FLOW:
        raise SystemExit(f"状态必须是：{' / '.join(STATUS_FLOW)}")
    if status:
        target["status"] = status
    if note:
        target["note"] = note
    if event:
        target["event"] = event
    target["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    write_ledger(rows)
    print(f"已更新 {job_id}：{target['company']} → {target['status']}"
          + (f"（{target['note']}）" if target["note"] else ""))


def cmd_due(days=7):
    rows = parse_ledger()
    due = []
    for r in rows:
        if r["status"] not in ACTIVE:
            continue
        n = dl_days(r["deadline"])
        if n is not None and 0 <= n <= days:
            due.append((n, r["deadline"], r))
    # 用 (天数, 截止日, ID) 做键：天数相同时不能拿 dict 参与比较
    due.sort(key=lambda x: (x[0], x[1], x[2]["id"]))
    print("=" * 74)
    print(f"台账中 {days} 天内截止的活跃岗位：{len(due)} 条")
    print("=" * 74)
    for n, _, r in due:
        flag = "!!" if n <= 2 else "  "
        print(f"{flag} 剩 {n:2d} 天  {r['deadline']}  {r['company'][:22]:22s} {r['status']}")
    if not due:
        print("（无）")


def cmd_export():
    rows = parse_ledger()
    for r in rows:
        n = dl_days(r["deadline"])
        r["daysLeft"] = n if n is not None else None
    stats = {s: sum(1 for r in rows if r["status"] == s) for s in STATUS_FLOW}
    out = {
        "updatedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "total": len(rows),
        "stats": stats,
        "active": sum(1 for r in rows if r["status"] in ACTIVE),
        "rows": rows,
    }
    with open(LEDGER_JSON, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    print(f"已导出 {LEDGER_JSON}（{len(rows)} 条）")
    return out


def fingerprint(company, position, url=""):
    """同一企业 + 同一岗位只保留一条台账记录。

    刻意**不把链接纳入指纹**：站点上同一岗位常挂多条记录（不同 jobId、
    不同公告链接），对求职者而言那是同一个机会，投一次就够了。
    把链接算进去会让它们各占一行，台账被同质条目灌满。

    两个约束，缺一个就会重复收岗位：
    1. 结果必须写进台账并且能解析回来（早先只放内存、台账写随机哈希，第二次认不出）
    2. 所有调用方必须用同一段 position 切片（早先一处 [:60] 一处 [:40]，
       同岗位算出两个指纹，跨入口去重失效）
    """
    raw = f"{company}|{(position or '')[:FINGERPRINT_LEN]}"
    return "n" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:11]


def cmd_add_new():
    """只把「当日增量清单里的画像命中岗位」追加进台账。

    这是给每日自动化用的：--import 按剩余天数从头挑，跑第二次不会带进新的；
    增量场景要的是「这次新冒出来、且命中画像」的那批，所以读 new_jobs.py 的产物。
    """
    import glob
    files = sorted(glob.glob(os.path.join(DATA, "新增岗位", "*_画像命中.csv")))
    if not files:
        print("data/新增岗位/ 下没有画像命中清单，跳过。")
        return 0
    latest = files[-1]
    rows = parse_ledger()
    have = {r["id"] for r in rows}

    added, skipped = 0, 0
    with open(latest, encoding="utf-8-sig") as fh:
        for rec in csv.DictReader(fh):
            url = rec.get("公告链接") or ""
            company = (rec.get("企业 / 公告标题") or "").strip()
            if not company:
                continue
            position = (rec.get("岗位 / 专业方向") or "")[:60]
            key = fingerprint(company, position, url)
            if key in have:
                skipped += 1
                continue
            now = datetime.now().strftime("%Y-%m-%d %H:%M")
            rows.append({
                "id": key,
                "company": company,
                "position": position,
                "city": rec.get("工作地点") or "",
                "deadline": rec.get("截止日期") or "尽快投递",
                "status": "待投递",
                "event": "",
                "note": "自动化追加 " + os.path.basename(latest)[:10],
                "updated": now,
            })
            have.add(key)
            added += 1

    if not added:
        print(f"最新增量清单（{os.path.basename(latest)}）无新岗位可追加"
              f"（已存在 {skipped} 条）。")
        return 0
    write_ledger(rows)
    print(f"已从 {os.path.basename(latest)} 追加 {added} 条"
          f"（去重跳过 {skipped} 条），台账共 {len(rows)} 条")
    return 0


def cmd_report():
    rows = parse_ledger()
    print("=" * 74)
    print(f"投递台账  {LEDGER}")
    print(f"共 {len(rows)} 条")
    print("=" * 74)
    if not rows:
        print("\n台账为空。用 `python job/tracker.py --import` 从画像命中清单导入候选。")
        return
    print(f"\n{'状态':10s} {'数量':>4s}")
    for s in STATUS_FLOW:
        n = sum(1 for r in rows if r["status"] == s)
        if n:
            print(f"  {s:8s} {n:>4d}  {'#' * min(n, 40)}")

    soon = []
    for r in rows:
        if r["status"] not in ACTIVE:
            continue
        n = dl_days(r["deadline"])
        if n is not None and 0 <= n <= 7:
            soon.append((n, r["deadline"], r))
    soon.sort(key=lambda x: (x[0], x[1], x[2]["id"]))
    if soon:
        print(f"\n【7 天内截止】{len(soon)} 条")
        for n, _, r in soon:
            print(f"  剩 {n:2d} 天  {r['company'][:26]:26s} {r['status']}")
    print("\n提示：--import 导入候选 / --set 更新状态 / --due 看临近截止 / --export 供看板读取")


def main():
    ap = argparse.ArgumentParser(description="秋招投递台账")
    ap.add_argument("--import", dest="do_import", action="store_true", help="从画像命中清单导入")
    ap.add_argument("--add-new", dest="add_new", action="store_true",
                    help="只追加最新增量清单里的画像命中岗位（供每日自动化调用）")
    ap.add_argument("--top", type=int, default=50, help="导入条数上限（默认 50）")
    ap.add_argument("--add", metavar="ID", help="单独加入某个岗位")
    ap.add_argument("--set", nargs=2, metavar=("ID", "STATUS"), help="更新状态")
    ap.add_argument("--note", default="", help="配合 --set 写备注")
    ap.add_argument("--event", default="", help="配合 --set 写日程，如笔试时间")
    ap.add_argument("--due", action="store_true", help="只看临近截止")
    ap.add_argument("--days", type=int, default=7, help="配合 --due，默认 7 天")
    ap.add_argument("--export", action="store_true", help="导出看板消费的 JSON")
    args = ap.parse_args()

    if args.do_import:
        cmd_import(args.top)
    elif args.add_new:
        sys.exit(cmd_add_new())
    elif args.add:
        cmd_add(args.add)
    elif args.set:
        cmd_set(args.set[0], args.set[1], args.note, args.event)
    elif args.due:
        cmd_due(args.days)
    elif args.export:
        cmd_export()
    else:
        cmd_report()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
