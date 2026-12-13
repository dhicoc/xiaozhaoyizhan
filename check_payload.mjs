import fs from "node:fs";

const html = fs.readFileSync("_smoke_dashboard.html", "utf8");
const m = html.match(/<script id="payload" type="application\/json">([\s\S]*?)<\/script>/);
if (!m) { console.error("payload 标签未找到"); process.exit(1); }
const raw = JSON.parse(m[1]);

async function inflate(b64) {
  const bin = Buffer.from(b64, "base64");
  const ds = new DecompressionStream("gzip");
  const txt = await new Response(new Blob([bin]).stream().pipeThrough(ds)).text();
  return JSON.parse(txt);
}

for (const k of ["campus", "civil"]) {
  const p = await inflate(raw[k]);
  console.log("[" + k + "] fields=" + p.fields.length +
    " rows=" + p.data.length +
    " dicts=" + Object.keys(p.dicts).join(",") +
    " opts=" + Object.keys(p.opts).join(","));
  const idx = {};
  p.fields.forEach((f, i) => { idx[f] = i; });
  const row = p.data[0];
  const o = {};
  for (const f of p.fields) o[f] = row[idx[f]];
  for (const df of Object.keys(p.dicts)) o[df] = p.dicts[df][o[df]];
  console.log("  row0 = " + JSON.stringify(o).slice(0, 260));
}
console.log("payload OK");
