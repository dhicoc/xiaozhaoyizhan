#!/usr/bin/env node
/**
 * 网申自动填表 —— 在已登录的会话里把表单填好，停在提交前。
 *
 *   node job/fill.mjs --site selfhosted:huawei.com            # 打开站点投递页并尝试填表
 *   node job/fill.mjs --site <站点> --dry                    # 只列出「打算填什么」，不碰页面
 *   node job/fill.mjs --site <站点> --url <投递页 URL>        # 指定具体投递页
 *
 * 硬边界（不可绕过）：
 *   1. **绝不点击提交/投递/确认按钮**。填完就停，最后一下由本人按。
 *   2. 只填「档案里有事实值」的字段。档案没有的，跳过并记入待补录，不乱猜。
 *   3. 不覆盖你已经在页面上手动填过的内容（非空即不覆盖）。
 *   4. 不处理验证码、滑块、人脸等任何验证动作。
 *
 * 为什么不做「一键全自动投递」：
 *   投递是不可逆的外部副作用。填错学校/届别/岗位这类字段，提交后无法修改，
 *   会直接影响资格审核。表单字段命名各站差异极大，靠启发式匹配必然有误判，
 *   把误判的后果交给自动化承担是不负责任的。
 *   所以这里的定位是「把 80% 的机械输入做掉」，剩下 20% 的判断和最后确认留给人。
 */
import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { launchBrowser } from "./login.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(__dirname, "..");
const JOB = join(ROOT, "job");
const ACCOUNTS = join(JOB, "accounts.json");
const PROFILE = join(JOB, "profile.json");
const PORT = Number(process.env.BROWSER_PORT || 9333);

function loadJson(p, label) {
  if (!existsSync(p)) { console.error(`${label}不存在：${p}`); process.exit(1); }
  return JSON.parse(readFileSync(p, "utf8"));
}

/** 从档案取点号路径的值，支持 [i] 数组下标。
 *  档案里教育经历是数组（education[0].school），不是嵌套对象。 */
function getPath(o, path) {
  const segs = path.replace(/\[(\d+)\]/g, ".$1").split(".").filter(Boolean);
  let cur = o;
  for (const s of segs) {
    if (cur == null) return null;
    cur = /^\d+$/.test(s) ? cur[Number(s)] : cur[s];
  }
  return cur;
}

function fieldValue(profile, rule) {
  const path = typeof rule === "string" ? rule : rule.path;
  const f = getPath(profile, path);
  let value = "";
  let source = "unknown";
  if (f && typeof f === "object" && "value" in f) {
    value = f.value;
    source = f.source;
  } else if (typeof f === "string") {
    value = f;
  }
  // 一个档案字段拆成多格（如紧急联系人 "张三 / 父亲 / 138…" → 姓名/关系/电话）
  if (rule && rule.split && typeof value === "string" && value) {
    value = (value.split(rule.split)[rule.part] || "").trim();
  }
  return { value, source };
}

/**
 * 字段匹配规则：把网申表单里的 label/name/placeholder 映射到档案路径。
 * 正则按「先具体后笼统」排列，顺序即优先级，改顺序前先想清楚谁抢谁：
 *
 *   - 「紧急联系人电话」必须排在「联系电话」前，否则 contact.phone 的
 *     /(手机|电话|...)/ 会命中它，把本人手机号填进紧急联系人那一格。
 *   - 「专业代码」必须排在「专业」前。
 *   - 「期望城市」必须排在「城市」前，否则被更宽的规则抢走。
 *
 * split/part 用于「一个档案字段拆成多格」的情况（如紧急联系人 = 姓名/关系/电话）。
 */
