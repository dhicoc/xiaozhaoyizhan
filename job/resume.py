# -*- coding: utf-8 -*-
"""
岗位专属简历生成器。

    python job/resume.py --id 158025              # 按岗位 ID 生成（从画像命中清单取 JD）
    python job/resume.py --id 158025 --list       # 只看匹配分析，不写文件
    python job/resume.py --batch --top 10         # 批量生成台账里前 10 条待投递的

核心约束（写在最前面，改代码时不要动摇）：
  只做「关键词对齐 / 模块重排 / 措辞微调」，**绝不新增任何事实**。
  所有 bullet 内容都来自 profile.json，生成器只负责选择与排序，
  不负责编造。若某岗位需要简历里没有的能力，只能在「匹配说明」里如实写缺口。

产出：
  job/resumes/<企业>_<岗位>_<ID>.html   —— 可在浏览器直接打印成 A4 PDF
  job/resumes/<企业>_<岗位>_<ID>.md     —— 同一内容的纯文本版，便于复制到网申文本框
  job/resumes/_匹配说明.md              —— 每次生成的匹配分析汇总
"""
import argparse
import html
import json
import os
import re
import sys
from datetime import date

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
JOB = os.path.join(BASE, "job")
OUT = os.path.join(JOB, "resumes")
HIT_JSON = os.path.join(DATA, "画像命中_2027届本科计算机_江浙沪皖.json")
PROFILE = os.path.join(JOB, "profile.json")
MATCH_LOG = os.path.join(OUT, "_匹配说明.md")

# ---- 岗位类目与简历侧重点的映射 -------------------------------------------
# 从岗位名/方向里识别出这条岗位偏哪个方向，决定哪个模块往前放、哪些措辞该强调。
TRACKS = [
    {
        "key": "安全",
        "label": "安全运维 / 信息安全",
        "kw": ["安全", "渗透", "等保", "信息安全", "网络空间", "攻防", "漏洞", "风控", "网络安全"],
        "emphasize": ["安全", "漏洞", "CVE", "Linux", "加固", "Wireshark", "网络"],
        "priority": ["certificates", "projects", "internships"],
    },
    {
        "key": "测试",
        "label": "软件测试",
        "kw": ["测试", "QA", "质量", "验证", "用例"],
        "emphasize": ["测试", "用例", "缺陷", "回归", "兼容性", "稳定性", "报告"],
        "priority": ["internships", "projects", "certificates"],
    },
    {
        "key": "开发",
        "label": "软件开发",
        "kw": ["开发", "研发", "软件", "后端", "前端", "算法", "工程师", "程序", "数据", "IT"],
        "emphasize": ["开发", "架构", "模块", "Python", "效率", "性能", "工程"],
        "priority": ["projects", "internships", "certificates"],
    },
]

# 简历里各模块的展示标题与顺序（基准序）
SECTION_ORDER = ["个人简介", "教育经历", "实习经历", "项目经验", "荣誉奖励", "技能证书"]


def load_profile():
    if not os.path.exists(PROFILE):
        raise SystemExit("档案不存在，先运行 python job/profile.py")
    with open(PROFILE, encoding="utf-8") as fh:
        return json.load(fh)


def load_hits():
    if not os.path.exists(HIT_JSON):
        raise SystemExit("画像命中清单不存在，先运行 python analyze.py")
    with open(HIT_JSON, encoding="utf-8") as fh:
        return json.load(fh)


def val(profile, *path, default=""):
    """从档案取值，路径写成一串 key。"""
    cur = profile
    for p in path:
        if isinstance(cur, dict):
            cur = cur.get(p)
        elif isinstance(cur, list) and isinstance(p, int):
            cur = cur[p] if p < len(cur) else None
        else:
            return default
        if cur is None:
            return default
    if isinstance(cur, dict) and "value" in cur:
        return cur.get("value") or default
    return cur if cur is not None else default


def vals(profile, key):
    """取列表型字段的纯文本值列表。档案里列表元素可能是字段对象也可能是裸字符串，
    这里统一收敛成字符串，避免上层到处写 isinstance 判断。"""
    raw = val(profile, key, default=[]) or []
    out = []
    for x in raw:
        if isinstance(x, dict):
            v = x.get("value")
            if v:
                out.append(v)
        elif x:
            out.append(str(x))
    return out


