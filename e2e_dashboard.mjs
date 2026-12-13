// 通过 Chrome DevTools Protocol 驱动无头浏览器，对看板做交互级验证
const PORT = Number(process.env.CDP_PORT || 9333);
const URL_MATCH = process.env.CDP_URL_MATCH || "_dash_e2e.html";
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function findTarget() {
  for (let i = 0; i < 60; i++) {
    try {
      const r = await fetch(`http://127.0.0.1:${PORT}/json/list`);
      const list = await r.json();
      // 必须精确匹配本次测试页，避免连到残留实例上带状态的旧页面
      const t = list.find(x => x.type === "page" && x.webSocketDebuggerUrl &&
        (x.url || "").indexOf(URL_MATCH) >= 0);
      if (t) return t;
    } catch (_) { /* 还没起来 */ }
    await sleep(1000);
  }
  throw new Error("未找到可调试的页面目标（URL 需包含 " + URL_MATCH + "）");
}

function connect(url) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
    let id = 0;
    const pending = new Map();
    ws.onopen = () => resolve({
      send(method, params) {
        return new Promise((res, rej) => {
          const mid = ++id;
          pending.set(mid, { res, rej });
          ws.send(JSON.stringify({ id: mid, method, params }));
        });
      },
      close() { ws.close(); }
    });
    ws.onerror = e => reject(new Error("ws 连接失败"));
    ws.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.id && pending.has(m.id)) {
        const { res, rej } = pending.get(m.id);
        pending.delete(m.id);
        if (m.error) rej(new Error(JSON.stringify(m.error)));
        else res(m.result);
      }
    };
  });
}

// 测试结束后让浏览器自己退出——避免残留无头进程占端口、占内存
async function shutdownBrowser() {
  try {
    const v = await (await fetch(`http://127.0.0.1:${PORT}/json/version`)).json();
    if (!v.webSocketDebuggerUrl) return false;
    const cdp = await connect(v.webSocketDebuggerUrl);
    await cdp.send("Browser.close", {});
    cdp.close();
    console.log("已通过 CDP Browser.close 关闭测试浏览器");
    return true;
  } catch (e) {
    console.log("关闭测试浏览器失败（请手动确认）: " + e.message);
    return false;
  }
}

const results = [];
function check(name, pass, detail) {
  results.push({ name, pass, detail });
  console.log((pass ? "  PASS  " : "  FAIL  ") + name + (detail ? "  -> " + detail : ""));
}
// 统计卡文本形如 "2,087/ 55,703"，只取第一个数字
function firstNum(s) {
  const m = String(s).match(/[\d,]+/);
  return m ? parseInt(m[0].replace(/,/g, ""), 10) : NaN;
}