const RULES = [
  // ---- 紧急联系人（三格）—— 必须最前，避免被 contact.phone / identity.name 抢走 ----
  { path: "contact.emergencyContact", re: /(紧急联系人|家庭成员|家人).*(电话|手机|联系方式)/i, kind: "text", split: "/", part: 2 },
  { path: "contact.emergencyContact", re: /(与本人关系|本人关系|家庭成员关系|紧急联系人关系)/i, kind: "text", split: "/", part: 1 },
  { path: "contact.emergencyContact", re: /(紧急联系人|家庭成员).*(姓名|名字)|^紧急联系人$|^家庭成员$/i, kind: "text", split: "/", part: 0 },

  // ---- 身份 ----
  { path: "identity.name",            re: /^(姓名|名字|真实姓名|姓名\(中文\)|应聘者姓名)$/i, kind: "text" },
  { path: "identity.gender",          re: /^(性别)$/i, kind: "text" },
  { path: "identity.birth",           re: /(出生日期|出生年月|生日)/i, kind: "text" },
  { path: "identity.politicalStatus", re: /(政治面貌|政治身份)/i, kind: "text" },
  { path: "identity.hometown",        re: /(籍贯|生源地)/i, kind: "text" },
  { path: "identity.household",       re: /(户籍|户口所在地|户口)/i, kind: "text" },
  { path: "identity.maritalStatus",   re: /(婚姻状况|婚姻情况|婚否)/i, kind: "text" },
  { path: "identity.healthStatus",    re: /(健康状况|身体状况|健康情况)/i, kind: "text" },
  { path: "identity.height",          re: /(身高)/i, kind: "text" },
  { path: "identity.archiveLocation", re: /(档案所在地|档案存放|档案所在)/i, kind: "text" },
  { path: "identity.idCard",          re: /(身份证号|身份证号码|证件号码)/i, kind: "text" },

  // ---- 联系方式 ----
  { path: "contact.phone",            re: /(手机|电话|联系电话|移动电话)/i, kind: "text" },
  { path: "contact.email",            re: /(邮箱|电子邮箱|email|邮件)/i, kind: "text" },
  { path: "contact.wechat",           re: /(微信号|微信)/i, kind: "text" },
  { path: "contact.address",          re: /(通讯地址|联系地址|现居住地|详细地址)/i, kind: "text" },
  { path: "contact.postcode",         re: /(邮政编码|邮编)/i, kind: "text" },

  // ---- 求职意向 ----
  { path: "intent.targetCities",      re: /(期望城市|期望工作地|意向城市|期望工作地点|期望工作城市)/i, kind: "text" },
  { path: "intent.expectedSalary",    re: /(期望薪资|期望月薪|薪资要求|期望年薪)/i, kind: "text" },
  { path: "intent.availableDate",     re: /(入职时间|可到岗|到岗时间|可实习时间)/i, kind: "text" },
  { path: "intent.acceptRelocation",  re: /(服从调剂|接受调剂|是否服从|接受外派)/i, kind: "text" },

  // ---- 教育经历：档案里是数组，取最近一段（[0]）----
  { path: "education[0].school",      re: /(学校|毕业院校|院校名称)/i, kind: "text" },
  { path: "education[0].majorCode",   re: /(专业代码)/i, kind: "text" },
  { path: "education[0].major",       re: /(专业名称|所学专业|专业)$/i, kind: "text" },
  { path: "education[0].degree",      re: /^(学历|最高学历)$/i, kind: "text" },
  { path: "education[0].college",     re: /(学院|院系)/i, kind: "text" },
  { path: "education[0].studyMode",   re: /(学习形式|就读形式)/i, kind: "text" },
  { path: "education[0].degreeType",  re: /(培养方式|学历类型|办学形式)/i, kind: "text" },
  { path: "education[0].gpa",         re: /(绩点|GPA)/i, kind: "text" },
  { path: "intent.graduateYear",      re: /(毕业年份|毕业时间|应届年份|届别)/i, kind: "text" },
];

