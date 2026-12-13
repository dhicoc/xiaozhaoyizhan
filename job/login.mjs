#!/usr/bin/env node
/**
 * 登录助手 —— 打开站点登录页、持久化会话、探测登录状态。
 *
 *   node job/login.mjs --site moka:shopee           # 打开该站点登录页，等你手动登录
 *   node job/login.mjs --site moka:shopee --check   # 只探测当前 profile 是否已登录
 *   node job/login.mjs --list                       # 列出需要登录的站点（读账号库）
 *   node job/login.mjs --close                      # 关闭助手浏览器
 *
 * 设计边界（硬约束，不可绕过）：
 *   1. 不使用你的日常浏览器 profile —— 用独立目录 job/.browser，互不干扰。
 *   2. 不代填密码、不代收短信验证码、不代扫码。登录动作由你本人完成。
 *   3. 不做自动提交。登录后由 apply_page.mjs 负责把表单填好，提交按钮归你。
 *   4. 会话（Cookie）留在 job/.browser 里，属本地文件，不外传。
 *
 * 为什么用独立 profile 而不是重用你已登录的浏览器：
 *   调起你正在用的 Chrome 需要关掉它再以调试模式重启，会打断你当前工作；
 *   独立 profile 可以长期驻留、随开随用，代价只是首次要在里面登录一遍。
 */
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import net from "node:net";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(__dirname, "..");
const JOB = join(ROOT, "job");
export const PROFILE_DIR = join(JOB, ".browser");
export const ACCOUNTS = join(JOB, "accounts.json");
export const STATE = join(JOB, ".browser_state.json");
export const PORT = Number(process.env.BROWSER_PORT || 9333);

// 本机可用的 Chromium 内核浏览器，按优先级探测
const CANDIDATES = [
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
];

export function findBrowser() {
  for (const p of CANDIDATES) if (existsSync(p)) return p;
  throw new Error("找不到 Chrome 或 Edge。请确认已安装。");
}

export function loadAccounts() {
  if (!existsSync(ACCOUNTS)) {
    console.error("账号库不存在。先跑：python job/accounts.py --sync");
    process.exit(1);
  }
  return JSON.parse(readFileSync(ACCOUNTS, "utf8"));
}

function readState() {
  if (!existsSync(STATE)) return {};
  try { return JSON.parse(readFileSync(STATE, "utf8")); } catch { return {}; }
}

function writeState(s) {
  mkdirSync(JOB, { recursive: true });
  writeFileSync(STATE, JSON.stringify(s, null, 1), "utf8");
}

export function portOpen(port) {
  return new Promise((res) => {
    const s = net.connect({ host: "127.0.0.1", port }, () => { s.destroy(); res(true); });
    s.on("error", () => res(false));
    s.setTimeout(600, () => { s.destroy(); res(false); });
  });
}

export async function cdpHttp(path) {
  const r = await fetch(`http://127.0.0.1:${PORT}${path}`);
  return r.json();
}

/** 极简 CDP 客户端：连接页面 target 并求值 / 导航。 */
export class Page {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }

  static async connect(wsUrl) {
    const ws = new WebSocket(wsUrl);
    await new Promise((res, rej) => {
      ws.onopen = res;
      ws.onerror = (e) => rej(new Error("WS 连接失败: " + e.message));
    });
    const p = new Page(ws);
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && p.pending.has(msg.id)) {
        const { resolve, reject } = p.pending.get(msg.id);
        p.pending.delete(msg.id);
        msg.error ? reject(new Error(msg.error.message)) : resolve(msg.result);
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
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error(`CDP 超时: ${method}`));
        }
      }, 30000);
    });
  }

  async eval(expr) {
    const r = await this.send("Runtime.evaluate", {
      expression: expr, returnByValue: true, awaitPromise: true,
    });
    return r?.result?.value;
  }

  close() { try { this.ws.close(); } catch {} }
}

