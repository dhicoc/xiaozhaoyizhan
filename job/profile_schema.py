# -*- coding: utf-8 -*-
"""
个人档案的字段定义。

设计原则：
1. 档案是投递流程里**唯一的事实来源**——简历、网申预填、台账统统从这里取数，
   不允许任何环节自己硬编码一个人的信息。
2. 每个字段都标明 source（来源），区分三类：
   - resume  ：从母版简历自动抽取，事实确定
   - user    ：用户手工补录，事实确定
   - unknown ：尚未填写，网申时若命中会提示需要补
3. 网申表单字段清单（FORM_FIELDS）参考主流 ATS（北森 / Moka / 智联 / 中华英才 /
   企业自建 eHR）的常见字段归纳，用于提前发现档案缺口。
"""
import re

# ---- 来源标记 --------------------------------------------------------------
SRC_RESUME = "resume"      # 从母版简历抽取
SRC_USER = "user"          # 用户补录
SRC_UNKNOWN = "unknown"    # 待补录


def field(value="", source=SRC_UNKNOWN, note=""):
    """构造一个档案字段。空值一律降级为 unknown，避免把空串当成已填。"""
    v = (value or "").strip()
    if not v:
        return {"value": "", "source": SRC_UNKNOWN, "note": note}
    return {"value": v, "source": source, "note": note}