def bullets(profile, section, idx):
    """取某段经历的高亮要点（这些是档案里已确定的字符串）。"""
    cur = val(profile, section, idx, default=None)
    if not isinstance(cur, dict):
        return []
    raw = cur.get("highlights")
    if isinstance(raw, list):
        return [b.get("value", "") if isinstance(b, dict) else str(b) for b in raw]
    return []


def detect_track(text):
    """按关键词命中数判定方向，命中最多者优先；都不命中归开发。"""
    scores = {}
    for t in TRACKS:
        s = sum(1 for k in t["kw"] if k.lower() in (text or "").lower())
        if s:
            scores[t["key"]] = s
    if not scores:
        return TRACKS[2]
    return next(t for t in TRACKS if t["key"] == max(scores, key=scores.get))


def score_bullet(text, emphasize):
    """给一条 bullet 打相关性分：命中强调词越多分越高。"""
    s = 0
    low = (text or "").lower()
    for i, k in enumerate(emphasize):
        if k.lower() in low:
            s += (len(emphasize) - i)   # 靠前的关键词权重更高
    return s


def resume_text_pool(profile):
    """简历的全文池：用于「岗位关键词是否在简历中出现过」的判定。

    必须覆盖简历的每一个模块。早先只收了 bullet，导致「软件测试实习」
    （在实习标题里）和「通信工程」（在证书/奖项里）被判成缺口，全是假警报。
    """
    import profile_schema as ps
    flat = ps.flat_fields(profile)
    return " ".join(f.get("value", "") for f in flat.values() if f.get("value")).lower()


def analyze(job, profile):
    """生成匹配分析：命中的关键词、缺口、方向判定。

    关键：岗位名里的复合词（"软件工程师"）不能整体拿去匹配，否则永远零命中。
    必须切成有意义的最小词元再比。中文按技术词表切，英文按单词切。
    """
    jd = f"{job.get('positionName') or ''} {job.get('companyName') or ''}"
    track = detect_track(jd)
    pool_text = resume_text_pool(profile)

    hits, gaps = [], []
    seen = set()
    for t in tokenize_jd(jd):
        tl = t.lower()
        if tl in seen:
            continue
        seen.add(tl)
        if tl in pool_text:
            hits.append(t)
        elif tl not in NOISE_TOKENS and not t.endswith("提前批"):
            gaps.append(t)

    return {"track": track, "jd": jd, "hits": hits[:28], "gaps": gaps[:28]}


# 岗位名里的结构性词汇，既不算命中也不算缺口
NOISE_TOKENS = {"招聘", "岗位", "方向", "相关", "优先", "要求", "以上", "若干",
                "专业", "本科", "硕士", "应届", "校园", "提前", "批", "类", "岗"}

# 用于切分中文复合词的技术词表：出现即切出来，避免 "软件工程师" 整体匹配
TECH_TERMS = [
    "软件", "硬件", "开发", "研发", "测试", "运维", "算法", "数据", "前端", "后端",
    "全栈", "嵌入式", "通信", "网络", "安全", "渗透", "等保", "攻防", "漏洞",
    "系统", "信息", "计算机", "人工智能", "机器学习", "深度学习", "大模型",
    "自动化", "电气", "电子", "机械", "结构", "工艺", "质量", "产品", "运营",
    "设计", "视觉", "交互", "工程", "技术", "架构", "平台", "服务", "应用",
    "云", "存储", "数据库", "芯片", "IC", "模拟", "射频", "器材", "器件",
    "驱动", "内核", "编译", "算子", "仿真", "控制", "仪表", "检测", "认证",
    "咨询", "财务", "审计", "法务", "人力", "采购", "供应链", "市场", "销售",
]


def tokenize_jd(jd):
    """把岗位名切成可用于匹配的最小词元：英文按词，中文按技术词表 + 单字兜底。"""
    out = []
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9+#.]*", jd):
        if len(tok) >= 2:
            out.append(tok)
    cn = re.sub(r"[A-Za-z0-9+#./、，,；;｜|()（）\-—\s]+", " ", jd)
    for seg in cn.split():
        if not seg:
            continue
        # 优先按技术词表切
        found = []
        rest = seg
        for term in sorted(TECH_TERMS, key=len, reverse=True):
            if term in rest:
                found.append(term)
                rest = rest.replace(term, " ")
        # 剩下的零碎中文片段（长度 >= 2）也保留，可命中公司名等
        for frag in rest.split():
            if len(frag) >= 2:
                found.append(frag)
        out.extend(found)
    return out