export async function launchBrowser(url) {
  const exe = findBrowser();
  mkdirSync(PROFILE_DIR, { recursive: true });
  const args = [
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${PROFILE_DIR}`,
    "--no-first-run", "--no-default-browser-check",
    "--disable-features=Translate,AutomationControlled",
    url,
  ];
  // detached + unref：助手浏览器要活过本脚本，下次 --check 才能复用
  const child = spawn(exe, args, { detached: true, stdio: "ignore" });
  child.unref();
  writeState({ port: PORT, pid: child.pid, startedAt: new Date().toISOString() });
  // 等端口起来
  for (let i = 0; i < 40; i++) {
    await new Promise((r) => setTimeout(r, 400));
    if (await portOpen(PORT)) return true;
  }
  throw new Error("浏览器启动后调试端口未就绪。");
}

/** 找到目标页面（优先匹配 URL 关键字的 tab）。 */
async function findTarget(match) {
  const list = await cdpHttp("/json/list");
  const pages = list.filter((t) => t.type === "page" && t.webSocketDebuggerUrl);
  if (!pages.length) return null;
  if (match) {
    const hit = pages.find((t) => t.url.includes(match));
    if (hit) return hit;
  }
  return pages[pages.length - 1];
}

/**
 * 探测登录状态。
 * 判据：页面 URL 是否离开了 login 路径 + 是否出现「登录可见」的正向标记。
 * 只看 URL 会误判（很多站点登录成功仍停在原页面做跳转），
 * 所以补一个「页面里有登录表单特征元素」的反向判据做交叉验证。
 */
async function detectLogin(page) {
  return await page.eval(`(() => {
    const url = location.href;
    const body = document.body ? document.body.innerText.slice(0, 4000) : "";
    const html = document.documentElement.outerHTML;

    // 反向判据：还看得见登录表单 -> 未登录
    const hasPwd = !!document.querySelector('input[type=password]');
    const hasCode = /验证码|获取验证码|短信登录|扫码登录|手机号登录/.test(body);
    const urlIsLogin = /\\/(login|signin|sign-in|register|auth)\\b/i.test(url);

    // 正向判据：出现只有登录后才有的东西
    const logoutHint = /退出登录|注销|我的简历|个人中心|投递记录|我的投递|我的申请/.test(body);
    const userHint = /您好|欢迎[，,]\\s*\\S|简历完善度/.test(body);

    // 站点自定义：登录后常见的 SPA 状态
    const hasApp = !!document.querySelector('.user-info,.userInfo,.avatar,[class*=avatar],[class*=user-name]');

    let state = "unknown";
    if (logoutHint || userHint || hasApp) state = "logged_in";
    else if (hasPwd || urlIsLogin || hasCode) state = "logged_out";
    return { state, url, title: document.title,
             hasPwd, hasCode, urlIsLogin, logoutHint, userHint, hasApp };
  })()`);
}

function siteUrl(acc, key) {
  const s = acc.sites[key];
  if (s) return s.url || "";
  const cands = Object.keys(acc.sites).filter((k) => k.includes(key));
  if (cands.length === 1) return acc.sites[cands[0]].url || "";
  return "";
}

function resolveKey(acc, key) {
  if (acc.sites[key]) return key;
  const cands = Object.keys(acc.sites).filter((k) => k.includes(key));
  if (cands.length === 1) return cands[0];
  if (cands.length > 1) {
    console.error(`站点键不唯一，匹配到：${cands.slice(0, 10).join(", ")}`);
    process.exit(1);
  }
  console.error(`账号库里没有站点：${key}（先跑 python job/accounts.py --sync）`);
  process.exit(1);
}

/** 登录页路径：多数 ATS 的登录入口就是站点根 + /login 或自带跳转。 */
function loginUrl(base) {
  if (!base) return "";
  const u = base.replace(/\/+$/, "");
  return u;
}

async function cmdList() {
  const acc = loadAccounts();
  const st = readState();
  const running = st.port ? await portOpen(st.port) : false;
  console.log(`助手浏览器：${running ? `运行中（端口 ${st.port}）` : "未启动"}`);
  console.log(`独立 profile：${PROFILE_DIR}`);
  console.log("");
  const ready = [], todo = [];
  for (const [k, v] of Object.entries(acc.sites)) {
    (v.status === "已注册" || v.status === "已登录" ? ready : todo).push([k, v]);
  }
  console.log(`已注册 ${ready.length} 个 / 共 ${Object.keys(acc.sites).length} 个`);
  if (todo.length) {
    console.log("\n建议从「岗位覆盖最高的企业站」开始（每站单独注册，覆盖越广越优先）：");
    const byJobs = todo.sort((a, b) => (b[1].jobIds?.length || 0) - (a[1].jobIds?.length || 0));
    for (const [k, v] of byJobs.slice(0, 8)) {
      console.log(`  ${k}  ← ${v.platformName}  （${(v.jobIds || []).length} 个岗位）`);
    }
    console.log("\n用法：node job/login.mjs --site <站点键>  打开登录页，登录后自动回填状态");
  }
}

async function cmdCheck(acc, key) {
  const running = await portOpen(PORT);
  if (!running) {
    console.log(`助手浏览器未启动（调试端口 ${PORT} 无响应）。先跑：`);
    console.log("    node job/login.mjs --site <站点键>");
    console.log("");
    // 常见坑：在沙箱/临时 shell 里启动的浏览器，命令一结束就被回收了。
    // 这不是脚本问题，换个终端就能解决 —— 直接把判断方法告诉用户，
    // 免得对着「未启动」反复重试。
    const st = readState();
    if (st.pid) {
      console.log(`（上次启动记录：pid ${st.pid} @ ${st.startedAt}）`);
      console.log("如果刚跑过启动命令却这样报，多半是浏览器被所在 shell 回收了。");
      console.log("排查：任务管理器里看有没有带 --user-data-dir=…job\\.browser 的 chrome 进程。");
      console.log("解决：在你自己的普通终端里跑启动命令，别用沙箱/一次性 shell。");
    }
    return;
  }
  const host = siteUrl(acc, key).split("/")[2] || "";
  const t = await findTarget(host);
  if (!t) { console.log("没有找到匹配的已打开页面。"); return; }
  const page = await Page.connect(t.webSocketDebuggerUrl);
  const info = await detectLogin(page);
  page.close();
  console.log("当前页：" + info.title);
  console.log("URL：" + info.url);
  console.log("判定：" + (info.state === "logged_in" ? "已登录 ✓"
                     : info.state === "logged_out" ? "未登录" : "不确定"));
  console.log("依据：", JSON.stringify({
    有密码框: info.hasPwd, 有验证码文案: info.hasCode,
    URL是登录页: info.urlIsLogin, 有退出登录: info.logoutHint, 有用户元素: info.hasApp,
  }, null, 0));
  if (info.state === "logged_in") {
    console.log(`\n回填账号库：python job/accounts.py --set ${key} --status 已登录`);
  }
}

async function cmdOpen(acc, key) {
  const real = resolveKey(acc, key);
  const s = acc.sites[real];
  const url = loginUrl(s.url);
  if (!url) { console.error("该站点没有入口 URL。"); process.exit(1); }

  console.log(`站点：${real}`);
  console.log(`平台：${s.platformName}　类型：${s.siteType || "待确认"}`);
  console.log(`登录方式：${s.loginMethod}`);
  console.log(`入口：${url}`);
  console.log("");
  console.log("正在打开助手浏览器（独立 profile，不影响你日常使用的浏览器）…");

  const running = await portOpen(PORT);
  if (!running) {
    await launchBrowser(url);
  } else {
    // 已运行：新开一个 tab 到该站点
    try {
      await fetch(`http://127.0.0.1:${PORT}/json/new?${encodeURIComponent(url)}`, { method: "PUT" });
    } catch {
      await launchBrowser(url);
    }
  }

  const host = url.split("/")[2] || "";
  let t = null;
  for (let i = 0; i < 25; i++) {
    await new Promise((r) => setTimeout(r, 600));
    t = await findTarget(host);
    if (t) break;
  }
  if (!t) { console.log("页面尚未就绪，请稍后手动跑 --check 复核。"); return; }

  console.log("");
  console.log("=".repeat(66));
  console.log("  请在那个浏览器窗口里完成登录：");
  console.log("    · 手机号 + 短信验证码 / 微信扫码 / 账号密码 —— 都请你自己操作");
  console.log("    · 我没有也不会代收验证码、代填密码");
  console.log("    · 登录成功后 Cookie 会留在独立 profile 里，后续免登录");
  console.log("=".repeat(66));
  console.log("");
  console.log("登录完成后，跑这条命令让我探测并回填状态：");
  console.log(`    node job/login.mjs --site ${real} --check`);
}