# ---- 从母版简历抽取 --------------------------------------------------------
def seed_from_resume() -> dict:
    """基于 resume_optimized.html 实际内容建立档案初值。

    这里刻意写成显式常量而非运行时解析 HTML：事实一旦确定就该被固化下来，
    运行时解析反而会在母版改版后静默改变档案内容。
    """
    P = field
    return {
        "identity": {
            "name": P("示例用户", SRC_RESUME),
            "gender": P("男", SRC_RESUME),
            "birth": P("2004-07", SRC_RESUME),
            "politicalStatus": P("", SRC_UNKNOWN, "网申常见必填，待补录"),
            "hometown": P("浙江宁波", SRC_RESUME, "籍贯，网申常与现居地分列，待确认"),
            "currentCity": P("浙江宁波", SRC_RESUME),
            "household": P("", SRC_UNKNOWN, "户籍所在地，网申常要求精确到区县"),
            "archiveLocation": P("", SRC_UNKNOWN, "档案所在地，国企/事业单位网申常要求"),
            "idCard": P("", SRC_UNKNOWN, "身份证号，部分国企网申必填"),
            "maritalStatus": P("未婚", SRC_UNKNOWN, "网申常见，请确认"),
            "height": P("", SRC_UNKNOWN),
            "healthStatus": P("健康", SRC_UNKNOWN),
        },
        "contact": {
            "phone": P("13800000000", SRC_RESUME),
            "email": P("user@example.com", SRC_RESUME),
            "wechat": P("", SRC_UNKNOWN, "部分网申要求填写微信号"),
            "emergencyContact": P("", SRC_UNKNOWN, "姓名/关系/电话，国企网申常见"),
            "address": P("", SRC_UNKNOWN, "通讯地址，部分网申要求精确到门牌"),
            "postcode": P("", SRC_UNKNOWN),
        },
        "education": [
            {
                "school": P("湖北师范大学", SRC_RESUME),
                "college": P("", SRC_UNKNOWN, "学院名称，网申常要求"),
                "major": P("计算机科学与技术", SRC_RESUME),
                "majorCode": P("", SRC_UNKNOWN, "专业代码，公考/事业单位报名必填"),
                "degree": P("本科", SRC_RESUME),
                "degreeType": P("专升本", SRC_RESUME, "培养方式，网申常见下拉项"),
                "start": P("2025-09", SRC_RESUME),
                "end": P("2027-06", SRC_RESUME),
                "gpa": P("3.6", SRC_RESUME),
                "gpaRank": P("专业前 10%", SRC_RESUME),
                "studyMode": P("全日制", SRC_UNKNOWN, "网申常见：全日制/非全日制，请确认"),
                "courses": P("计算机网络、操作系统、网络与信息安全", SRC_RESUME),
                "city": P("湖北黄石", SRC_UNKNOWN, "学校所在城市，请确认"),
            },
            {
                "school": P("武汉职业技术学院", SRC_RESUME),
                "college": P("", SRC_UNKNOWN),
                "major": P("物联网工程", SRC_RESUME),
                "majorCode": P("", SRC_UNKNOWN),
                "degree": P("大专", SRC_RESUME),
                "degreeType": P("", SRC_UNKNOWN),
                "start": P("2022-09", SRC_RESUME),
                "end": P("2025-06", SRC_RESUME),
                "gpa": P("", SRC_UNKNOWN),
                "gpaRank": P("", SRC_UNKNOWN),
                "studyMode": P("全日制", SRC_UNKNOWN),
                "courses": P("工业网络、工业数据采集、边缘计算、工业互联网平台、数据库、网络安全",
                             SRC_RESUME),
                "city": P("湖北武汉", SRC_UNKNOWN),
            },
        ],
        "internships": [
            {
                "company": P("鸿蒙生态（武汉）创新中心", SRC_RESUME),
                "title": P("软件测试实习生", SRC_RESUME),
                "start": P("2025-04", SRC_RESUME),
                "end": P("2025-06", SRC_RESUME),
                "city": P("湖北武汉", SRC_UNKNOWN, "实习城市，请确认"),
                "salary": P("", SRC_UNKNOWN),
                "mentor": P("", SRC_UNKNOWN, "证明人姓名与联系方式，部分国企网申要求"),
                "highlights": [
                    P("参与鸿蒙应用适配与兼容性测试项目，负责应用核心模块的功能测试与回归测试，"
                      "覆盖安装启动、权限调用、UI 交互、消息推送等场景", SRC_RESUME),
                    P("根据需求文档与测试规范独立编写测试用例约 3000 条，参与用例评审，"
                      "保障核心业务流程用例覆盖完整", SRC_RESUME),
                    P("使用 DevEco Studio 与 HDC 工具完成真机部署与调试，通过 hilog 抓取日志"
                      "定位并复现缺陷，在缺陷管理平台提交并跟踪缺陷，推动开发修复直至闭环", SRC_RESUME),
                    P("协助开展稳定性测试与多机型兼容性测试，整理测试数据并输出测试报告，"
                      "支撑项目按期达到交付节点", SRC_RESUME),
                ],
            },
        ],
        "projects": [
            {
                "name": P("reverse-skill", SRC_RESUME),
                "subtitle": P("AI Agent Skill 工具链（开源）", SRC_RESUME),
                "role": P("核心开发者 / 维护者", SRC_RESUME),
                "start": P("2026-06", SRC_RESUME),
                "end": P("至今", SRC_RESUME),
                "repo": P("", SRC_UNKNOWN, "GitHub 仓库地址，网申作品链接栏可填"),
                "tech": P("Python", SRC_RESUME),
                "highlights": [
                    P("独立负责项目整体架构设计，基于 Agent 工作流拆解 5 个核心模块并完成"
                      "基础框架搭建，后续功能开发效率提升 40%", SRC_RESUME),
                    P("基于 Python 实现 Skill 动态加载与配置管理，累计处理用户反馈 Bug 30+ 个，"
                      "迭代优化后系统稳定性提升至 99.2%", SRC_RESUME),
                    P("研究 Claude Code、Gemini CLI 等 3 款 AI Coding 工具的工作机制并整合其"
                      "技能复用逻辑，Skill 开发效率提升 50%", SRC_RESUME),
                    P("编写项目文档与 10+ 个示例场景，维护 GitHub Issues / PR 共 80+ 条，"
                      "项目可用性评分从 60% 提升至 90%；引入 5 种错误恢复机制，"
                      "复杂场景运行成功率提升至 95%", SRC_RESUME),
                ],
            },
        ],
        "awards": [
            P("第十一届“大唐杯”全国大学生新一代信息通信技术大赛“产教融合 5G+ 创新应用设计”"
              "赛道 · 省赛二等奖", SRC_RESUME),
        ],
        "certificates": [
            P("红帽 RHCE", SRC_RESUME),
            P("红帽 RHCSA", SRC_RESUME),
            P("华为 HCIA-AI", SRC_RESUME),
            P("CET-4 / CET-6", SRC_RESUME),
            P("C1 驾驶证", SRC_RESUME),
            P("普通话二级乙等", SRC_RESUME),
        ],
        "intent": {
            "targetPositions": P("软件测试工程师 / 安全运维工程师 / 软件开发工程师", SRC_RESUME),
            "targetCities": P("上海、杭州、宁波、苏州、南京", SRC_UNKNOWN,
                              "目标城市，网申常问「期望工作地」，请确认优先级"),
            "expectedSalary": P("", SRC_UNKNOWN, "期望薪资，网申常见必填"),
            "availableDate": P("", SRC_UNKNOWN, "可入职时间，网申常见必填"),
            "acceptRelocation": P("", SRC_UNKNOWN, "是否服从调剂/外派，国企网申常见"),
            "acceptShift": P("", SRC_UNKNOWN, "是否接受倒班/加班"),
            "jobSearchType": P("校园招聘", SRC_RESUME),
            "graduateYear": P("2027届", SRC_RESUME),
        },
    }