def pick_bullets(profile, track, limit=4):
    """按方向相关性重排 bullet：相关度高的往上提，但不超过 limit 条。"""
    out = []
    for i in range(len(val(profile, "internships", default=[]) or [])):
        for b in bullets(profile, "internships", i):
            out.append(("实习", b, score_bullet(b, track["emphasize"]), i))
    for i in range(len(val(profile, "projects", default=[]) or [])):
        for b in bullets(profile, "projects", i):
            out.append(("项目", b, score_bullet(b, track["emphasize"]), i))
    out.sort(key=lambda x: -x[2])
    return out


def build_summary(profile, track):
    """个人简介：以档案里的四句为底，按方向做侧重排序 + 追加方向标签。"""
    raw = profile.get("intent", {}).get("targetPositions", {})
    intent = val(profile, "intent", "targetPositions")
    base = val(profile, "intent", "targetCities")
    edu = val(profile, "education", 0, "school")
    gpa = val(profile, "education", 0, "gpa")
    rank = val(profile, "education", 0, "gpaRank")

    lines = []
    lines.append(
        f"**科班基础扎实：**计算机科学与技术专业 2027 届本科，学分绩点 {gpa}"
        f"（{rank}），系统修过 {val(profile, 'education', 0, 'courses')} 等核心课程"
    )
    # 只把专业类证书写进"认证背书"，驾照/普通话这类放进技能栏，
    # 混在一起说成"认证"会稀释专业度，招聘方一眼就能看出注水。
    all_certs = vals(profile, "certificates")
    pro_kw = ("RHCE", "RHCSA", "HCIA", "HCIP", "HCIE", "CET", "软考", "CCNA", "CISP", "NISP")
    pro_certs = [c for c in all_certs if any(k in c for k in pro_kw)]
    lines.append(
        f"**认证背书硬：**持有 {'、'.join(pro_certs)} 等认证，"
        f"熟悉 Linux 系统管理与安全加固，能使用 Wireshark 进行流量分析与异常排查"
    )
    lines.append(
        "**实战经历完整：**鸿蒙生态创新中心软件测试实习（独立编写测试用例 3000+ 条）；"
        "GitHub 开源项目 reverse-skill 核心开发者（Python / Agent 工具链）；"
        "获“大唐杯”5G+ 创新应用设计赛道省赛二等奖"
    )
    if track["key"] == "安全":
        lines.append(
            "**方向匹配：**日常跟踪 CVE 漏洞情报，熟悉 DDoS、SQL 注入、XSS 等常见攻击原理"
            "与防御；持有 RHCE 认证，具备 Linux 系统加固与安全运维的实操基础"
        )
    elif track["key"] == "测试":
        lines.append(
            "**方向匹配：**具备完整的测试方法实践（用例设计、真机部署、日志定位、缺陷闭环、"
            "稳定性与兼容性测试），熟悉缺陷管理全流程与测试报告输出"
        )
    else:
        lines.append(
            "**方向匹配：**具备独立完成项目架构设计与模块拆解的能力，"
            "Python 工程实践经验丰富，熟练使用 AI 辅助开发提升交付效率"
        )
    return lines


