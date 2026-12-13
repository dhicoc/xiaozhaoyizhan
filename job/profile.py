# -*- coding: utf-8 -*-
"""
个人档案管理：读 / 写 / 补录 / 缺口检查。

    python job/profile.py                     # 查看档案完整度与缺口
    python job/profile.py --missing           # 只列出待补录字段（按网申高频排序）
    python job/profile.py --set intent.expectedSalary "8000-12000 元/月"
    python job/profile.py --set identity.politicalStatus 共青团员 --note "2026-09 确认"
    python job/profile.py --export            # 导出扁平 JSON，供其它模块消费

档案文件：job/profile.json（唯一事实来源）
"""
import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import profile_schema as ps

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOB = os.path.join(BASE, "job")
PROFILE = os.path.join(JOB, "profile.json")
CHANGELOG = os.path.join(JOB, "profile_changelog.json")


def load(path=PROFILE):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save(profile, path=PROFILE):
    """原子写入，避免中途失败留下半个档案。"""
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(profile, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def log_change(path, action, note, old="", new=""):
    rec = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "field": path,
        "action": action,
        "old": old,
        "new": new,
        "note": note,
    }
    data = []
    if os.path.exists(CHANGELOG):
        with open(CHANGELOG, encoding="utf-8") as fh:
            data = json.load(fh)
    data.append(rec)
    with open(CHANGELOG, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)


def init_profile(force=False):
    if os.path.exists(PROFILE) and not force:
        print(f"档案已存在：{PROFILE}")
        print("（如需用母版简历重新初始化，加 --force，旧档会备份为 .bak）")
        return load()
    prof = ps.seed_from_resume()
    save(prof)
    print(f"已从母版简历建立档案：{PROFILE}")
    known, total, _ = ps.coverage(prof)
    print(f"初始完整度：{known}/{total} 字段已确定")
    return prof


def _split_path(path):
    """把 education[0].majorCode 拆成 ['education', 0, 'majorCode']。

    与 fill.mjs 的 getPath 保持同一套语义 —— 两边的字段路径写法必须一致，
    否则档案里写进去的路径和填表时读的路径会对不上。
    注意：早期版本用 path.split(".") 直接切，会把 education[0] 当成一个
    字典键，于是写出一个名为 "education[0]" 的垃圾顶层键、真正的数组纹丝不动。
    """
    out = []
    for seg in path.split("."):
        m = re.match(r"^([^\[]+)((?:\[\d+\])*)$", seg)
        if not m:
            raise SystemExit(f"路径段 {seg!r} 无法解析（应为 a.b[0].c 形式）")
        out.append(m.group(1))
        out.extend(int(i) for i in re.findall(r"\[(\d+)\]", m.group(2)))
    return out


def set_field(path, value, note=""):
    """按点号路径写入字段，支持数组下标（education[0].major）。

    路径不存在时按下一段是否为下标决定新建 dict 还是 list。
    """
    prof = load()
    if prof is None:
        prof = init_profile()

    parts = _split_path(path)
    cur = prof
    for i, part in enumerate(parts[:-1]):
        nxt = parts[i + 1]
        if isinstance(part, int):
            if not isinstance(cur, list):
                raise SystemExit(f"路径 {path}：{part} 处应为数组，实际是 {type(cur).__name__}")
            while len(cur) <= part:
                cur.append({})
            if cur[part] is None:
                cur[part] = [] if isinstance(nxt, int) else {}
            cur = cur[part]
        else:
            if not isinstance(cur, dict):
                raise SystemExit(f"路径 {path}：{part} 处应为对象，实际是 {type(cur).__name__}")
            if cur.get(part) is None:
                cur[part] = [] if isinstance(nxt, int) else {}
            cur = cur[part]

    last = parts[-1]
    old = cur[last] if isinstance(cur, list) else cur.get(last)
    if isinstance(old, dict) and "value" in old:
        old_val = old.get("value", "")
        cur[last] = ps.field(value, ps.SRC_USER, note)
    else:
        old_val = old if isinstance(old, str) else ""
        cur[last] = ps.field(value, ps.SRC_USER, note)

    save(prof)
    log_change(path, "set", note, old_val, value)
    print(f"已写入 {path} = {value!r}")
    if old_val:
        print(f"  （原值：{old_val!r}）")
    return prof