(async () => {
  const target = await findTarget();
  const cdp = await connect(target.webSocketDebuggerUrl);

  const evaluate = async expr => {
    const r = await cdp.send("Runtime.evaluate", {
      expression: expr, returnByValue: true, awaitPromise: true
    });
    if (r.exceptionDetails) throw new Error("页面异常: " + JSON.stringify(r.exceptionDetails.text || r.exceptionDetails));
    return r.result.value;
  };

  // 等待看板就绪（表头渲染出来即说明解压 + 首次渲染完成）
  let ready = false;
  for (let i = 0; i < 90; i++) {
    try {
      const n = await evaluate("document.querySelectorAll('#thead th').length");
      if (n > 0) { ready = true; break; }
    } catch (_) { /* ignore */ }
    await sleep(1000);
  }
  check("看板加载并就绪", ready);

  // A. 顶部元信息（数据每日更新，断言必须从页面自身取基准，不能写死旧快照值）
  const meta = await evaluate("document.getElementById('meta').innerText");
  const metaCampus = (meta.match(/校招\s*([\d,]+)/) || [])[1];
  const metaCivil = (meta.match(/公考事业编\s*([\d,]+)/) || [])[1];
  const nCampus = parseInt((metaCampus || "").replace(/,/g, ""), 10);
  const nCivil = parseInt((metaCivil || "").replace(/,/g, ""), 10);
  check("元信息含校招条数且合理", nCampus > 50000, "校招 " + metaCampus);
  check("元信息含公考条数且合理", nCivil > 90000, "公考 " + metaCivil);

  // B. 校招默认视图
  const hit0 = await evaluate("document.querySelector('#stats .card .v').innerText");
  const rows0 = await evaluate("document.querySelectorAll('#tbody tr').length");
  check("校招默认命中 = 全量", firstNum(hit0) === nCampus, hit0.replace(/\s+/g, " "));
  check("校招默认每页渲染 50 行", rows0 === 50, "实际 " + rows0 + " 行");

  // C. 排序（点击“点击量”表头）
  const sorted = await evaluate(`(function(){
    var ths=[...document.querySelectorAll('#thead th')];
    var t=ths.find(function(x){return x.dataset.k==='clickCount'});
    t.click();
    return document.getElementById('sortHint').innerText;
  })()`);
  check("点击表头排序生效", /点击/.test(sorted), sorted.slice(0, 60));

  // D. 画像预设
  const preset = await evaluate(`(function(){
    document.getElementById('preset').click();
    return {
      hit: document.querySelector('#stats .card .v').innerText,
      pos: (document.getElementById('fpos')||{}).value,
      loc: (document.getElementById('floc')||{}).value,
      gy: [...document.querySelectorAll('[data-multi="graduateYear"] .chip.on')].map(function(c){return c.textContent}),
      edu: [...document.querySelectorAll('[data-multi="educationRequirement"] .chip.on')].map(function(c){return c.textContent})
    };
  })()`);
  const hitNum = firstNum(preset.hit);
  check("画像预设命中数 > 0", hitNum > 0, "命中 " + hitNum + " 条");
  check("画像预设写入届别 27届", preset.gy.join(",") === "27届", preset.gy.join(","));
  check("画像预设写入学历 本科", preset.edu.join(",") === "本科", preset.edu.join(","));
  check("画像预设写入江浙沪皖地区", (preset.loc || "").indexOf("宁波") >= 0, (preset.loc || "").slice(0, 40));

  // E. 关键词 + 岗位方向组合筛选
  const combo = await evaluate(`(function(){
    var fp=document.getElementById('fpos'); fp.value='测试|安全';
    fp.dispatchEvent(new Event('input',{bubbles:true}));
    return new Promise(function(res){ setTimeout(function(){
      res(document.querySelector('#stats .card .v').innerText);
    }, 600); });
  })()`);
  const comboNum = firstNum(combo);
  check("岗位方向筛选后命中数收窄", comboNum > 0 && comboNum < hitNum, comboNum + " < " + hitNum);

  // F. 重置 -> 公考标签页
  const civilInfo = await evaluate(`(function(){
    document.getElementById('reset').click();
    var tabs=document.querySelectorAll('#tabs .tab');
    tabs[1].click();
    var sel=document.querySelector('select[data-single="province"]');
    var opts=[...sel.options].filter(function(o){return o.value!==''}).map(function(o){return o.textContent});
    return {
      tab: tabs[1].textContent,
      hit: document.querySelector('#stats .card .v').innerText,
      opts: opts.length,
      hasZJ: opts.indexOf('浙江')>=0,
      labels: opts.slice(0,3).join('|')
    };
  })()`);
  check("切到公考事业编标签", /公考事业编/.test(civilInfo.tab), civilInfo.tab);
  check("公考命中 = 全量", firstNum(civilInfo.hit) === nCivil, String(civilInfo.hit).replace(/\s+/g, " "));
  check("省份下拉为 35 项规范取值（不含“全部”）", civilInfo.opts === 35, "实际 " + civilInfo.opts + " 项, 前3: " + civilInfo.labels);
  check("省份下拉含浙江", civilInfo.hasZJ);

  // G. 公考地区筛选（江浙沪皖）
  const civilLoc = await evaluate(`(function(){
    document.getElementById('jzhw').click();
    return new Promise(function(res){ setTimeout(function(){
      res(document.querySelector('#stats .card .v').innerText);
    }, 700); });
  })()`);
  const civilNum = firstNum(civilLoc);
  check("公考江浙沪皖筛选命中 0 < n < 全量", civilNum > 0 && civilNum < nCivil, "命中 " + civilNum + " 条");

  // H. 表格内容抽查
  const cell = await evaluate(`(function(){
    var tr=document.querySelector('#tbody tr');
    return tr ? tr.innerText.replace(/\\s+/g,' ').slice(0,110) : '';
  })()`);
  check("首行有实际内容", cell.length > 20, cell);

  // ================= 求职工作台 =================
  const jobTabInfo = await evaluate(`(function(){
    var tabs=[...document.querySelectorAll('#tabs .tab')];
    var jt=tabs.find(function(b){return b.dataset.t==='job'});
    if(!jt) return {ok:false};
    jt.click();
    return {
      ok: true,
      on: jt.classList.contains('on'),
      dataHidden: document.getElementById('dataView').style.display === 'none',
      jobShown: document.getElementById('jobView').style.display !== 'none',
      subtabs: [...document.querySelectorAll('.jtab')].map(function(b){return b.textContent}),
      exportDisabled: document.getElementById('exportBtn').disabled
    };
  })()`);
  check("存在并切换到求职工作台页签", jobTabInfo.ok && jobTabInfo.on);
  check("切换到工作台时隐藏数据表格视图", jobTabInfo.dataHidden === true);
  check("工作台五个子页签齐全",
    jobTabInfo.subtabs && jobTabInfo.subtabs.join(",") === "投递台账,简历工坊,网申助手,账号与登录,我的档案",
    (jobTabInfo.subtabs || []).join(","));
  check("工作台页签下禁用 CSV 导出（无表格结构）", jobTabInfo.exportDisabled === true);

  // I. 投递台账
  const ledger = await evaluate(`(function(){
    var cells=[...document.querySelectorAll('#jobView .jstat .cell')];
    var get=function(l){ var c=cells.find(function(x){return x.querySelector('.l').textContent===l}); return c?c.querySelector('.n').textContent:null };
    var rows=document.querySelectorAll('#jobView .jrow').length;
    return { total:get('台账总数'), active:get('进行中'), due:get('7 天内截止'), rows:rows };
  })()`);
  check("台账总数 > 0", parseInt(ledger.total, 10) > 0, "总数 " + ledger.total);
  check("台账进行中数量合理", parseInt(ledger.active, 10) > 0, "进行中 " + ledger.active);
  check("台账渲染出岗位行", ledger.rows > 0, ledger.rows + " 行");
  const ledgerStatSum = parseInt(ledger.total, 10);
  const statCells = await evaluate(`(function(){
    var seq=['待投递','已投递','笔试','面试','offer','已拒','已挂','放弃'];
    var cells=[...document.querySelectorAll('#jobView .jstat .cell')];
    return cells.filter(function(c){return seq.indexOf(c.querySelector('.l').textContent)>=0})
                .map(function(c){return parseInt(c.querySelector('.n').textContent,10)})
                .reduce(function(a,b){return a+b},0);
  })()`);
  check("台账状态分组求和 = 总数", statCells === ledgerStatSum, statCells + " vs " + ledgerStatSum);

  // J. 简历工坊
  const resume = await evaluate(`(function(){
    var tabs=[...document.querySelectorAll('.jtab')];
    tabs.find(function(b){return b.textContent==='简历工坊'}).click();
    var sel=document.querySelector('#resumeSel');
    var pre=document.querySelector('#jobView .jpre');
    return {
      hasSel: !!sel,
      count: sel ? sel.options.length : 0,
      preview: pre ? pre.textContent.length : 0,
      hasName: pre ? pre.textContent.indexOf('示例用户')>=0 : false
    };
  })()`);
  check("简历工坊列出已生成简历", resume.count > 0, resume.count + " 份");
  check("简历预览有内容", resume.preview > 300, resume.preview + " 字符");
  check("简历预览含本人姓名", resume.hasName);

  // K. 网申助手
  const apply = await evaluate(`(function(){
    var tabs=[...document.querySelectorAll('.jtab')];
    tabs.find(function(b){return b.textContent==='网申助手'}).click();
    var sel=document.querySelector('#applySel');
    var ok=document.querySelectorAll('#jobView .jitem').length;
    var miss=document.querySelectorAll('#jobView .jitem.miss').length;
    var txt=document.querySelector('#jobView').textContent;
    return {
      hasSel:!!sel, count: sel?sel.options.length:0,
      items: ok, missing: miss,
      hasPhone: txt.indexOf('13800000000')>=0,
      hasSchool: txt.indexOf('湖北师范大学')>=0
    };
  })()`);
  check("网申助手列出草案", apply.count > 0, apply.count + " 份");
  check("草案含可填写字段", apply.items > 0, apply.items + " 项");
  check("草案正确带出手机号", apply.hasPhone);
  check("草案正确带出毕业院校", apply.hasSchool);

  // L. 我的档案
  const prof = await evaluate(`(function(){
    var tabs=[...document.querySelectorAll('.jtab')];
    tabs.find(function(b){return b.textContent==='我的档案'}).click();
    var cells=[...document.querySelectorAll('#jobView .jstat .cell')];
    var v=function(l){var c=cells.find(function(x){return x.querySelector('.l').textContent===l});return c?c.querySelector('.n').textContent:null};
    var known=parseInt(v('已确定字段'),10), miss=parseInt(v('待补录'),10);
    return {pct:v('完整度'), known:known, miss:miss, total:known+miss};
  })()`);
  check("档案显示完整度百分比", /%$/.test(prof.pct || ""), prof.pct);
  check("档案已确定 + 待补录 = 字段总数", prof.total > 40, prof.known + " + " + prof.miss + " = " + prof.total);

  // M. 账号与登录
  const acct = await evaluate(`(function(){
    var tabs=[...document.querySelectorAll('.jtab')];
    tabs.find(function(b){return b.textContent==='账号与登录'}).click();
    var view=document.getElementById('jobView');
    var cells=[...view.querySelectorAll('.jstat .cell')];
    var v=function(l){var c=cells.find(function(x){return x.querySelector('.l').textContent===l});return c?c.querySelector('.n').textContent:null};
    var rows=[...view.querySelectorAll('.jrow')];
    var statuses=rows.map(function(r){var d=r.querySelector('.st,.dl');return d?d.textContent.trim():''});
    var h3=[...view.querySelectorAll('.jcard h3')].map(function(x){return x.textContent});
    var hasCmd=/node job\\/login\\.mjs/.test(view.textContent);
    // 站点键形如 moka:vivo / selfhosted:huawei.com，冒号必须存在
    var keyShaped=rows.filter(function(r){
      var t=r.querySelector('.co'); if(!t) return false;
      return t.textContent.indexOf(':')>0;
    }).length;
    return {total:v('站点总数'), undone:v('未注册'), ready:v('可投递'),
            mixed:v('多企业入口'), rows:rows.length, statuses:statuses,
            heads:h3, hasCmd:hasCmd, keyShaped:keyShaped};
  })()`);
  check("账号页显示站点总数", parseInt(acct.total,10) > 100, acct.total);
  check("账号页未注册数 = 总数 - 可投递",
    parseInt(acct.undone,10) + parseInt(acct.ready,10) === parseInt(acct.total,10),
    acct.undone + " + " + acct.ready + " = " + acct.total);
  check("账号页列出多企业入口数量", parseInt(acct.mixed,10) >= 0, acct.mixed);
  check("账号页不出现「聚合平台」这个已被推翻的说法",
    !/聚合平台/.test(acct.heads.join(" ")), acct.heads.join(" | ").slice(0, 80));
  check("账号页渲染出站点行", acct.rows > 0, acct.rows + " 行");
  check("账号页站点键均为 平台:企业 形式", acct.keyShaped === acct.rows,
    acct.keyShaped + "/" + acct.rows);
  check("账号页含注册/登录命令说明", acct.hasCmd === true);
  check("账号页有三个操作区块（企业站/多企业入口/怎么登录）",
    acct.heads && acct.heads.length >= 3, (acct.heads || []).join(" | "));
  check("账号页状态取值合法",
    acct.statuses.every(function(s){return ['未注册','待验证','已注册','已登录'].indexOf(s)>=0}),
    Array.from(new Set(acct.statuses)).join(","));

  // N. 回到数据视图，确认原功能未被破坏
  const back = await evaluate(`(function(){
    var tabs=[...document.querySelectorAll('#tabs .tab')];
    tabs.find(function(b){return b.dataset.t==='campus'}).click();
    return {
      dataShown: document.getElementById('dataView').style.display !== 'none',
      jobHidden: document.getElementById('jobView').style.display === 'none',
      hit: document.querySelector('#stats .card .v').innerText,
      exportEnabled: document.getElementById('exportBtn').disabled === false
    };
  })()`);
  check("切回校招后数据视图恢复", back.dataShown && back.jobHidden);
  check("切回后命中数恢复全量", firstNum(back.hit) === nCampus, back.hit.replace(/\s+/g, " "));
  check("切回后 CSV 导出恢复可用", back.exportEnabled);

  const failed = results.filter(r => !r.pass);
  console.log("\n总计 " + results.length + " 项，通过 " + (results.length - failed.length) + "，失败 " + failed.length);
  cdp.close();
  await shutdownBrowser();
  process.exit(failed.length ? 1 : 0);
})().catch(async e => {
  console.error("驱动失败:", e.message);
  await shutdownBrowser();
  process.exit(2);
});
