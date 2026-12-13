# -*- coding: utf-8 -*-
"""
校招驿站 (xiaozhaoyizhan.com) 数据抓取器 v3

后端 api.xiaozhaoyizhan.com 把 industry / companyNature 两个字段以「文字图片」
（base64 PNG）返回，且**按取值缓存**——同一个行业永远对应同一张图。
因此无需按维度翻页反查，只要对各维度取值各取 1 条记录建立
「图片指纹 -> 名称」映射，再全量拉一次即可还原文本，流量降到约 1/4。

特性：页面级缓存、断点续传、限流重试（服务端限流时为 code=200 但 data=null）。

用法：
    python fetch.py                      # 全部阶段，已完成自动跳过
    python fetch.py --force              # 忽略缓存全量重跑
    python fetch.py --stage campus       # 只跑某阶段 campus|civil|merge
    python fetch.py --workers 8          # 调并发
"""
import argparse
import gzip
import hashlib
import json
import math
import os
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

API = "https://api.xiaozhaoyizhan.com/api"
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
CACHE = os.path.join(DATA, "cache")
TOKEN_FILE = os.path.join(BASE, "token.txt")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

PAGE_SIZE = 2000
WORKERS = 6
MAX_RETRY = 8
FORCE = False
TOKEN = ""

_lock = threading.Lock()
_done = 0
_total = 0


def log(msg):
    print(msg, flush=True)


def headers():
    h = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.xiaozhaoyizhan.com",
        "Referer": "https://www.xiaozhaoyizhan.com/",
        "User-Agent": UA,
    }
    if TOKEN:
        h["token"] = TOKEN
        h["Cookie"] = f"token={TOKEN}"
    return h


def _raw_request(path, payload, method, timeout=240):
    url = API + path
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=body, headers=headers(), method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def call(path, payload=None, method="GET"):
    """带指数退避重试；限流表现为 code!=200 或 data=null，一律重试。"""
    last = None
    for attempt in range(MAX_RETRY):
        try:
            r = _raw_request(path, payload, method)
            if r.get("code") != 200 or r.get("data") is None:
                raise RuntimeError(f"业务错误 code={r.get('code')} msg={r.get('msg')}")
            return r
        except Exception as e:  # noqa: BLE001
            last = e
            wait = min(40, 1.5 * (2 ** attempt))
            log(f"    ! 重试 {attempt+1}/{MAX_RETRY} {path} :: {e}  ({wait:.0f}s 后)")
            time.sleep(wait)
    raise RuntimeError(f"{method} {path} 失败: {last}")


def _key(path, payload):
    return hashlib.sha1((path + json.dumps(payload, sort_keys=True)).encode()).hexdigest()[:16]


def cached_call(tag, path, payload=None, method="GET", transform=None):
    d = os.path.join(CACHE, tag)
    os.makedirs(d, exist_ok=True)
    f = os.path.join(d, _key(path, payload) + ".json")
    if os.path.exists(f) and not FORCE:
        with open(f, encoding="utf-8") as fh:
            return json.load(fh)
    r = call(path, payload, method)
    out = transform(r) if transform else r
    tmp = f + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, f)
    return out


def tick():
    global _done
    with _lock:
        _done += 1
        if _done % 5 == 0 or _done == _total:
            log(f"    进度 {_done}/{_total} 页")


def write_json(name, obj):
    path = os.path.join(DATA, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)
    log(f"    -> {name}  {os.path.getsize(path)/1048576:.1f} MB")