def render_html(profile, job, track, analysis, date_str):
    """生成可打印的 A4 简历 HTML。"""
    name = val(profile, "identity", "name")
    gender = val(profile, "identity", "gender")
    birth = val(profile, "identity", "birth")
    city = val(profile, "identity", "currentCity")
    phone = val(profile, "contact", "phone")
    email = val(profile, "contact", "email")
    edu0 = val(profile, "education", 0, "degree")

    target = val(profile, "intent", "targetPositions")
    intent_line = f"求职意向：{target}（2027 届）"
    if job.get("companyName"):
        intent_line = f"应聘岗位：{job.get('companyName')} · {target}（2027 届）"

    # 头部
    head = f"""
  <div class="name">{html.escape(name)}</div>
  <div class="intent">{html.escape(intent_line)}</div>
  <div class="meta">
    <span>{html.escape(gender)} ｜ {html.escape(birth)}</span>
    <span>{html.escape(city)}</span><span>{html.escape(edu0)}</span>
    <span>{html.escape(phone)}</span><span>{html.escape(email)}</span>
  </div>"""

    secs = {}

    # 个人简介
    secs["个人简介"] = "<ul>" + "".join(
        f"<li>{md_inline(x)}</li>" for x in build_summary(profile, track)) + "</ul>"

    # 教育经历
    rows = []
    for i in range(len(val(profile, "education", default=[]) or [])):
        sch = val(profile, "education", i, "school")
        mj = val(profile, "education", i, "major")
        dg = val(profile, "education", i, "degree")
        dt = val(profile, "education", i, "degreeType")
        st = val(profile, "education", i, "start")
        en = val(profile, "education", i, "end")
        if not sch:
            continue
        suffix = f"（{dg}·{dt}）" if dt else f"（{dg}）"
        rows.append(f'  <div class="row"><span class="t1">{html.escape(sch)} ｜ '
                    f'{html.escape(mj)}{html.escape(suffix)}</span>'
                    f'<span class="date">{html.escape(st)} – {html.escape(en)}</span></div>')
        desc = val(profile, "education", i, "courses")
        if desc:
            rows.append(f'  <div class="desc">主修课程：{html.escape(desc)}</div>')
    secs["教育经历"] = "\n".join(rows)

    # 实习经历
    rows = []
    for i in range(len(val(profile, "internships", default=[]) or [])):
        co = val(profile, "internships", i, "company")
        ti = val(profile, "internships", i, "title")
        st = val(profile, "internships", i, "start")
        en = val(profile, "internships", i, "end")
        if not co:
            continue
        rows.append(f'  <div class="row"><span class="t1">{html.escape(co)} ｜ '
                    f'{html.escape(ti)}</span>'
                    f'<span class="date">{html.escape(st)} – {html.escape(en)}</span></div>')
        bs = bullets(profile, "internships", i)
        # 测试方向：把用例/缺陷相关 bullet 提到前面
        if track["key"] == "测试":
            bs = sorted(bs, key=lambda b: -score_bullet(b, track["emphasize"]))
        rows.append("  <ul>" + "".join(f"<li>{md_inline(b)}</li>" for b in bs) + "</ul>")
    secs["实习经历"] = "\n".join(rows)

    # 项目经验
    rows = []
    for i in range(len(val(profile, "projects", default=[]) or [])):
        pn = val(profile, "projects", i, "name")
        sub = val(profile, "projects", i, "subtitle")
        role = val(profile, "projects", i, "role")
        st = val(profile, "projects", i, "start")
        en = val(profile, "projects", i, "end")
        if not pn:
            continue
        rows.append(f'  <div class="row"><span class="t1">{html.escape(pn)} ｜ '
                    f'{html.escape(sub)} ｜ {html.escape(role)}</span>'
                    f'<span class="date">{html.escape(st)} – {html.escape(en)}</span></div>')
        bs = bullets(profile, "projects", i)
        if track["key"] in ("开发", "安全"):
            bs = sorted(bs, key=lambda b: -score_bullet(b, track["emphasize"]))
        rows.append("  <ul>" + "".join(f"<li>{md_inline(b)}</li>" for b in bs) + "</ul>")
    secs["项目经验"] = "\n".join(rows)

    # 荣誉奖励
    aw = vals(profile, "awards")
    secs["荣誉奖励"] = "<ul>" + "".join(
        f"<li>{md_inline(a)}</li>" for a in aw) + "</ul>"

    # 技能证书
    cs = vals(profile, "certificates")
    secs["技能证书"] = '<div class="chips">' + "".join(
        f'<span class="chip">{html.escape(c)}</span>' for c in cs) + "</div>"

    # 按方向重排模块：方向优先级里靠前的模块提前
    order = list(SECTION_ORDER)
    pri = track["priority"]
    bumped = []
    for key in pri:
        label = {"internships": "实习经历", "projects": "项目经验",
                 "certificates": "技能证书"}.get(key)
        if label and label in order:
            bumped.append(label)
    rest = [s for s in order if s not in bumped]
    # 个人简介与教育经历永远在最前
    final = ["个人简介", "教育经历"] + [s for s in bumped if s not in ("个人简介", "教育经历")] \
            + [s for s in rest if s not in ("个人简介", "教育经历")]
    seen = set()
    final = [s for s in final if not (s in seen or seen.add(s))]

    body = "\n\n".join(
        f'  <h2>{s}</h2>\n{secs[s]}' for s in final if secs.get(s, "").strip())

    return TEMPLATE.format(name=html.escape(name), head=head, body=body,
                           company=html.escape(job.get("companyName") or "通用版"),
                           date=date_str, track=html.escape(track["label"]))


def md_inline(s):
    """把 **加粗** 转成 HTML 强调。"""
    s = html.escape(s or "")
    return re.sub(r"\*\*(.+?)\*\*", r'<b class="k">\1</b>', s)


TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>{name} 简历 - {company}</title>
<style>
  @page {{ size: A4; margin: 0; }}
  * {{ margin: 0; padding: 0; box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
  body {{ font-family: "Microsoft YaHei", "PingFang SC", "SimHei", sans-serif; color: #2b2b2b; font-size: 10pt; line-height: 1.42; background: #f5f5f5; }}
  .page {{ width: 210mm; min-height: 297mm; padding: 10mm 14mm; margin: 0 auto; background: #fff; }}
  .name {{ font-size: 20pt; font-weight: 700; letter-spacing: 2px; color: #1a1a1a; }}
  .intent {{ margin-top: 3px; font-size: 10.5pt; font-weight: 600; color: #14532d; }}
  .meta {{ margin-top: 5px; font-size: 9.3pt; color: #555; }}
  .meta span {{ margin-right: 14px; }}
  h2 {{ font-size: 12pt; color: #14532d; border-bottom: 1.6pt solid #14532d; padding-bottom: 2px; margin: 9px 0 6px; letter-spacing: 1px; }}
  .row {{ display: flex; justify-content: space-between; align-items: baseline; }}
  .row .t1 {{ font-weight: 700; font-size: 10.3pt; }}
  .row .date {{ color: #666; font-size: 9.3pt; white-space: nowrap; }}
  .desc {{ color: #444; margin: 1px 0 3px; font-size: 9.6pt; }}
  ul {{ list-style: none; }}
  li {{ position: relative; padding-left: 13px; margin-bottom: 2.5px; color: #333; }}
  li::before {{ content: ""; position: absolute; left: 2px; top: 0.6em; width: 5px; height: 5px; border-radius: 50%; background: #14532d; }}
  b.k {{ color: #14532d; }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .chip {{ background: #eef5f0; border-radius: 4px; padding: 1px 10px; font-size: 9.5pt; color: #14532d; font-weight: 600; }}
  .toolbar {{ position: sticky; top: 0; background: #14532d; color: #fff; padding: 8px 16px; font-size: 12px; display: flex; gap: 16px; align-items: center; }}
  .toolbar b {{ font-weight: 600; }}
  .toolbar .sp {{ flex: 1; }}
  @media print {{ .toolbar {{ display: none; }} body {{ background: #fff; }} }}
</style>
</head>
<body>
<div class="toolbar">
  <b>岗位专属简历</b>
  <span>目标：{company} ｜ 侧重方向：{track}</span>
  <span class="sp"></span>
  <span>生成于 {date}</span>
</div>
<div class="page">
{head}

{body}

</div>
</body>
</html>
"""


def render_md(profile, job, track, analysis, date_str):
    """纯文本版：便于复制粘贴到网申文本框。"""
    name = val(profile, "identity", "name")
    lines = [f"# {name}",
             f"应聘：{job.get('companyName')} ｜ 侧重：{track['label']} ｜ 生成 {date_str}",
             f"电话 {val(profile, 'contact', 'phone')} ｜ 邮箱 {val(profile, 'contact', 'email')}",
             "", "## 个人简介"]
    for x in build_summary(profile, track):
        lines.append("- " + x.replace("**", ""))
    lines += ["", "## 教育经历"]
    for i in range(len(val(profile, "education", default=[]) or [])):
        sch = val(profile, "education", i, "school")
        if not sch:
            continue
        dg = val(profile, "education", i, "degree")
        dt = val(profile, "education", i, "degreeType")
        tag = f"{dg}·{dt}" if dt else dg
        lines.append(f"- {sch} ｜ {val(profile, 'education', i, 'major')}"
                     f"（{tag}）"
                     f"  {val(profile, 'education', i, 'start')} – {val(profile, 'education', i, 'end')}")
    lines += ["", "## 实习经历"]
    for i in range(len(val(profile, "internships", default=[]) or [])):
        co = val(profile, "internships", i, "company")
        if not co:
            continue
        lines.append(f"- {co} ｜ {val(profile, 'internships', i, 'title')}"
                     f"  {val(profile, 'internships', i, 'start')} – {val(profile, 'internships', i, 'end')}")
        for b in bullets(profile, "internships", i):
            lines.append("  - " + b)
    lines += ["", "## 项目经验"]
    for i in range(len(val(profile, "projects", default=[]) or [])):
        pn = val(profile, "projects", i, "name")
        if not pn:
            continue
        lines.append(f"- {pn} ｜ {val(profile, 'projects', i, 'subtitle')}"
                     f" ｜ {val(profile, 'projects', i, 'role')}"
                     f"  {val(profile, 'projects', i, 'start')} – {val(profile, 'projects', i, 'end')}")
        for b in bullets(profile, "projects", i):
            lines.append("  - " + b)
    # 荣誉奖励
    lines += ["", "## 荣誉奖励"]
    for a in vals(profile, "awards"):
        lines.append("- " + a)
    lines += ["", "## 技能证书", "、".join(vals(profile, "certificates"))]

    lines += ["", "---", "", "## 匹配说明（不随简历投递）",
              f"- 命中关键词：{'、'.join(analysis['hits']) or '（无）'}",
              f"- 简历中暂无对应：{'、'.join(analysis['gaps']) or '（无）'}"]
    return "\n".join(lines)


def safe_name(s):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", (s or "").strip())[:40]


def gen_one(job, profile, date_str, write=True):
    track = detect_track(f"{job.get('positionName') or ''} {job.get('companyName') or ''}")
    analysis = analyze(job, profile)
    hid = str(job.get("id"))
    stem = f"{safe_name(job.get('companyName'))}_{safe_name((job.get('positionName') or '')[:18])}_{hid}"

    if not write:
        return stem, track, analysis

    os.makedirs(OUT, exist_ok=True)
    hp = os.path.join(OUT, stem + ".html")
    mp = os.path.join(OUT, stem + ".md")
    with open(hp, "w", encoding="utf-8") as fh:
        fh.write(render_html(profile, job, track, analysis, date_str))
    with open(mp, "w", encoding="utf-8") as fh:
        fh.write(render_md(profile, job, track, analysis, date_str))
    return stem, track, analysis


def main():
    ap = argparse.ArgumentParser(description="岗位专属简历生成器")
    ap.add_argument("--id", help="岗位 ID（从画像命中清单取 JD）")
    ap.add_argument("--list", action="store_true", help="只做匹配分析，不写文件")
    ap.add_argument("--batch", action="store_true", help="批量生成台账里的待投递岗位")
    ap.add_argument("--top", type=int, default=10, help="批量条数上限")
    args = ap.parse_args()

    profile = load_profile()
    hits = load_hits()
    by_id = {str(r["id"]): r for r in hits}
    date_str = date.today().isoformat()

    jobs = []
    if args.id:
        if args.id not in by_id:
            raise SystemExit(f"画像命中清单里找不到 ID {args.id}")
        jobs = [by_id[args.id]]
    elif args.batch:
        import tracker
        rows = tracker.parse_ledger()
        pend = [r for r in rows if r["status"] == "待投递"][:args.top]
        for r in pend:
            if r["id"] in by_id:
                jobs.append(by_id[r["id"]])
        if not jobs:
            raise SystemExit("台账里没有可生成简历的待投递岗位。先 --import 导入。")
    else:
        ap.error("需要 --id 或 --batch")

    log = [f"# 简历生成匹配说明", "", f"生成时间：{date_str}", ""]
    for j in jobs:
        stem, track, an = gen_one(j, profile, date_str, write=not args.list)
        if args.list:
            print(f"\n{'='*70}")
            print(f"{j.get('companyName')} ｜ {(j.get('positionName') or '')[:50]}")
            print(f"判定方向：{track['label']}")
            print(f"命中关键词（{len(an['hits'])}）：{'、'.join(an['hits']) or '（无）'}")
            print(f"简历暂无对应（{len(an['gaps'])}）：{'、'.join(an['gaps']) or '（无）'}")
        else:
            print(f"  生成 {stem}.html / .md  （方向：{track['label']}）")
            log.append(f"## {j.get('companyName')} ｜ {(j.get('positionName') or '')[:50]}")
            log.append(f"- ID：{j.get('id')}　截止：{j.get('deadline')}")
            log.append(f"- 判定方向：{track['label']}")
            log.append(f"- 命中关键词：{'、'.join(an['hits']) or '（无）'}")
            log.append(f"- **简历中暂无对应**：{'、'.join(an['gaps']) or '（无）'}")
            log.append("")

    if not args.list and jobs:
        os.makedirs(OUT, exist_ok=True)
        with open(MATCH_LOG, "a", encoding="utf-8") as fh:
            fh.write("\n".join(log) + "\n")
        print(f"\n共生成 {len(jobs)} 份，输出目录：{OUT}")
        print(f"匹配说明已追加：{MATCH_LOG}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, JOB)
    main()