def missing(profile=None, high_first=True):
    """列出网申字段清单中档案尚未覆盖的项。"""
    prof = profile or load()
    if prof is None:
        raise SystemExit("档案不存在，先运行 python job/profile.py 初始化")
    gaps = []
    seen = set()
    for path, names, required, note in ps.FORM_FIELDS:
        f = ps.get(prof, path)
        if isinstance(f, dict) and f.get("source") == ps.SRC_UNKNOWN:
            key = path
            if key in seen:
                continue
            seen.add(key)
            gaps.append({"path": path, "formNames": names, "required": required, "note": note})
    if high_first:
        gaps.sort(key=lambda g: (not g["required"], g["path"]))
    return gaps


def report(profile=None, only_missing=False):
    prof = profile or load()
    if prof is None:
        print("档案不存在。运行 `python job/profile.py` 初始化。")
        return
    known, total, flat = ps.coverage(prof)
    print("=" * 74)
    print(f"个人档案  {PROFILE}")
    print(f"完整度 {known}/{total} = {known/total*100:.0f}%")
    print("=" * 74)

    if only_missing:
        gaps = missing(prof)
        print(f"\n待补录 {len(gaps)} 项（按网申出现频率排序）\n")
        print(f"  {'必填':4s} {'档案路径':34s} 网申常见字段名")
        print("  " + "-" * 70)
        for g in gaps:
            mark = "  ★ " if g["required"] else "    "
            names = " / ".join(g["formNames"][:3])
            print(f"{mark}{g['path']:34s} {names}")
            if g["note"]:
                print(f"      {'':34s}   └ {g['note']}")
        return

    # 分组展示已确定内容
    print()
    for group, label in (("identity", "身份信息"), ("contact", "联系方式"),
                         ("intent", "求职意向")):
        print(f"【{label}】")
        for k, f in (prof.get(group) or {}).items():
            mark = "·" if f.get("source") == ps.SRC_UNKNOWN else "✓"
            val = f.get("value") or "（待补录）"
            print(f"  {mark} {k:20s} {val}")
        print()

    gaps = missing(prof)
    req_gaps = [g for g in gaps if g["required"]]
    print(f"【待补录】共 {len(gaps)} 项，其中高频必填 {len(req_gaps)} 项")
    if req_gaps:
        print("  高频必填：")
        for g in req_gaps:
            print(f"    - {g['path']:32s} → {' / '.join(g['formNames'][:2])}")
        print("\n  用 --set 补录，例如：")
        print(f"    python job/profile.py --set {req_gaps[0]['path']} \"...\"")


def export(profile=None):
    """导出扁平 JSON，供简历生成器 / 网申助手消费。"""
    prof = profile or load()
    flat = ps.flat_fields(prof)
    out = {p: f.get("value", "") for p, f in flat.items()}
    path = os.path.join(JOB, "profile.flat.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    print(f"已导出 {path}（{len(out)} 个字段）")
    return out


def main():
    ap = argparse.ArgumentParser(description="个人档案管理")
    ap.add_argument("--init", action="store_true", help="从母版简历初始化档案")
    ap.add_argument("--force", action="store_true", help="配合 --init，覆盖已有档案（备份为 .bak）")
    ap.add_argument("--set", nargs=2, metavar=("PATH", "VALUE"), help="写入某字段")
    ap.add_argument("--note", default="", help="配合 --set，记录补录说明")
    ap.add_argument("--missing", action="store_true", help="只列出待补录字段")
    ap.add_argument("--export", action="store_true", help="导出扁平 JSON")
    args = ap.parse_args()

    if args.init or not os.path.exists(PROFILE):
        init_profile(force=args.force)
        if args.init:
            return

    if args.set:
        set_field(args.set[0], args.set[1], args.note)
        return
    if args.export:
        export()
        return
    report(only_missing=args.missing)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