# ---- 网申表单常见字段清单 --------------------------------------------------
# 结构：(档案取值路径, 网申常见字段名列表, 是否高频必填, 备注)
# 取值路径用点号表示，列表用 [0] / [*] 表示。
FORM_FIELDS = [
    ("identity.name",           ["姓名", "Name", "考生姓名"], True, ""),
    ("identity.gender",         ["性别", "Gender"], True, ""),
    ("identity.birth",          ["出生日期", "出生年月", "Birth Date"], True, "注意格式：部分系统要 YYYY-MM-DD"),
    ("identity.politicalStatus", ["政治面貌", "政治身份"], True, "党员/团员/群众；国企与事业单位高频"),
    ("identity.household",      ["户籍所在地", "户口所在地", "户籍地址"], True, "多数要求精确到区县"),
    ("identity.idCard",         ["身份证号", "证件号码", "身份证号码"], True, "部分系统仅采集不回显"),
    ("identity.maritalStatus",  ["婚姻状况"], False, ""),
    ("identity.healthStatus",   ["健康状况"], False, ""),
    ("identity.height",         ["身高"], False, "少数国企表单采集"),
    ("identity.archiveLocation", ["档案所在地", "档案存放地"], False, "事业单位/国企高频"),
    ("contact.phone",           ["手机号码", "联系电话", "Mobile"], True, ""),
    ("contact.email",           ["电子邮箱", "邮箱", "Email"], True, ""),
    ("contact.wechat",          ["微信号"], False, ""),
    ("contact.address",         ["通讯地址", "联系地址", "现居住地"], False, ""),
    ("contact.postcode",        ["邮政编码"], False, ""),
    ("contact.emergencyContact", ["紧急联系人", "家庭成员"], False, "需拆成姓名/关系/电话三格"),
    ("education[0].school",     ["毕业院校", "学校名称", "本科院校"], True, "专升本需注意填本科还是专科"),
    ("education[0].major",      ["专业名称", "所学专业"], True, ""),
    ("education[0].majorCode",  ["专业代码"], False, "公考/事业单位报名必填"),
    ("education[0].degree",     ["学历", "最高学历"], True, "下拉项：本科/硕士…"),
    ("education[0].degreeType", ["培养方式", "学习形式"], False, "全日制/非全日制/专升本"),
    ("education[0].start",      ["入学时间"], True, ""),
    ("education[0].end",        ["毕业时间", "预计毕业时间"], True, ""),
    ("education[0].gpa",        ["GPA", "平均绩点", "学分绩点"], False, ""),
    ("education[0].gpaRank",    ["成绩排名", "专业排名"], False, "常要求填排名百分比或名次"),
    ("internships[0].company",  ["实习单位", "实习公司"], False, ""),
    ("internships[0].title",    ["实习岗位", "实习职位"], False, ""),
    ("intent.expectedSalary",   ["期望薪资", "期望月薪", "薪资要求"], True, "高频必填，档案中缺失"),
    ("intent.availableDate",    ["可入职时间", "最快到岗时间"], True, "高频必填，档案中缺失"),
    ("intent.targetCities",     ["期望工作地", "意向工作城市"], True, "部分系统为多选"),
    ("intent.acceptRelocation", ["是否服从调剂", "是否接受外派"], False, "国企高频"),
    ("intent.targetPositions",  ["应聘岗位", "意向岗位", "求职意向"], True, ""),
]


def get(profile, path):
    """按点号路径取值，支持 [i] 索引。取不到返回 None。"""
    cur = profile
    for part in re.split(r"\.", path):
        if cur is None:
            return None
        m = re.match(r"^(\w+)\[(\d+|\*)\]$", part)
        if m:
            key, idx = m.group(1), m.group(2)
            cur = cur.get(key) if isinstance(cur, dict) else None
            if not isinstance(cur, list) or not cur:
                return None
            cur = cur[0] if idx == "*" else (cur[int(idx)] if int(idx) < len(cur) else None)
        else:
            cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


def flat_fields(profile, prefix=""):
    """把档案展平成 {路径: 字段对象} 便于统一处理。"""
    out = {}
    if isinstance(profile, dict):
        # 字段对象：含 value/source 两个 key
        if "value" in profile and "source" in profile:
            out[prefix] = profile
            return out
        for k, v in profile.items():
            out.update(flat_fields(v, f"{prefix}.{k}" if prefix else k))
    elif isinstance(profile, list):
        for i, v in enumerate(profile):
            out.update(flat_fields(v, f"{prefix}[{i}]"))
    return out


def coverage(profile):
    """统计档案完整度。"""
    flat = flat_fields(profile)
    known = [p for p, f in flat.items() if f.get("source") != SRC_UNKNOWN]
    return len(known), len(flat), flat