/** 在页面里扫描候选表单控件，返回可操作列表与匹配结果。 */
const SCAN_JS = String.raw`(() => {
  function labelOf(el) {
    // 依次尝试：label[for] / 包裹 label / aria-label / placeholder / name / id
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l && l.innerText.trim()) return l.innerText.trim();
    }
    const wrap = el.closest("label");
    if (wrap && wrap.innerText.trim()) return wrap.innerText.trim();
    const aria = el.getAttribute("aria-label");
    if (aria) return aria.trim();
    if (el.placeholder) return el.placeholder.trim();
    return (el.name || el.id || "").trim();
  }
  const out = [];
  const els = document.querySelectorAll("input, textarea, select");
  let idx = 0;
  for (const el of els) {
    const type = (el.type || el.tagName).toLowerCase();
    // 只处理文本类输入；文件/验证码/密码/隐藏一律跳过
    if (["hidden", "password", "file", "submit", "button", "image", "reset"].includes(type)) continue;
    if (el.disabled || el.readOnly) continue;
    if (type === "checkbox" || type === "radio") continue;
    const st = getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden") continue;
    const r = el.getBoundingClientRect();
    if (r.width < 2 && r.height < 2) continue;
    const label = labelOf(el);
    if (!label) continue;
    out.push({
      i: idx++,
      tag: el.tagName.toLowerCase(),
      type,
      label,
      name: el.name || "",
      id: el.id || "",
      value: el.value || "",
      maxLength: el.maxLength > 0 ? el.maxLength : 0,
    });
  }
  return out;
})()`;

function matchRule(label) {
  const clean = label.replace(/[\s*＊·:：]/g, "");
  for (const r of RULES) if (r.re.test(clean)) return r;
  return null;
}

/** 生成填充计划：每条含 控件序号 / 页面标签 / 档案路径 / 值 / 是否可填。 */
function buildPlan(profile, controls) {
  const plan = [];
  const used = new Set();
  // 去重键要带上 part —— 紧急联系人的三格共用同一个档案路径，
  // 只按 path 去重会让第二、三格被误判成「已填过」而跳过。
  const keyOf = (r) => r.path + (r.part != null ? "#" + r.part : "");
  for (const c of controls) {
    const rule = matchRule(c.label) || (c.name ? matchRule(c.name) : null);
    if (!rule) { plan.push({ c, rule: null }); continue; }
    const k = keyOf(rule);
    if (used.has(k)) { plan.push({ c, rule: null, dup: rule.path }); continue; }
    used.add(k);
    const { value, source } = fieldValue(profile, rule);
    plan.push({ c, rule, value, source, empty: !String(value || "").trim() });
  }
  return plan;
}

function renderPlan(plan, dry) {
  const fill = plan.filter((p) => p.rule && !p.empty);
  const skipEmpty = plan.filter((p) => p.rule && p.empty);
  const unmatched = plan.filter((p) => !p.rule);

  console.log(`${dry ? "[试运行] 计划填充" : "将填充"} ${fill.length} 项：`);
  for (const p of fill) {
    const v = String(p.value).replace(/\n/g, " ");
    console.log(`  ${p.c.label.slice(0, 22).padEnd(24)} → ${v.slice(0, 46)}  (${p.rule.path})`);
  }
  if (skipEmpty.length) {
    console.log(`\n跳过 ${skipEmpty.length} 项（档案无值，需你手动填）：`);
    for (const p of skipEmpty) console.log(`  ${p.c.label.slice(0, 22).padEnd(24)} → 缺 ${p.rule.path}`);
  }
  if (unmatched.length) {
    console.log(`\n未识别 ${unmatched.length} 项（本次不处理）：`);
    for (const p of unmatched.slice(0, 12)) {
      console.log(`  ${p.c.label.slice(0, 40)}${p.dup ? `  [${p.dup} 已填过]` : ""}`);
    }
    if (unmatched.length > 12) console.log(`  … 另有 ${unmatched.length - 12} 项`);
  }
}

async function cdp(path) {
  const r = await fetch(`http://127.0.0.1:${PORT}${path}`);
  return r.json();
}

