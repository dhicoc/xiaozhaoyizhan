# -*- coding: utf-8 -*-
"""
账号库 —— 网申注册/登录的台账。

    python job/accounts.py --sync              # 从台账扫描所有网申站点，生成/补齐账号条目
    python job/accounts.py                     # 查看账号库与注册进度
    python job/accounts.py --todo              # 只看还没注册的站点（按优先级）
    python job/accounts.py --site moka:vivo    # 看某个站点的注册要求与详情
    python job/accounts.py --set moka:vivo --status 已注册 --note "手机号注册，已实名"
    python job/accounts.py --export            # 导出 JSON 供看板消费

为什么粒度是「站点」而不是「平台」（重要）：
  同一套 ATS（如 Moka）下，每家企业是**独立站点、独立账号体系**。
  app.mokahr.com 下 vivo 与另一家企业的账号互不相通。
  按平台记会让「注册过一个 Moka 账号」的错误结论扩散到所有 Moka 企业，
  导致该注册的没注册、直接卡在投递第一步。

凭据策略（硬约束）：
  本模块**不存密码、不存验证码、不存 Cookie/Token**。
  只记「账号标识」（手机号/邮箱，本来就是档案里已有的）+「登录方式」+「进度」。
  密码交给浏览器自己的密码管理器；短信验证码只能本人实收。
  这样即使本文件泄露，也没有任何可直接用于登录的凭据。
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOB = os.path.join(BASE, "job")
DATA = os.path.join(BASE, "data")
LEDGER_JSON = os.path.join(JOB, "ledger.json")
PROFILE = os.path.join(JOB, "profile.json")
ACCOUNTS = os.path.join(JOB, "accounts.json")
HIT_JSON = os.path.join(DATA, "画像命中_2027届本科计算机_江浙沪皖.json")

# 注册/登录进度状态机。顺序即推进方向。
STATUS_FLOW = ["未注册", "待验证", "已注册", "已登录"]
# 完成态：可以开始投递了
READY = {"已注册", "已登录"}

# 站点类型
TYPE_AGGREGATOR = "聚合平台"    # 平台级入口，一个账号可投多家企业
TYPE_COMPANY = "企业自有站"      # 企业独立站点，必须单独注册
TYPE_MIXED = "多企业混合"        # 一个入口下混着多家企业，但拆不出各自站点
TYPE_UNKNOWN = "待确认"

# 判定聚合平台的域名特征
AGGREGATOR_HOSTS = (
    "zhiye.com", "beisen.com", "mokahr.com", "51job.com", "hotjob.cn",
    "zhaopin.com", "chinahr.com", "lagou.com", "liepin.com",
    "shixiseng.com", "yingjiesheng.com", "nowcoder.com",
)


def site_type(url, key):
    """区分「聚合平台」「企业自有站」与「多企业混合」。

    这个区分决定注册策略：
      聚合平台   -> 注册 1 个账号就能投该平台下所有企业，性价比高
      企业自有站 -> 每家都要单独注册，必须挑高价值的再动手
      多企业混合 -> 一个入口挂多家企业但拆不出各自站点，只能逐条看岗位

    ⚠ 教训：**不要想当然地把共享域名当成「一个账号投多家」**。
    早期版本把「拆不出企业段」的站点一律当成聚合平台，于是
    `wecruit.hotjob.cn` 被标成「注册 1 次覆盖 73 家」。
    实测（直接读页面 DOM）推翻了它：
      · 打开该入口，URL 被重定向到某个 SU<id>，标题/页脚都是那一家的名字
      · 页面上没有任何指向其他企业站点的链接，也没有企业切换器
      · 登录/注册入口是**按站点**提供的
      · localStorage 键按 SU id 命名空间隔离（suiteInfo_SU…、navInfo_SU…）
    即：hotjob 系每家企业一个独立 SU 站点，账号不通用。
    所以拆不出企业段时应判为「多企业混合」，而不是聚合平台。
    """
    if not url or key.startswith("unknown:"):
        return TYPE_UNKNOWN
    ent = key.split(":", 1)[1] if ":" in key else ""
    # 兜底键（_总站_）：入口下混着多家企业，但拆不出各自站点。
    # 这不是「注册一次投多家」，而是「需要逐条打开岗位链接确认」。
    if ent.startswith("_总站_"):
        return TYPE_MIXED
    # 通用段要同时查两个集合 —— 子域通用前缀（pc/xyz/xym…）与
    # 路径通用首段（campus/apply…）都意味着「这段不是企业名」。
    # 只查其中一个会漏掉 `51job:pc` 这类键，把它们误报成企业自有站。
    e = ent.lower()
    if e in GENERIC_SEGMENTS or e in GENERIC_SUBS:
        return TYPE_MIXED
    return TYPE_COMPANY


# 非投递站：这些域名指向的是公告页 / 问卷 / 聚合招聘平台，
# 没有「注册本站账号 → 投递」的闭环，纳入账号库只会制造噪音。
NOT_APPLY_HOSTS = (
    "mp.weixin.qq.com",     # 微信公众号文章（公告）
    "wjx.cn", "wjx.top",    # 问卷星（信息收集表）
    "zhipin.com",           # BOSS 直聘（聚合平台，非企业自有投递入口）
    "nowcoder.com",         # 牛客（社区/题库，非投递入口）
    "zhihu.com", "xiaohongshu.com", "bilibili.com",
    "docs.qq.com", "kdocs.cn", "yuque.com", "feishu.cn",
    "youtube.com", "b23.tv",
)

# 共享 ATS 域名 -> 企业标识藏在哪一段
#   "sub"  = 子域名第一段（北森 zhiye.com：orienspace.zhiye.com）
#   "path" = 路径第一段（Moka：app.mokahr.com/campus_apply/vivo）
#   None   = 该域名本身是单入口，无企业维度
SHARED_ATS = {
    "mokahr.com": "path",
    "moka.cn": "path",
    "zhiye.com": "sub",
    "hotjob.cn": "sub",       # crrc.hotjob.cn -> 中国中车
    "myworkdayjobs.com": "sub",
    "greenhouse.io": "path",
    "tupu360.com": "sub",
    "ajinga.com": "sub",
    "daydao.com": "sub",
}

# 子域名里这些段不是企业名（通用前缀）
# wecruit/xyz/xym 这类是 51job 的平台自用子域，挂的是多家企业，不能当企业标识
GENERIC_SUBS = {
    "www", "app", "api", "static", "cdn", "img", "assets", "m", "mobile",
    "campus", "campus_apply", "jobs", "job", "career", "careers", "hr",
    "talent", "recruit", "recruitment", "apply", "portal", "web", "auth",
    "login", "sso", "id", "passport", "account",
    "wecruit", "xyz", "xym", "xiaoyuan", "company", "companydetail",
    "consumer", "pc", "home", "index", "search", "detail",
}

# 51job / hotjob 系的企业标识：SU + 一长串十六进制（如 SU629649680dcad452299568a2）。
# 这是「单企业投递页」的唯一可靠标识 —— 实测每家企业一个 SU 站点，
# 登录/注册与会话状态都按 SU id 隔离，账号不通用。
SU_ID = re.compile(r"^SU[0-9a-f]{16,}$", re.I)

# 企业自建校招站的通用首段（这些段不是企业名，取到就别当企业标识）
GENERIC_SEGMENTS = {
    "campus", "campus-recruitment", "apply", "jobs", "job", "careers", "career",
    "campus_apply", "su", "m", "recruit", "recruitment", "talent", "hr", "www",
    "index", "home", "portal", "web", "app", "static", "api", "s",
    # 共享 ATS 的平台自用路径段 —— 它们本身不是企业，取了会造出
    # `moka:social-recruitment` 这种把多家企业混成一笔的假站点键
    "social-recruitment", "social_recruitment", "socialrecruitment",
    "school", "school-recruitment", "campusrecruitment", "campus-recruitment",
    "company", "companydetail", "consumer", "wechat", "external", "all",
    "position", "positions", "detail", "list", "project-detail", "young",
    "pages", "webapp", "index.html",
    # 51job 平台模块名 —— 看着像企业段，其实是系统页面名。
    # 这些入口下挂的是多家企业（如 vuectmjobs 下同时有公诚咨询与中车长江）。
    "vuectmjobs", "applyaspx", "societyhtml", "xyzp", "pc",
    # hotjob 系的页面模板段（www.hotjob.cn/wt/EY/mobweb/v8/index 里的
    # wt / mobweb / v8 / index 都是模板名，只有 EY 是企业）
    "wt", "mobweb", "v8", "v9", "pb", "mc", "post", "hd", "xyzlogin",
}

# 平台识别规则：URL 域名关键字 -> (平台键, 平台名, 登录方式说明)
# 顺序敏感，先匹配到的优先。
PLATFORM_RULES = [
    ("mokahr.com",     "moka",    "Moka 招聘云",
     "手机号 + 短信验证码，或微信扫码"),
    ("zhiye.com",      "beisen",  "北森 zhiye 招聘云",
     "手机号 + 验证码 / 微信扫码，部分企业支持统一身份认证"),
    ("beisen.com",     "beisen",  "北森招聘",
     "手机号 + 验证码"),
    ("hotjob.cn",      "51job",   "前程无忧 51job（hotjob 校招系统）",
     "每家企业一个独立 SU 站点，需分别注册；会话按 SU id 隔离"),
    ("51job.com",      "51job",   "前程无忧 51job",
     "手机号 + 验证码"),
    ("zhaopin.com",    "zhaopin", "智联招聘",
     "手机号 + 验证码"),
    ("chinahr.com",    "chinahr", "中华英才网",
     "手机号 + 验证码"),
    ("lagou.com",      "lagou",   "拉勾",
     "手机号 + 验证码"),
    ("liepin.com",     "liepin",  "猎聘",
     "手机号 + 验证码"),
    ("shixiseng.com",  "shixiseng", "实习僧",
     "手机号 + 验证码"),
    ("yingjiesheng.com", "yjs",   "应届生求职网",
     "手机号 + 验证码"),
]


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def load_json(path, label):
    if not os.path.exists(path):
        raise SystemExit(f"{label}不存在：{path}")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_accounts():
    if not os.path.exists(ACCOUNTS):
        return {"updatedAt": "", "sites": {}}
    with open(ACCOUNTS, encoding="utf-8") as fh:
        d = json.load(fh)
    d.setdefault("sites", {})
    return d


def save_accounts(d):
    """原子写入 + .bak 备份。账号库改坏了比丢数据更麻烦。"""
    d["updatedAt"] = now_str()
    os.makedirs(os.path.dirname(ACCOUNTS), exist_ok=True)
    if os.path.exists(ACCOUNTS):
        try:
            with open(ACCOUNTS, encoding="utf-8") as fh:
                old = fh.read()
            with open(ACCOUNTS + ".bak", "w", encoding="utf-8") as fh:
                fh.write(old)
        except OSError:
            pass
    tmp = ACCOUNTS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, ACCOUNTS)


def norm_url(u):
    """规范化 URL：去掉查询串里的埋点参数，保留能识别站点的部分。"""
    if not u:
        return ""
    u = u.strip()
    if not u.startswith(("http://", "https://")):
        return u
    p = urlparse(u)
    return f"{p.scheme}://{p.netloc}{p.path}".rstrip("/")


def root_domain(netloc):
    """取可注册域名（粗略，够用）：a.b.mokahr.com -> mokahr.com"""
    parts = (netloc or "").split(":")
    host = parts[0].lower()
    seg = host.split(".")
    if len(seg) <= 2:
        return host
    # 处理 .com.cn / .co.jp 这类二级后缀
    if len(seg) >= 3 and seg[-2] in ("com", "net", "org", "gov", "edu") and len(seg[-1]) == 2:
        return ".".join(seg[-3:])
    return ".".join(seg[-2:])


def is_apply_site(url):
    """是否「注册本站账号即可投递」的站点。公告页/问卷/聚合平台返回 False。"""
    if not url or not url.startswith("http"):
        return False
    net = urlparse(url).netloc.lower()
    for bad in NOT_APPLY_HOSTS:
        if net == bad or net.endswith("." + bad):
            return False
    return True


def detect_platform(url):
    """从 URL 判定 (平台键, 平台名, 登录方式)。识别不出则归为自建。"""
    if not url:
        return ("unknown", "未知（无网申链接）", "需先确认投递入口")
    net = urlparse(url).netloc.lower() if url.startswith("http") else ""
    for kw, key, name, login in PLATFORM_RULES:
        if kw in net or kw in url.lower():
            return (key, name, login)
    if net:
        return ("selfhosted", f"企业自建（{net}）", "手机号 + 验证码，或企业统一身份认证")
    return ("unknown", "未知（链接非标准 URL）", "需先确认投递入口")


def _su_segment(*candidates):
    """从若干字符串里找出 51job/hotjob 的 SU<hex> 企业 id。

    hotjob 系的企业标识藏在路径里而不是子域：
      wecruit.hotjob.cn/SU629649680dcad452299568a2/pb/index.html
    子域 wecruit 是平台自用（在 GENERIC_SUBS 里），所以子域取不到企业名，
    必须回头到路径/子域里捞 SU id。这个函数就是那个「回头捞」的动作。
    """
    for c in candidates:
        for seg in re.split(r"[/?#&=.]", c or ""):
            if SU_ID.match(seg):
                return seg
    return ""


def _sub_segment(netloc, kw):
    """从子域名里抽企业标识：orienspace.zhiye.com -> orienspace。

    kw 是平台关键字（zhiye.com），取它左边紧邻的那一段；
    全是通用前缀时返回空，交由调用方兜底。
    """
    host = (netloc or "").split(":")[0].lower()
    if not host.endswith(kw):
        return ""
    prefix = host[: -(len(kw) + 1)] if len(host) > len(kw) else ""
    segs = [s for s in prefix.split(".") if s]
    for s in reversed(segs):          # 从右往左，最靠近域名的段最具辨识度
        if s not in GENERIC_SUBS:
            return s
    return ""


def _ent_segment(path):
    """从路径里抽出可辨识企业的段。

    /campus_apply/vivo/6017  ->  vivo（跳过 campus_apply 这类通用段）
    /consumer/pc/home/index  ->  ""（全是通用段，返回空让调用方兜底）

    ⚠ 不要用「拼两段保底」的做法。早期版本在全是通用段时返回
    `"/".join(segs[:2])`，于是 /wechat/vuectmjobs 被拼成
    `51job:wechatvuectmjobs` —— 一个**不存在的企业名**。
    宁可返回空、让上层标成「多企业混合」，也不要造一个假的确定答案。
    """
    segs = [s for s in (path or "").split("/") if s]
    for s in segs:
        s_clean = s.split("?")[0].split("#")[0]
        if s_clean.lower() not in GENERIC_SEGMENTS and not s_clean.isdigit():
            return s_clean
    return ""


def site_key(url, company):
    """站点键 = 平台键:企业标识。

    企业标识的位置随 ATS 而变，取错会把不同企业混成一笔：
      Moka / 51job  -> 在**路径**第一段（app.mokahr.com/campus_apply/vivo）
      北森 / 部分自建 -> 在**子域名**第一段（orienspace.zhiye.com）
      纯自建站      -> 用域名主体（talent.baidu.com）
    """
    if not url or not url.startswith("http"):
        return f"unknown:{slug(company)}"
    p = urlparse(url)
    host = p.netloc.lower()
    for kw, key, _n, _l in PLATFORM_RULES:
        if kw not in host:
            continue
        mode = SHARED_ATS.get(kw)
        ent = ""
        if mode == "sub":
            ent = _sub_segment(host, kw)
        elif mode == "path":
            ent = _ent_segment(p.path)
        else:
            # 未登记结构的共享 ATS：先试子域，再试路径
            ent = _sub_segment(host, kw) or _ent_segment(p.path)
        # 子域/路径只取到通用段时，退一步捞 SU<hex> 企业 id。
        # hotjob 系的子域是平台自用的 wecruit，企业标识只在路径的 SU 段里，
        # 不捞的话会退化成 `_总站_` 兜底键 —— 那会把多家企业混成一笔。
        if not ent or ent.lower() in GENERIC_SUBS or ent.lower() in GENERIC_SEGMENTS:
            su = _su_segment(host, p.path)
            if su:
                ent = su
        if not ent:
            # 彻底拆不出企业：用「_总站_域名_路径摘要」作键。
            # 带上路径摘要是因为同一域名下往往有多个这种入口
            # （51job 的 /wechat/... 与 /consumer/... 是两回事），
            # 全压进一个键会把不相干的企业混成一笔、且丢失可打开的入口。
            tail = slug(re.sub(r"[/\\.\-_]", "", p.path)[:24]) if p.path.strip("/") else ""
            ent = f"_总站_{root_domain(host)}" + (f"_{tail}" if tail else "")
        return f"{key}:{slug(ent)}"
    return f"selfhosted:{root_domain(host)}"


def slug(s):
    """把中文企业名转成可读的站点标识（保留汉字，去掉干扰字符）。"""
    if not s:
        return "unknown"
    s = re.sub(r"[\s/\\|（）()\[\]【】,，.。:：;；'\"!！?？]", "", str(s))
    return s[:24] or "unknown"


def site_of_ledger_row(row):
    """从台账行推断站点信息。返回 (site_key, info) 或 None。

    只认「注册后可投递」的站点 —— 公告页/问卷/聚合平台不算，
    它们没有本站账号体系，放进账号库只会制造噪音。
    """
    url = (row.get("applicationMethod") or "").strip()
    if not url or not url.startswith("http"):
        url = (row.get("announcementUrl") or "").strip()
    if not url or not url.startswith("http"):
        return None
    if not is_apply_site(url):
        return None
    company = row.get("company") or ""
    key = site_key(url, company)
    plat_key, plat_name, login = detect_platform(url)
    return key, {
        "platform": plat_key,
        "platformName": plat_name,
        "loginMethod": login,
        "siteType": site_type(url, key),
        "url": norm_url(url),
        "companies": [company],
        "jobIds": [str(row.get("jobId") or row.get("id") or "")],
    }


def load_jobs():
    """汇总所有岗位来源：台账 + 画像命中清单（台账可能有行没有链接）。"""
    rows = []
    if os.path.exists(LEDGER_JSON):
        d = load_json(LEDGER_JSON, "台账")
        rows.extend(d.get("rows", []))
    if os.path.exists(HIT_JSON):
        for r in load_json(HIT_JSON, "画像命中清单"):
            rows.append({
                "jobId": r.get("id"),
                "company": r.get("companyName"),
                "position": r.get("positionName"),
                "applicationMethod": r.get("applicationMethod"),
                "announcementUrl": r.get("announcementUrl"),
            })
    return rows


def _track_match(pos, tracks):
    """方向关键词匹配，避免「安全策略类」被当成安全岗这类误命中。

    这是纯子串匹配的经典坑：
      "安全" 会命中 "安全策略类 / 安全生产 / 消防安全" —— 这些是法务/工程岗
      "测试" 会命中 "测试设备维护" —— 这是硬件岗
    所以命中后要排除明显无关的后缀词，而不是见到子串就收。
    """
    for t in tracks:
        idx = pos.find(t)
        while idx >= 0:
            after = pos[idx + len(t): idx + len(t) + 6]
            # 排除非技术语境的搭配
            if not any(bad in after for bad in ("策略", "生产", "消防", "保卫", "保卫",
                                                "设备维护", "设备", "管理", "监察",
                                                "合规", "标准", "培训", "教育")):
                return True
            idx = pos.find(t, idx + 1)
    return False


# 站点分层：用数据源自带的 companyNature / industry 做客观分层，
# 而不是靠「知名度」主观排序 —— 后者无法复核、且会随记忆过时。
#
#   性质权重：央企 > 国企 > 外企/合资 > 民企
#   行业权重：金融 / IT互联网 / 通信电子半导体 / 智能硬件 优先
#             （对应求职的测试 / 安全 / 开发三线主要落点）
NATURE_RANK = {"央企": 0, "国企": 1, "事业单位": 1, "外企": 2, "合资": 2, "民企": 3}
INDUSTRY_RANK = {
    "金融业": 0, "IT互联网游戏": 0, "通信电子半导体": 1, "智能硬件": 1,
    "能源矿产电力化工": 2, "汽车制造维修零配件": 2, "机械制造业": 2,
    "医疗医药生物": 3, "交运物流仓储": 3,
}


def _tier(nature, industry, job_count):
    """企业站点分层 T1~T4。返回 (层号, 层名)。"""
    n = NATURE_RANK.get(nature or "", 3)
    i = INDUSTRY_RANK.get(industry or "", 4)
    if n == 0 or (n == 1 and i <= 1):
        return (1, "T1 央企/重点国企")
    if n == 1 or (n == 2 and i <= 1) or (n == 3 and i == 0):
        return (2, "T2 国企/知名外企/头部互联网")
    if n == 2 or i <= 2:
        return (3, "T3 大中型企业")
    return (4, "T4 其他")


def _site_tier(st):
    """从站点的关联岗位反推该站属于哪一层。

    一个站点可能关联多家企业（如聚合入口），取其中**最好**的那一层 ——
    站点只要覆盖了一家 T1 企业就值得优先注册。
    """
    if not st.get("jobIds"):
        return (4, "T4 其他")
    best = (4, "T4 其他")
    for j in st.get("_jobMeta", []):
        t = _tier(j.get("nature"), j.get("industry"), 1)
        if t[0] < best[0]:
            best = t
    return best


def build_tiers():
    """给每个站点打上分层标签。返回 {siteKey: (tier, tierName)}。"""
    jobs = load_jobs()
    hits = load_json(HIT_JSON, "画像命中清单") if os.path.exists(HIT_JSON) else []
    meta = {}
    for r in hits:
        meta[str(r.get("id"))] = {
            "nature": r.get("companyNature"),
            "industry": r.get("industry"),
        }
    acc = load_accounts()
    out = {}
    for k, st in acc.get("sites", {}).items():
        entries = [meta.get(str(j), {}) for j in st.get("jobIds", [])]
        st["_jobMeta"] = entries
        out[k] = _site_tier(st)
        st.pop("_jobMeta", None)
    return out


def cmd_tiers(acc, limit_per_tier=25, tracks=None):
    """按分层列出站点，每层限量 —— 这才是可直接执行的注册清单。"""
    tiers = build_tiers()
    sites = acc.get("sites", {})
    from collections import defaultdict
    buckets = defaultdict(list)
    for k, (t, name) in tiers.items():
        buckets[(t, name)].append(k)

    print("站点分层（依据数据源自带的 企业性质 × 行业，可复核、非主观排序）")
    print("=" * 92)
    grand = 0
    for (t, name) in sorted(buckets):
        keys = sorted(buckets[(t, name)], key=lambda k: -len(sites[k].get("jobIds", [])))
        grand += len(keys)
        print(f"\n【{name}】共 {len(keys)} 个站点")
        for k in keys[:limit_per_tier]:
            st = sites[k]
            cos = "、".join(st.get("companies", [])[:2])
            if len(cos) > 34:
                cos = cos[:34] + "…"
            stt = st.get("status", "未注册")
            print(f"  {len(st.get('jobIds', [])):3d}岗 {stt:4s} {k:34s} {cos}")
        if len(keys) > limit_per_tier:
            print(f"  … 本层还有 {len(keys) - limit_per_tier} 个")
    print(f"\n合计 {grand} 个站点。建议按 T1 → T2 → T3 顺序注册，T4 视精力决定。")
    print("打开某站点登录页：node job/login.mjs --site <站点键>")


def cmd_plan(acc, tracks=None, city_filter=True, limit=60):
    """产出「注册-投递」执行计划：按求职方向+城市收敛，再映射到站点。

    为什么需要它：直接从链接反推会得到上千个站点，物理上不可能逐个注册。
    真正的可执行单元是「我要投的岗位」→「这些岗位落在哪几个站点」。
    所以这里从**岗位**出发做过滤，再聚合到站点，得到一份有限、可完成的清单。

    tracks: 求职方向关键字（测试/安全/开发），None 表示不过滤。
    """
    import collections
    jobs = load_jobs()
    # 归档画像命中里的完整字段（台账行缺 workLocation/deadline 等）
    hits = []
    if os.path.exists(HIT_JSON):
        hits = load_json(HIT_JSON, "画像命中清单")
    by_id = {str(h.get("id")): h for h in hits}

    want = tracks or []
    picked = []
    for row in jobs:
        jid = str(row.get("jobId") or row.get("id") or "")
        rich = by_id.get(jid, row)
        pos = (rich.get("positionName") or "") + " " + (rich.get("companyName") or "")
        if want and not _track_match(pos, want):
            continue
        got = site_of_ledger_row(rich)
        if not got:
            continue
        key, info = got
        picked.append((key, info, rich))

    if not picked:
        print("没有符合条件的岗位（试着放宽方向或城市）。")
        return

    # 聚合到站点
    agg = collections.defaultdict(lambda: {"jobs": [], "info": None})
    for key, info, rich in picked:
        agg[key]["info"] = info
        agg[key]["jobs"].append(rich)

    rows = sorted(agg.items(), key=lambda kv: -len(kv[1]["jobs"]))
    total_jobs = len(picked)
    print(f"筛选条件：方向={'/'.join(want) if want else '不限'}　"
          f"命中岗位 {total_jobs} 个，落在 {len(rows)} 个站点。")
    print(f"（这些岗位已包含地域筛选 —— 来源是「27届本科计算机·江浙沪皖」画像命中清单）")
    print()
    print(f"{'#':>3} {'岗位':>4} {'类型':10s} {'状态':5s} 站点")
    print("-" * 92)
    shown = 0
    for i, (key, v) in enumerate(rows, 1):
        if i > limit:
            break
        shown += 1
        st = acc["sites"].get(key, {}).get("status", "未注册")
        print(f"{i:3d} {len(v['jobs']):4d} {v['info']['siteType']:10s} {st:5s} {key}")
        for j in v["jobs"][:3]:
            nm = (j.get("positionName") or "")[:48]
            city = (j.get("workLocation") or "")[:16]
            print(f"    {'':4s} · {nm}　[{city}]")
        if len(v["jobs"]) > 3:
            print(f"    {'':4s} … 另有 {len(v['jobs']) - 3} 个岗位")
    if len(rows) > shown:
        print(f"\n还有 {len(rows) - shown} 个站点未列出（调整 --limit）")

    ready = sum(1 for k, _ in rows if acc["sites"].get(k, {}).get("status") in READY)
    print(f"\n其中已可投递（已注册/已登录）：{ready}/{len(rows)}")
    print("下一步：")
    print(f"  node job/login.mjs --site {rows[0][0]}       # 从覆盖岗位最多的站点开始注册")
    print(f"  python job/accounts.py --set {rows[0][0]} --status 已注册")


def cmd_sync(args):
    """扫描所有岗位链接，把没见过的站点加进账号库。绝不覆盖已有进度。"""
    acc = load_accounts()
    sites = acc["sites"]
    jobs = load_jobs()
    added, seen, skipped = [], 0, 0
    for row in jobs:
        raw = (row.get("applicationMethod") or row.get("announcementUrl") or "").strip()
        got = site_of_ledger_row(row)
        if not got:
            if raw.startswith("http"):
                skipped += 1
            continue
        key, info = got
        seen += 1
        if key in sites:
            s = sites[key]
            # 补充关联企业/岗位，不动进度字段
            co = info["companies"][0]
            if co and co not in s.get("companies", []):
                s.setdefault("companies", []).append(co)
            for jid in info["jobIds"]:
                if jid and jid not in s.get("jobIds", []):
                    s.setdefault("jobIds", []).append(jid)
            # 类型/登录方式由规则推导，规则迭代后旧条目要跟着刷新，
            # 否则修正了判定逻辑、库里还是旧的错分类。
            if s.get("siteType") != info["siteType"]:
                s["siteType"] = info["siteType"]
                s["updated"] = now_str()
            continue
        sites[key] = {
            "platform": info["platform"],
            "platformName": info["platformName"],
            "loginMethod": info["loginMethod"],
            "siteType": info["siteType"],
            "url": info["url"],
            "companies": info["companies"],
            "jobIds": info["jobIds"],
            "status": "未注册",
            "account": "",       # 账号标识（手机号/邮箱），不是密码
            "registeredAt": "",
            "lastLoginAt": "",
            "note": "",
            "updated": now_str(),
        }
        added.append(key)

    save_accounts(acc)
    print(f"扫描到 {seen} 条「可注册投递」链接，涉及 {len(sites)} 个独立站点。")
    if skipped:
        print(f"排除 {skipped} 条非投递链接（公告页 / 问卷 / 聚合平台，无本站账号体系）。")
    if added:
        print(f"新增站点 {len(added)} 个：")
        for k in added[:20]:
            print(f"  + {k}  ({sites[k]['platformName']})")
        if len(added) > 20:
            print(f"  … 其余 {len(added) - 20} 个")
    else:
        print("没有新站点。")
    print("\n注意：站点粒度 = 企业，不是平台。同一 ATS 下每家企业都要单独注册。")
    _summary(acc)


def _summary(acc):
    sites = acc.get("sites", {})
    if not sites:
        print("账号库为空，先跑 --sync。")
        return
    from collections import Counter
    c = Counter(s.get("status", "未注册") for s in sites.values())
    print(f"\n账号库共 {len(sites)} 个站点：")
    for st in STATUS_FLOW:
        if c.get(st):
            print(f"  {st:6s} {c[st]:3d}")
    other = sum(v for k, v in c.items() if k not in STATUS_FLOW)
    if other:
        print(f"  其他状态 {other}")
    ready = sum(1 for s in sites.values() if s.get("status") in READY)
    print(f"  可投递（已注册/已登录）：{ready}/{len(sites)}")

    # 按类型拆分：这直接决定注册工作量
    agg = {k: v for k, v in sites.items() if v.get("siteType") == TYPE_AGGREGATOR}
    comp = {k: v for k, v in sites.items() if v.get("siteType") == TYPE_COMPANY}
    mixed = {k: v for k, v in sites.items() if v.get("siteType") == TYPE_MIXED}
    print(f"\n  聚合平台 {len(agg):3d} 个 —— 注册 1 个账号可投多家，优先做")
    print(f"  企业自有站 {len(comp)} 个 —— 每家单独注册，按岗位数挑高价值的做")
    if mixed:
        n_jobs = sum(len(v.get("jobIds", [])) for v in mixed.values())
        print(f"  多企业混合 {len(mixed)} 个 —— 一个入口挂多家但拆不出各自站点，"
              f"覆盖 {n_jobs} 个岗位，需逐条打开岗位链接")
    if agg:
        print("\n  聚合平台覆盖岗位数（注册一次就能投的量）：")
        for k, v in sorted(agg.items(), key=lambda kv: -len(kv[1].get("jobIds", [])))[:8]:
            print(f"    {len(v.get('jobIds',[])):4d}  {k}")
    if mixed:
        print("\n  多企业混合入口（覆盖岗位最多的前 5，逐条看岗位再决定）：")
        for k, v in sorted(mixed.items(), key=lambda kv: -len(kv[1].get("jobIds", [])))[:5]:
            print(f"    {len(v.get('jobIds',[])):4d}  {k}  {v.get('url','')[:70]}")


def cmd_priority(acc, limit=40, only_agg=False, require_min=2):
    """按「性价比」排出注册优先级。

    性价比 = 该站点覆盖的岗位数。聚合平台天然覆盖多，
    企业站里覆盖多的（华为 36、腾讯 48）也值得优先；
    只挂 1 个岗位的企业站排最后 —— 可能不值得为它单独注册。

    require_min: 企业站至少要覆盖这么多岗位才纳入推荐（默认 2），
                 否则 658 个企业站里绝大多数是「只挂 1 条」的长尾。
    """
    sites = acc.get("sites", {})
    if not sites:
        print("账号库为空，先跑 --sync。")
        return
    rows = []
    skipped = 0
    for k, v in sites.items():
        n = len(v.get("jobIds", []))
        agg = v.get("siteType") == TYPE_AGGREGATOR
        mixed = v.get("siteType") == TYPE_MIXED
        if only_agg and not (agg or mixed):
            continue
        if not agg and n < require_min:
            skipped += 1
            continue
        rows.append((0 if agg else 1, -n, k, v, n))
    rows.sort()

    print(f"{'#':>3} {'类型':10s} {'岗位':>4} {'状态':5s} 站点")
    print("-" * 96)
    for i, (_t, _neg, k, v, n) in enumerate(rows[:limit], 1):
        print(f"{i:3d} {v.get('siteType','?'):10s} {n:4d} {v.get('status','未注册'):5s} {k}")
        cos = "、".join(v.get("companies", [])[:3])
        if len(cos) > 60:
            cos = cos[:60] + "…"
        if cos:
            print(f"    {'':10s} {'':4s} {'':5s} └ {cos}")
    mixed_n = sum(1 for r in rows[:limit] if r[3].get("siteType") == TYPE_MIXED)
    if mixed_n:
        print(f"\n其中 {mixed_n} 个是「多企业混合」入口：一个链接挂着多家企业，")
        print("  但拆不出各自的站点，**不存在注册一次投多家**。")
        print("  做法：点进岗位详情看它落在哪家企业，再按该企业站点注册。")
    rest = len(rows) - limit
    if rest > 0:
        print(f"\n… 还有 {rest} 个同等优先级的站点未列出（用 --limit 调整）")
    if skipped:
        print(f"\n已隐藏 {skipped} 个「只挂 1 个岗位」的企业站 —— 为它们单独注册通常不划算，")
        print("  若要全部列出：--priority --min 1")
    print("\n注册一个就回填：python job/accounts.py --set <站点> --status 已注册")


def cmd_list(acc, only_todo=False, platform=None):
    sites = acc.get("sites", {})
    if not sites:
        print("账号库为空，先跑 --sync。")
        return
    items = sorted(sites.items(), key=lambda kv: (
        STATUS_FLOW.index(kv[1].get("status", "未注册"))
        if kv[1].get("status") in STATUS_FLOW else 99,
        kv[0]))
    if only_todo:
        items = [(k, v) for k, v in items if v.get("status") not in READY]
    if platform:
        items = [(k, v) for k, v in items if v.get("platform") == platform]

    if not items:
        print("没有符合条件（且未完成注册）的站点。")
        return

    print(f"{'站点键':26s} {'状态':6s} {'平台':22s} 关联企业")
    print("-" * 92)
    for k, v in items:
        cos = "、".join(v.get("companies", [])[:2]) or "-"
        if len(cos) > 26:
            cos = cos[:26] + "…"
        print(f"{k:26s} {v.get('status','未注册'):6s} {v.get('platformName','')[:22]:22s} {cos}")

    if only_todo:
        print(f"\n待注册 {len(items)} 个。注册要求：")
        by_plat = {}
        for k, v in items:
            by_plat.setdefault(v.get("platformName", "未知"), []).append(k)
        for name, ks in by_plat.items():
            one = sites[ks[0]]
            print(f"\n  ▸ {name}（{len(ks)} 个站点）")
            print(f"    登录方式：{one.get('loginMethod','')}")
            print(f"    示例入口：{one.get('url','')}")
            print(f"    涉及站点：{', '.join(ks[:6])}{' …' if len(ks) > 6 else ''}")
        print("\n  注册完一个就回填：python job/accounts.py --set <站点键> --status 已注册")
        print("  注册时请用档案里的手机号/邮箱，保持一致，方便后续核对。")


def cmd_show(acc, key):
    v = acc.get("sites", {}).get(key)
    if not v:
        cands = [k for k in acc.get("sites", {}) if key in k]
        if len(cands) == 1:
            key = cands[0]
            v = acc["sites"][key]
        elif cands:
            print(f"站点键不唯一，匹配到多个：{', '.join(cands)}")
            return
        else:
            print(f"账号库里没有站点：{key}")
            print("先跑 python job/accounts.py --sync")
            return
    print("=" * 74)
    print(f"站点：{key}")
    print("=" * 74)
    print(f"  类型      {v.get('siteType','待确认')}")
    print(f"  平台      {v.get('platformName','')}")
    print(f"  登录方式  {v.get('loginMethod','')}")
    print(f"  入口      {v.get('url','')}")
    print(f"  状态      {v.get('status','未注册')}")
    print(f"  账号标识  {v.get('account') or '（未记录）'}")
    print(f"  注册时间  {v.get('registeredAt') or '-'}")
    print(f"  最近登录  {v.get('lastLoginAt') or '-'}")
    print(f"  关联企业  {'、'.join(v.get('companies',[])) or '-'}")
    print(f"  涉及岗位  {len(v.get('jobIds',[]))} 个：{', '.join(v.get('jobIds',[])[:8])}")
    if v.get("note"):
        print(f"  备注      {v['note']}")
    if v.get("siteType") == TYPE_AGGREGATOR:
        print("\n  这是聚合平台：注册一个账号即可投该平台下的多家企业。")
    elif v.get("siteType") == TYPE_MIXED:
        print("\n  这是「多企业混合」入口：一个链接挂着多家企业，但拆不出各自的站点。")
        print(f"  已知关联企业 {len(v.get('companies',[]))} 家 —— 它们各有独立站点、账号不通用。")
        print("  做法：点进岗位详情确认归属企业，再按那家企业的站点注册。")
    print("\n提醒：本库不存密码与验证码。密码请交给浏览器保存，验证码只能本人实收。")


def cmd_set(acc, key, **kw):
    sites = acc.setdefault("sites", {})
    if key not in sites:
        cands = [k for k in sites if key in k]
        if len(cands) == 1:
            key = cands[0]
        else:
            print(f"找不到站点：{key}")
            if cands:
                print(f"你是不是想找：{', '.join(cands)}")
            else:
                print("先跑 python job/accounts.py --sync")
            return False
    v = sites[key]
    changed = []
    if kw.get("status"):
        st = kw["status"]
        if st not in STATUS_FLOW:
            print(f"状态只能是：{' / '.join(STATUS_FLOW)}")
            return False
        v["status"] = st
        if st in READY and not v.get("registeredAt"):
            v["registeredAt"] = now_str()
        if st == "已登录":
            v["lastLoginAt"] = now_str()
        changed.append(f"状态={st}")
    if kw.get("account"):
        v["account"] = kw["account"]
        changed.append("账号标识已记录")
    if kw.get("note") is not None and kw["note"] != "":
        v["note"] = kw["note"]
        changed.append("备注已更新")
    v["updated"] = now_str()
    save_accounts(acc)
    print(f"{key}：{'，'.join(changed) if changed else '无变化'}")
    return True


def cmd_export():
    acc = load_accounts()
    sites = acc.get("sites", {})
    plat = {}
    types = {}
    for k, v in sites.items():
        plat.setdefault(v.get("platformName", "未知"), 0)
        plat[v["platformName"]] += 1
        t = v.get("siteType", TYPE_UNKNOWN)
        types[t] = types.get(t, 0) + 1
    out = {
        "updatedAt": now_str(),
        "total": len(sites),
        "ready": sum(1 for s in sites.values() if s.get("status") in READY),
        "statusFlow": STATUS_FLOW,
        "platformSummary": plat,
        "typeSummary": types,
        "sites": sites,
    }
    with open(os.path.join(JOB, "accounts_export.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    print(f"已导出 accounts_export.json（{len(sites)} 个站点，可投递 {out['ready']} 个）")
    return out


def main():
    ap = argparse.ArgumentParser(description="网申账号库")
    ap.add_argument("--sync", action="store_true", help="扫描岗位链接，生成/补齐站点条目")
    ap.add_argument("--todo", action="store_true", help="只看还没注册的站点")
    ap.add_argument("--priority", action="store_true", help="按性价比排注册优先级")
    ap.add_argument("--limit", type=int, default=40, help="--priority 显示条数")
    ap.add_argument("--min", dest="min_jobs", type=int, default=2,
                    help="企业站至少覆盖几个岗位才推荐（默认 2）")
    ap.add_argument("--agg", action="store_true", help="只看多企业入口（聚合平台/多企业混合）")
    ap.add_argument("--plan", action="store_true",
                    help="按求职方向+城市收敛，产出「岗位→站点」可执行清单")
    ap.add_argument("--track", help="方向关键字，逗号分隔，如 测试,安全,开发")
    ap.add_argument("--tiers", action="store_true",
                    help="按企业性质×行业分层列出站点（可执行的注册清单）")
    ap.add_argument("--per-tier", type=int, default=25, help="--tiers 每层显示条数")
    ap.add_argument("--site", help="查看某站点详情")
    ap.add_argument("--platform", help="只列某平台")
    ap.add_argument("--set", dest="key", help="更新站点（配合 --status/--account/--note）")
    ap.add_argument("--status", help=f"状态：{' / '.join(STATUS_FLOW)}")
    ap.add_argument("--account", help="账号标识（手机号/邮箱，不要填密码）")
    ap.add_argument("--note", help="备注")
    ap.add_argument("--export", action="store_true", help="导出 JSON 供看板消费")
    args = ap.parse_args()

    if args.sync:
        cmd_sync(args)
        return
    acc = load_accounts()
    if args.key:
        cmd_set(acc, args.key, status=args.status, account=args.account, note=args.note)
        return
    if args.site:
        cmd_show(acc, args.site)
        return
    if args.priority:
        cmd_priority(acc, limit=args.limit, only_agg=args.agg, require_min=args.min_jobs)
        return
    if args.plan:
        tracks = [t.strip() for t in args.track.split(",") if t.strip()] if args.track else None
        cmd_plan(acc, tracks=tracks, limit=args.limit)
        return
    if args.tiers:
        cmd_tiers(acc, limit_per_tier=args.per_tier)
        return
    if args.export:
        cmd_export()
        return
    cmd_list(acc, only_todo=args.todo, platform=args.platform)
    if not args.todo:
        _summary(acc)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