async function cmdClose() {
  const running = await portOpen(PORT);
  if (!running) { console.log("助手浏览器本来就没在运行。"); return; }
  try {
    const v = await cdpHttp("/json/version");
    const page = await Page.connect(v.webSocketDebuggerUrl);
    await page.send("Browser.close");
    page.close();
    console.log("已关闭助手浏览器。会话 Cookie 已保存在独立 profile 中。");
  } catch (e) {
    console.error("关闭失败：" + e.message);
  }
}

async function main() {
  const args = process.argv.slice(2);
  const has = (f) => args.includes(f);
  const val = (f) => { const i = args.indexOf(f); return i >= 0 ? args[i + 1] : null; };

  if (has("--close")) return cmdClose();
  if (has("--list")) return cmdList();

  const key = val("--site");
  if (!key) {
    console.log("用法：");
    console.log("  node job/login.mjs --list");
    console.log("  node job/login.mjs --site <站点键>          打开登录页");
    console.log("  node job/login.mjs --site <站点键> --check  探测登录状态");
    console.log("  node job/login.mjs --close");
    return;
  }
  const acc = loadAccounts();
  if (has("--check")) return cmdCheck(acc, key);
  return cmdOpen(acc, key);
}

// 仅当本文件被直接执行时才跑 main()（被 import 时只导出函数，不自动运行）
const isMain = process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1]);
if (isMain) main().catch((e) => { console.error("错误：" + e.message); process.exit(1); });