class Page {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
  static async connect(wsUrl) {
    const ws = new WebSocket(wsUrl);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error("WS 连接失败")); });
    const p = new Page(ws);
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && p.pending.has(m.id)) {
        const { resolve, reject } = p.pending.get(m.id);
        p.pending.delete(m.id);
        m.error ? reject(new Error(m.error.message)) : resolve(m.result);
      }
    };
    return p;
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
      setTimeout(() => {
        if (this.pending.has(id)) { this.pending.delete(id); reject(new Error("CDP 超时: " + method)); }
      }, 30000);
    });
  }
  async eval(expr) {
    const r = await this.send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
    if (r && r.exceptionDetails) throw new Error(r.exceptionDetails.text);
    return r?.result?.value;
  }
  close() { try { this.ws.close(); } catch {} }
}

/**
 * 执行填充。
 * 关键实现细节：React/Vue 受控组件直接改 el.value 不会触发框架状态更新，
 * 必须用原型链上的原生 setter 赋值，再派发 input/change 事件，
 * 否则页面上看着填了、一提交却是空的。
 */
const FILL_JS = String.raw`(tasks) => {
  const nativeSetter = (el, val) => {
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
                : el instanceof HTMLSelectElement ? HTMLSelectElement.prototype
                : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, "value");
    if (desc && desc.set) desc.set.call(el, val);
    else el.value = val;
  };
  const results = [];
  const els = document.querySelectorAll("input, textarea, select");
  const live = [];
  for (const el of els) {
    const t = (el.type || el.tagName).toLowerCase();
    if (["hidden","password","file","submit","button","image","reset","checkbox","radio"].includes(t)) continue;
    if (el.disabled || el.readOnly) continue;
    const st = getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden") continue;
    const r = el.getBoundingClientRect();
    if (r.width < 2 && r.height < 2) continue;
    live.push(el);
  }
  for (const task of tasks) {
    const el = live[task.i];
    if (!el) { results.push({ i: task.i, ok: false, why: "控件不存在" }); continue; }
    // 非空不覆盖：尊重你手动填过的内容
    if (String(el.value || "").trim()) { results.push({ i: task.i, ok: false, why: "已有值，跳过" }); continue; }
    let v = String(task.value);
    if (el.maxLength > 0 && v.length > el.maxLength) v = v.slice(0, el.maxLength);
    if (el.tagName === "SELECT") {
      const opt = [...el.options].find(o => (o.text || "").trim() === v.trim() || (o.value || "").trim() === v.trim());
      if (!opt) { results.push({ i: task.i, ok: false, why: "下拉无匹配选项" }); continue; }
      nativeSetter(el, opt.value);
    } else {
      nativeSetter(el, v);
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("blur", { bubbles: true }));
    results.push({ i: task.i, ok: true });
  }
  return results;
}`;