def read_json(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as fh:
        return json.load(fh)


def exists(name):
    return os.path.exists(os.path.join(DATA, name))


def pages_needed(total):
    return max(1, math.ceil(total / PAGE_SIZE))


# ------------------------------------------------------- 图片指纹归一化

IMG_FIELDS = ("industry", "companyNature")


def is_image(v):
    return isinstance(v, str) and v.startswith("iVBOR")


def fp(v):
    """把 base64 文字图片折叠成短指纹，普通文本原样保留。"""
    if is_image(v):
        return "img:" + hashlib.md5(v.encode()).hexdigest()[:12]
    return v or ""


def normalize(recs):
    for r in recs:
        for f in IMG_FIELDS:
            if f in r:
                r[f] = fp(r[f])
    return recs


# ------------------------------------------------------- 校招

CAMPUS_BASE = dict(
    pageNum=1, pageSize=PAGE_SIZE, industry="", workLocation="", companyName="",
    positionName="", graduateYear="", educationRequirement="", companyNature="",
    recordTimeEndDate="", deadlineFilter="all", isUrgentDelivery=False,
    recruitmentBatch="", recruitmentStatus="", userRemark="", type="",
)

CAMPUS_KEEP = ["id", "companyName", "industry", "companyNature", "recruitmentBatch",
               "type", "positionName", "workLocation", "graduateYear",
               "educationRequirement", "recordTime", "deadline", "clickCount",
               "announcementUrl", "applicationMethod", "createTime"]


def campus_fetch(page, **over):
    body = dict(CAMPUS_BASE)
    body.update(over)
    body["pageNum"] = page
    over_keys = "_".join(sorted(over))
    tag = "campus" + (("_" + over_keys) if over_keys else "")

    def tf(r):
        d = dict(r["data"])
        d["records"] = normalize(d["records"])
        return {**r, "data": d}

    return cached_call(tag, "/position/campusRecruitment", body, "POST", transform=tf)


def campus_total(**over):
    return campus_fetch(1, **dict(over, pageSize=1))["data"]["total"]


def adapt_page_size(first_records, total, label):
    """
    服务端可能悄悄把 pageSize 压小。若首页返回量小于请求量，说明被限流，
    必须按实际返回量重算分页，否则第 2 页起会整体错位、静默漏数据。
    返回 (是否被压缩, 校正后的 PAGE_SIZE)
    """
    global PAGE_SIZE
    got = len(first_records)
    if total >= PAGE_SIZE and got < PAGE_SIZE and got > 0:
        log(f"  !! {label} 服务端把 pageSize 由 {PAGE_SIZE} 压到 {got}，按实际值自适应")
        PAGE_SIZE = got
        CAMPUS_BASE["pageSize"] = got      # 请求体是从这两个模板复制的，必须同步改
        CIVIL_BASE["pageSize"] = got
        return True, got
    return False, PAGE_SIZE


def build_image_map(dimension, values):
    """对每个取值取 1 条记录，建立 指纹 -> 取值 映射。"""
    m = {}
    for v in values:
        d = campus_fetch(1, pageSize=1, **{dimension: v})["data"]
        recs = d.get("records") or []
        if not recs:
            log(f"    {v}: 无记录，跳过")
            continue
        m[recs[0][dimension]] = v
    log(f"    {dimension} 指纹映射 {len(m)} 项")
    return m


def restore(corpus, dimension, m):
    miss = 0
    for r in corpus:
        v = r.get(dimension, "")
        if v in m:
            r[dimension] = m[v]
        elif isinstance(v, str) and v.startswith("img:"):
            r[dimension] = "未分类"
            miss += 1
    if miss:
        log(f"    !! {dimension} 有 {miss} 条指纹未命中映射")
    return miss


def stage_campus():
    if exists("_campus_corpus.json") and not FORCE:
        log("  校招：命中缓存，跳过")
        return read_json("_campus_corpus.json")

    total = campus_total()
    first = campus_fetch(1)["data"]
    if adapt_page_size(first["records"], total, "校招")[0]:
        first = campus_fetch(1)["data"]        # 分页尺寸变了，第 1 页要重取
    pages = pages_needed(total)
    log(f"  拉取校招全量：{total} 条 / {pages} 页（每页 {PAGE_SIZE}）")
    global _done, _total
    _done, _total = 0, pages
    raw = list(first["records"])
    if pages > 1:
        with ThreadPoolExecutor(WORKERS) as ex:
            futs = [ex.submit(campus_fetch, p) for p in range(2, pages + 1)]
            for f in as_completed(futs):
                raw.extend(f.result()["data"]["records"])
                tick()
    else:
        tick()

    if any(str(r.get("industry", "")).startswith("img:") for r in raw[:200]):
        log("  建立 industry 指纹映射（22 项，各取 1 条）")
        inds = call("/position/getIndustryOptions")["data"]
        restore(raw, "industry", build_image_map("industry", inds))
        log("  建立 companyNature 指纹映射（8 项）")
        nats = [x["value"] for x in call("/position/getEnterpriseNature")["data"]]
        restore(raw, "companyNature", build_image_map("companyNature", nats))
    else:
        log("  接口已返回文本，跳过指纹还原")

    log(f"  实收 {len(raw)} 条，官方计数 {total} 条")
    if len(raw) != total:
        log(f"  !! 数量不一致（差 {total - len(raw)} 条）"
            f"，可能是抓取期间站点有新增/下架，建议重跑本阶段")
    return raw


# ------------------------------------------------------- 公考事业编

CIVIL_BASE = dict(
    pageNum=1, pageSize=PAGE_SIZE, category="", province="", workLocation="",
    educationRequirement="", recruitmentLabel="", majorRequirement="",
    deadlineEndDate="", deadlineFilter="all", announcementTitle="",
    recruitmentStatus="", userRemark="",
)

CIVIL_KEEP = ["id", "announcementTitle", "category", "recordDate", "deadline",
              "positionCount", "recruitmentNumber", "workLocation", "province",
              "educationRequirement", "majorRequirement", "announcementUrl",
              "clickCount", "createTime"]


def civil_fetch(page):
    body = dict(CIVIL_BASE)
    body["pageNum"] = page
    return cached_call("civil", "/position/civilServant", body, "POST")


def civil_total():
    body = dict(CIVIL_BASE)
    body["pageSize"] = 1
    return cached_call("civil_size1", "/position/civilServant", body, "POST")["data"]["total"]


def stage_civil():
    if exists("_civil_corpus.json") and not FORCE:
        log("  公考事业编：命中缓存，跳过")
        return read_json("_civil_corpus.json")
    total = civil_total()
    first = civil_fetch(1)["data"]
    if adapt_page_size(first["records"], total, "公考事业编")[0]:
        first = civil_fetch(1)["data"]
    pages = pages_needed(total)
    log(f"  拉取公考事业编：{total} 条 / {pages} 页（每页 {PAGE_SIZE}）")
    global _done, _total
    _done, _total = 0, pages
    out = list(first["records"])
    if pages > 1:
        with ThreadPoolExecutor(WORKERS) as ex:
            futs = [ex.submit(civil_fetch, p) for p in range(2, pages + 1)]
            for f in as_completed(futs):
                out.extend(f.result()["data"]["records"])
                tick()
    else:
        tick()
    log(f"  实收 {len(out)} 条，官方计数 {total} 条")
    if len(out) != total:
        log(f"  !! 数量不一致（差 {total - len(out)} 条），建议重跑本阶段")
    return out


# ------------------------------------------------------- 汇总

def trim(rec, keep, unknown, ignored=()):
    """按白名单裁剪字段，同时记录接口新增的未知字段（schema 漂移检测）。"""
    for k in rec:
        if k not in keep and k not in ignored:
            unknown.add(k)
    return {k: ("" if rec.get(k) is None else rec.get(k, "")) for k in keep}


def check_schema_drift(unknown, label):
    if unknown:
        log(f"  !! {label} 接口出现白名单外的新字段：{sorted(unknown)}")
        log(f"     这些字段未被采集。如需保留，把它们加进对应的 KEEP 列表后重跑 merge。")
    else:
        log(f"  {label} 无新增字段（schema 未漂移）")


# 接口会返回但本工具刻意不采集的字段：属于登录用户的个人投递状态，匿名请求下恒为空
IGNORED_FIELDS = ("recruitmentStatus", "userRemark")


def stage_merge():
    campus_unknown, civil_unknown = set(), set()
    campus = [trim(r, CAMPUS_KEEP, campus_unknown, IGNORED_FIELDS)
              for r in read_json("_campus_corpus.json")]
    civil = [trim(r, CIVIL_KEEP, civil_unknown, IGNORED_FIELDS)
             for r in read_json("_civil_corpus.json")]

    counts = call("/position/countforCampusRecruitment")["data"]
    civil_counts = call("/position/countforCivilServant")["data"]

    check_schema_drift(campus_unknown, "校招")
    check_schema_drift(civil_unknown, "公考事业编")

    derived_intern = 0
    for r in campus:
        if not r.get("type"):
            r["type"] = "实习" if "实习" in (r.get("recruitmentBatch") or "") else "校招"
        if r["type"] == "实习":
            derived_intern += 1

    dedup = {}
    for r in campus:
        r["source"] = "campus"
        dedup.setdefault(r["id"], r)
    campus = list(dedup.values())
    write_json("campus.json", campus)

    cdedup = {}
    for r in civil:
        r["source"] = "civil"
        cdedup.setdefault(r["id"], r)
    civil = list(cdedup.values())
    write_json("civil.json", civil)

    inds = sorted({r["industry"] for r in campus} - {"", "未分类"})
    nats = sorted({r["companyNature"] for r in campus} - {"", "未分类"})
    meta = {
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "campus_count": len(campus),
        "civil_count": len(civil),
        "industry_options": inds,
        "nature_options": nats,
        "authenticated": TOKEN != "",
        "unclassified_industry": sum(1 for r in campus if r["industry"] in ("", "未分类")),
        "unclassified_nature": sum(1 for r in campus if r["companyNature"] in ("", "未分类")),
        "type_check": {
            "derived_intern": derived_intern,
            "api_intern_count": counts.get("internCount"),
            "derived_spring": len(campus) - derived_intern,
            "api_spring_count": counts.get("springCount"),
            "matched": derived_intern == counts.get("internCount"),
        },
    }
    log(f"  行业覆盖 {len(inds)}/22，未分类 {meta['unclassified_industry']} 条")
    log(f"  性质覆盖 {len(nats)}/8，未分类 {meta['unclassified_nature']} 条")
    log(f"  type 校验：推导实习 {derived_intern} vs 官方 {counts.get('internCount')} "
        f"-> {'一致' if meta['type_check']['matched'] else '不一致'}")

    # 总量交叉校验：实收 vs 官方计数。不一致说明分页漏抓或抓取期间有增删。
    off_campus = counts.get("totalCount")
    off_civil = civil_counts.get("totalCount")
    meta["count_check"] = {
        "campus_local": len(campus), "campus_official": off_campus,
        "civil_local": len(civil), "civil_official": off_civil,
    }
    for label, local, official in (("校招", len(campus), off_campus),
                                   ("公考事业编", len(civil), off_civil)):
        if local == official:
            log(f"  {label}总量校验：实收 {local} = 官方 {official} -> 通过")
        else:
            log(f"  !! {label}总量校验：实收 {local} != 官方 {official}"
                f"（差 {(official or 0) - local}）-> 建议重跑抓取")
    write_json("meta.json", meta)
    return meta


def main():
    global TOKEN, FORCE, WORKERS
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--stage", default="all")
    ap.add_argument("--workers", type=int, default=WORKERS)
    a = ap.parse_args()
    FORCE, WORKERS = a.force, a.workers

    os.makedirs(DATA, exist_ok=True)
    os.makedirs(CACHE, exist_ok=True)
    if os.path.exists(TOKEN_FILE):
        TOKEN = open(TOKEN_FILE, encoding="utf-8").read().strip()
        log(f"已载入 token.txt（{len(TOKEN)} 字符）")

    t0 = time.time()
    stages = ["campus", "civil", "merge"] if a.stage == "all" else [a.stage]

    if "campus" in stages:
        log("=" * 66)
        log("阶段 campus")
        write_json("_campus_corpus.json", stage_campus())

    if "civil" in stages:
        log("=" * 66)
        log("阶段 civil")
        write_json("_civil_corpus.json", stage_civil())

    if "merge" in stages:
        log("=" * 66)
        log("阶段 merge")
        stage_merge()

    log(f"总耗时 {time.time()-t0:.1f}s")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