async function main() {
  const args = process.argv.slice(2);
  const val = (f) => { const i = args.indexOf(f); return i >= 0 ? args[i + 1] : null; };
  const dry = args.includes("--dry");
  const site = val("--site");
  const urlOverride = val("--url");

  if (!site) {
    console.log("用法：node job/fill.mjs --site <站点键> [--dry] [--url <投递页>]");
    return;
  }

  const acc = loadJson(ACCOUNTS, "账号库");
  const profile = loadJson(PROFILE, "档案");

  let key = site;
  if (!acc.sites[key]) {
    const cands = Object.keys(acc.sites).filter((k) => k.includes(site));
    if (cands.length === 1) key = cands[0];
    else { console.error(`站点不唯一或不存在：${site}${cands.length ? " → " + cands.join(", ") : ""}`); process.exit(1); }
  }
  const st = acc.sites[key];
  const url = urlOverride || st.url;

  console.log(`站点：${key}　状态：${st.status || "未注册"}`);
  if (!["已注册", "已登录"].includes(st.status)) {
    console.log("");
    console.log("该站点还没注册。网申表单要登录后才能填，先做这一步：");
    console.log(`    node job/login.mjs --site ${key}`);
    return;
  }

  // 探测浏览器与页面。若浏览器没跑，用同一独立 profile 重新打开，
  // 这样 login.mjs 登录过的 Cookie 会话会被复用。
  let info;
  try { info = await cdp("/json/list"); } catch {
    console.log("助手浏览器未运行，正用已保存的会话重新打开…");
    await launchBrowser(url);
    for (let i = 0; i < 30; i++) {
      await new Promise((r) => setTimeout(r, 500));
      try { info = await cdp("/json/list"); if (info && info.length) break; }
      catch {}
    }
    if (!info || !info.length) {
      console.log("页面未就绪。请确认已先登录：node job/login.mjs --site " + key);
      return;
    }
  }
  const host = (url || "").split("/")[2] || "";
  const pages = info.filter((t) => t.type === "page" && t.webSocketDebuggerUrl);
  // 选择优先级：
  //   1. 显式 --url 时，按该 URL 的特征匹配（否则会一直选中站点的首页而非投递页）
  //   2. 未指定 --url 时，按站点 host 匹配
  //   3. 兜底取最新打开的 tab
  let t = null;
  if (urlOverride) {
    const tail = urlOverride.split("/").pop() || urlOverride;
    t = pages.find((p) => p.url === urlOverride)
     || pages.find((p) => tail && p.url.includes(tail))
     || pages.find((p) => p.url.startsWith(urlOverride.slice(0, 60)));
  }
  if (!t && host) t = pages.find((p) => p.url.includes(host));
  if (!t) t = pages[pages.length - 1];
  if (!t) { console.log("没有可用页面。"); return; }

  const page = await Page.connect(t.webSocketDebuggerUrl);
  try {
    console.log(`页面：${t.title || "(无标题)"}`);
    console.log(`URL：${t.url}`);
    console.log("");

    const controls = await page.eval(SCAN_JS);
    if (!controls || !controls.length) {
      console.log("页面上没有找到可填的输入控件。");
      console.log("可能原因：投递表单在弹窗/新页面里，或需要先点「立即申请」才出现。");
      console.log("请在那个浏览器里手动进入投递表单页，然后重跑本命令。");
      return;
    }

    const plan = buildPlan(profile, controls);
    renderPlan(plan, dry);

    const tasks = plan.filter((p) => p.rule && !p.empty)
      .map((p) => ({ i: p.c.i, value: String(p.value) }));

    if (dry) {
      console.log("\n[试运行] 未修改页面。去掉 --dry 即真正填入。");
      return;
    }
    if (!tasks.length) { console.log("\n没有可填的字段（档案缺值或字段都不匹配）。"); return; }

    const results = await page.eval(`(${FILL_JS})(${JSON.stringify(tasks)})`);
    const ok = results.filter((r) => r.ok).length;
    console.log(`\n已填入 ${ok}/${tasks.length} 项。`);
    for (const r of results.filter((x) => !x.ok)) {
      const p = tasks.find((tp) => tp.i === r.i);
      const lbl = p ? `（${controls[r.i]?.label || ""}）` : "";
      console.log(`  未填 #${r.i}${lbl} → ${r.why}`);
    }
    console.log("");
    console.log("=".repeat(66));
    console.log("  已填好，**没有提交**。请在那个浏览器里：");
    console.log("    1. 逐项核对 —— 尤其 学历 / 届别 / 专业名称 / 应聘岗位");
    console.log("    2. 上传简历附件（在 job/resumes/ 下，按岗位生成的那份）");
    console.log("    3. 补齐上面列出的「档案缺值」项");
    console.log("    4. 确认无误后，由你自己按提交按钮");
    console.log("=".repeat(66));
  } finally {
    page.close();
  }
}

main().catch((e) => { console.error("错误：" + e.message); process.exit(1); });
