"use strict";

const $ = (id) => document.getElementById(id);
const esc = (x) =>
  String(x ?? "—").replace(
    /[&<>"']/g,
    (s) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        s
      ],
  );
const compact = new Intl.NumberFormat("en", {
  notation: "compact",
  maximumFractionDigits: 2,
});
const integer = new Intl.NumberFormat("zh-CN");
const money = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
});
const preciseMoney = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 4,
  maximumFractionDigits: 4,
});
function usd(value, precise = false) {
  if (value > 0 && value < 0.0001) return "<$0.0001";
  return (precise || (value > 0 && value < 0.01) ? preciseMoney : money).format(
    value,
  );
}
const dateFmt = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
const dt = (t) => (t == null ? "—" : dateFmt.format(new Date(t * 1000)));
const preciseTime = (t) =>
  t == null
    ? "—"
    : dt(t) + ":" + String(new Date(t * 1000).getUTCSeconds()).padStart(2, "0");
const tabs = {
  overview: ["USAGE OVERVIEW", "用量总览"],
  cycles: ["QUOTA WINDOWS", "额度周期"],
  audit: ["AUDIT EVIDENCE", "恢复与核对"],
  pricing: ["PRICE REFERENCE", "价格与社区实测"],
};
const tnames = {
  complete: "完整周期",
  partial: "观测不全",
  open: "截止时仍开放",
  unknown: "证据不足",
  closed: "已关闭",
  ongoing: "仍开放",
  split: "分开",
  merge: "合并",
  merged: "合并",
  separate: "分开",
  primary: "主窗口",
  secondary: "次窗口",
};
const tr = (s) => tnames[s] || s || "未知";
const field = (obj, ...keys) => {
  for (const k of keys) if (obj && obj[k] != null) return obj[k];
  return null;
};
const isComplete = (c) => c && c.completeness === "complete";
let data,
  cycleMap,
  page = 0,
  chosen = null,
  chartObserver,
  active = "overview",
  auditKind = "all";
const kinds = {
  "account-switch": "代理切号",
  "meter-schema": "本机额度桶结构",
  "network-error": "有传输错误信号",
  "new-window-before-expiry": "旧窗口到期前换锚",
  "observation-gap": "额度观测缺口",
  quota_rejected: "代理拒额",
  request_deadline: "请求超时",
  "retained-plan-label": "线程档位标签滞后",
  stream_interrupted: "上游流中断",
  upstream_unavailable: "上游不可用",
};
const defaults = {
  bucket: "primary",
  scope: "all",
  windowId: "*",
  plan: "*",
  model: "*",
  basis: "historical",
  pricingMode: "base",
};
function windowOptions() {
  const current = $("windowId").value;
  const list = data.cycles
    .filter(
      (c) =>
        c.bucket === $("bucket").value &&
        (!["complete", "drained"].includes($("scope").value) ||
          isComplete(c)) &&
        ($("scope").value !== "drained" || c.exhausted_at != null),
    )
    .sort((a, b) => b.first_seen - a.first_seen);
  $("windowId").replaceChildren(
    new Option("全部周期", "*"),
    ...list.map(
      (c) =>
        new Option(
          dt(c.first_seen).slice(0, 16) +
            " · " +
            (c.window_minutes === 300 ? "5h" : "7d") +
            " · " +
            c.plans,
          c.id,
        ),
    ),
  );
  if (list.some((c) => c.id === current) && $("scope").value !== "missing")
    $("windowId").value = current;
  $("windowId").disabled = $("scope").value === "missing";
}
function select(id, vals) {
  const prior = $(id).value,
    names = {
      unknown: "未知",
      prolite: "Pro · prolite",
      promax: "Pro Max · promax",
      plus: "Plus",
      free: "Free",
    };
  $(id).replaceChildren(
    new Option("全部", "*"),
    ...vals.sort().map((v) => new Option(names[v] || v, v)),
  );
  if (vals.includes(prior)) $(id).value = prior;
}
function panel(title, content, aside = "") {
  return (
    '<article class="panel"><div class="panelhead"><h2>' +
    esc(title) +
    '</h2><span class="muted">' +
    esc(aside) +
    "</span></div>" +
    content +
    "</article>"
  );
}
function table(head, rows, className = "") {
  return rows.length
    ? '<div class="scroll"><table class="' +
        esc(className) +
        '"><thead><tr>' +
        head.map((x) => "<th>" + esc(x) + "</th>").join("") +
        "</tr></thead><tbody>" +
        rows
          .map(
            (r) =>
              "<tr>" + r.map((x) => "<td>" + x + "</td>").join("") + "</tr>",
          )
          .join("") +
        "</tbody></table></div>"
    : '<div class="empty">此筛选范围内暂无记录</div>';
}
function safeLink(url, title) {
  try {
    const u = new URL(url);
    if (u.protocol !== "https:") return esc(title);
    return (
      '<a target="_blank" rel="noopener noreferrer" href="' +
      esc(u.href) +
      '">' +
      esc(title) +
      "</a>"
    );
  } catch {
    return esc(title);
  }
}
function pill(s) {
  return (
    '<span class="pill ' +
    (s === "complete" ? "" : "soft") +
    '">' +
    esc(tr(s)) +
    "</span>"
  );
}
function num(n) {
  return integer.format(n || 0);
}
function short(n) {
  return compact.format(n || 0);
}
function priceIndex(premium = $("pricingMode").value === "premium") {
  return ($("basis").value === "historical" ? 0 : 2) + (premium ? 0 : 1);
}
function totals(rows, mode = priceIndex()) {
  const t = { n: 0, i: 0, c: 0, o: 0, r: 0, t: 0, lo: 0, hi: 0, priced: 0 };
  for (const row of rows) {
    for (const k of ["n", "i", "c", "o", "r", "t"]) t[k] += row[k];
    const entry = row.cost?.[mode];
    if (
      entry &&
      entry[2] > 0 &&
      Number.isFinite(entry[0]) &&
      Number.isFinite(entry[1])
    ) {
      t.lo += entry[0];
      t.hi += entry[1];
      t.priced += entry[2];
    }
  }
  return t;
}
function eligible(c) {
  const s = $("scope").value;
  if ($("windowId").value !== "*" && c?.id !== $("windowId").value)
    return false;
  return (
    s === "all" ||
    (s === "complete" && isComplete(c)) ||
    (s === "drained" && isComplete(c) && c.exhausted_at != null) ||
    (s === "assigned" && !!c) ||
    (s === "missing" && !c)
  );
}
function selectedRows() {
  const b = $("bucket").value;
  return data.rows.filter(
    (row) =>
      ($("plan").value === "*" || row.plan === $("plan").value) &&
      ($("model").value === "*" || row.model === $("model").value) &&
      eligible(cycleMap.get(row[b])) &&
      ($("scope").value !== "drained" || !row["after_" + b]),
  );
}
function metric(name, value, caption, wide = false) {
  return (
    '<div class="metric"><label>' +
    esc(name) +
    '</label><strong class="value ' +
    (wide ? "wide" : "") +
    '">' +
    esc(value) +
    "</strong><small>" +
    esc(caption) +
    "</small></div>"
  );
}
function costText(t, precise = false) {
  if (!t.n) return "未知";
  if (!t.priced) return "未估价";
  const l = usd(t.lo, precise),
    h = usd(t.hi, precise);
  return l === h ? l : l + " – " + h;
}
function coveragePercent(t) {
  if (t.priced === t.t) return "100%";
  const percentage = (100 * t.priced) / t.t;
  return percentage >= 99.995
    ? ">99.99%"
    : percentage > 0 && percentage < 0.005
      ? "<0.01%"
      : percentage.toFixed(2) + "%";
}
function cards(rows) {
  const t = totals(rows),
    ids = new Set(
      rows.map((r) => r[$("bucket").value]).filter((x) => cycleMap.has(x)),
    ),
    full = [...ids].filter((x) => isComplete(cycleMap.get(x))).length;
  return (
    '<div class="metrics">' +
    metric("已核实 Token", short(t.t), num(t.t) + " Token") +
    metric(
      "API 等值估算",
      costText(t),
      t.t ? "已计价 " + coveragePercent(t) + " 的筛选 Token" : "无可计价记录",
      true,
    ) +
    metric(
      "输入缓存命中",
      t.i ? ((100 * t.c) / t.i).toFixed(1) + "%" : "—",
      short(t.c) + " 缓存输入 / " + short(t.i) + " 总输入",
    ) +
    metric(
      ($("bucket").value === "primary" ? "主窗口" : "次窗口") + "完整周期",
      String(full),
      num(ids.size) + " 个关联窗口 · " + num(t.n) + " 条计量记录",
    ) +
    "</div>"
  );
}
function splitBy(rows, k) {
  const m = new Map();
  for (const row of rows) {
    if (!m.has(row[k])) m.set(row[k], []);
    m.get(row[k]).push(row);
  }
  return m;
}
function models(rows) {
  const list = [...splitBy(rows, "model")]
    .map(([n, rs]) => [n, totals(rs).t])
    .sort((a, b) => b[1] - a[1]);
  const sum = list.reduce((s, x) => s + x[1], 0);
  return list.length
    ? list
        .slice(0, 7)
        .map(
          ([name, count]) =>
            '<div class="modelrow"><div><span>' +
            esc(name) +
            "</span><strong>" +
            short(count) +
            '</strong></div><div class="track"><i style="width:' +
            (sum ? (100 * count) / sum : 0) +
            '%"></i></div></div>',
        )
        .join("")
    : '<div class="empty">暂无模型用量</div>';
}
function timeline(rows) {
  const canvas = $("trend");
  if (!canvas) return;
  const days = splitBy(rows, "day"),
    sorted = [...days.keys()].sort();
  if (!sorted.length) return;
  const start = Date.parse(sorted[0] + "T00:00:00Z"),
    end = Date.parse(sorted.at(-1) + "T00:00:00Z");
  const a = [];
  for (let t = start; t <= end; t += 86400000) {
    const day = new Date(t).toISOString().slice(0, 10),
      v = totals(days.get(day) || []);
    a.push([day, v.i - v.c, v.c, v.o]);
  }
  function draw() {
    const box = canvas.getBoundingClientRect(),
      dpr = Math.min(devicePixelRatio || 1, 2);
    canvas.width = Math.round(box.width * dpr);
    canvas.height = Math.round(box.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    const W = box.width,
      H = box.height,
      left = 44,
      right = 5,
      top = 9,
      bottom = 23,
      hh = H - top - bottom,
      w = (W - left - right) / a.length;
    const max = Math.max(1, ...a.map((d) => d[1] + d[2] + d[3]));
    ctx.font = "10px Consolas, monospace";
    ctx.textBaseline = "middle";
    for (let j = 0; j <= 3; j++) {
      let y = top + (j * hh) / 3;
      ctx.strokeStyle = "#e7ebec";
      ctx.beginPath();
      ctx.moveTo(left, y);
      ctx.lineTo(W - right, y);
      ctx.stroke();
      ctx.fillStyle = "#718087";
      ctx.fillText(short(max * (1 - j / 3)), 1, y);
    }
    a.forEach((d, k) => {
      let y = H - bottom;
      if (!days.has(d[0])) {
        ctx.fillStyle = "rgba(204,209,212,.19)";
        ctx.fillRect(left + k * w, top, w + 0.1, hh);
        return;
      }
      ["#287463", "#a1c6ae", "#b6ab58"].forEach((c, j) => {
        const h = (d[j + 1] / max) * hh;
        ctx.fillStyle = c;
        ctx.fillRect(left + k * w, y - h, Math.max(0.7, w * 0.84), h);
        y -= h;
      });
    });
    ctx.fillStyle = "#687980";
    for (const k of [
      ...new Set([0, Math.floor((a.length - 1) / 2), a.length - 1]),
    ]) {
      ctx.textAlign =
        k === 0 ? "left" : k === a.length - 1 ? "right" : "center";
      ctx.fillText(a[k][0].slice(5), left + (k + 0.5) * w, H - 8);
    }
    ctx.textAlign = "left";
    canvas.onpointermove = (e) => {
      const k = Math.floor((e.clientX - box.left - left) / w);
      if (a[k]) {
        $("chartReadout").textContent =
          a[k][0] +
          " · " +
          (days.has(a[k][0])
            ? num(a[k][1] + a[k][2] + a[k][3]) + " Token"
            : "此筛选下无观测");
      }
    };
  }
  draw();
  chartObserver = new ResizeObserver(draw);
  chartObserver.observe(canvas);
}
function cycleRows(rows) {
  const b = $("bucket").value,
    m = splitBy(rows, b);
  const list = data.cycles
    .filter(
      (c) =>
        c.bucket === b &&
        eligible(c) &&
        (m.has(c.id) ||
          ($("plan").value === "*" &&
            $("model").value === "*" &&
            $("scope").value !== "missing")),
    )
    .sort((a, b) => b.first_seen - a.first_seen);
  return { list, m };
}
function costCell(rows, sum) {
  const premium = $("pricingMode").value === "premium";
  const label = premium ? "含长上下文规则" : "Standard 基础";
  const partial = sum.priced > 0 && sum.priced < sum.t;
  const base =
    premium && sum.priced
      ? "<small>Standard 基础 " +
        esc(costText(totals(rows, priceIndex(false)))) +
        "</small>"
      : "";
  return (
    '<div class="cycle-cost"><strong class="cycle-amount">' +
    esc(costText(sum)) +
    "</strong><span>" +
    label +
    (partial ? " · 已估小计" : "") +
    "</span>" +
    base +
    "</div>"
  );
}
function planCell(c, rows) {
  const names = [
    ...new Set((c.segments || []).map((s) => s.plan || "unknown")),
  ];
  if (names.length < 2) return esc(c.plans || names[0] || "未知");
  const groups = splitBy(rows, "plan");
  const included = [...new Set([...names, ...groups.keys()])].filter((p) =>
    groups.has(p),
  );
  if (!included.length) return esc(c.plans || "未知");
  return (
    '<div class="plan-estimates">' +
    included
      .map((p) => {
        const t = totals(groups.get(p));
        return (
          "<span>" +
          esc(p === "unknown" ? "未知档位" : p) +
          " <b>" +
          esc(costText(t, true)) +
          "</b>" +
          (t.priced && t.priced < t.t ? "（小计）" : "") +
          "</span>"
        );
      })
      .join("") +
    "</div>"
  );
}
function coverageCell(c, rows, sum) {
  const mode = priceIndex(),
    lines = [];
  const label = sum.t
    ? "关联 Token 定价 " + coveragePercent(sum)
    : "无关联计量";
  if (sum.t > sum.priced) {
    const missing = [
      ...new Set(
        rows
          .filter((r) => (r.cost?.[mode]?.[2] || 0) < r.t)
          .map((r) => r.model),
      ),
    ];
    const labels = {
      unknown_model: "无已核实模型单价",
      unknown_historical_price: "无同期单价",
      unknown_cache_read_rate: "无缓存读取单价",
      missing_or_invalid_counts: "计量分项不足",
      invalid_cache_count: "缓存计量异常",
      invalid_write_count: "写入计量异常",
    };
    const reasons = [
      ...new Set(
        rows.flatMap((r) =>
          Object.keys(r.unpriced?.[mode] || {}).map(
            (k) => labels[k] || "计价依据不足",
          ),
        ),
      ),
    ];
    lines.push(
      "未估价 " +
        num(sum.t - sum.priced) +
        " Token · " +
        missing.join("、") +
        (reasons.length ? "（" + reasons.join("、") + "）" : ""),
    );
  }
  const recovered = rows.reduce((n, r) => n + (r.recovered || 0), 0);
  if (recovered) {
    const archiveOnly = rows
      .filter((r) => r.recovered)
      .every((r) =>
        Object.keys(r.recoverySources || {}).every(
          (k) => k === "archive-response",
        ),
      );
    lines.push(
      (archiveOnly ? "含归档恢复 " : "含历史恢复 ") + num(recovered) + " Token",
    );
  } else if (rows.some((r) => r.recovered == null))
    lines.push("恢复来源覆盖未知");
  const bounded = rows.reduce((n, r) => n + (r.bounded?.[mode] || 0), 0);
  if (bounded) lines.push("上下文边界不明 " + num(bounded) + " Token");
  const plan = $("plan").value,
    model = $("model").value;
  const unassigned = c.unassigned
    ?.filter(
      (r) =>
        (plan === "*" || r.plan === plan || !r.plan || r.plan === "unknown") &&
        (model === "*" ||
          r.model === model ||
          !r.model ||
          r.model === "unknown") &&
        ($("scope").value !== "drained" || !r.after),
    )
    .reduce((n, r) => n + r.t, 0);
  if (unassigned) lines.push("同期归属待定 " + num(unassigned) + " Token");
  if (unassigned === undefined) lines.push("同期未归属覆盖未知");
  return (
    '<div class="price-coverage"><span>' +
    esc(label) +
    "</span>" +
    lines.map((line) => "<small>" + esc(line) + "</small>").join("") +
    "</div>"
  );
}
function windowTable(rows, brief = false, completeOnly = false) {
  const grouped = cycleRows(rows),
    m = grouped.m;
  const list = completeOnly ? grouped.list.filter(isComplete) : grouped.list;
  const per = brief ? 5 : 14;
  if (page * per >= list.length) page = 0;
  return (
    table(
      [
        "额度周期（上海）",
        "API 等值估算（USD）",
        "订阅分段",
        "定价与数据覆盖",
        "筛选后 Token",
      ],
      list
        .slice(brief ? 0 : page * per, brief ? per : (page + 1) * per)
        .map((c) => {
          const cycleData = m.get(c.id) || [],
            sum = totals(cycleData);
          return [
            '<button class="rowbutton" data-cycle="' +
              esc(c.id) +
              '">#' +
              esc(c.id) +
              " · " +
              esc(dt(c.first_seen)) +
              '</button><br><span class="muted">到期 ' +
              esc(dt(c.reset_at)) +
              '</span><div class="window-state">' +
              pill(c.completeness) +
              " <small>最低 / 最高 " +
              esc(c.min_used ?? "—") +
              " / " +
              esc(c.max_used ?? "—") +
              "%</small></div>",
            costCell(cycleData, sum),
            planCell(c, cycleData),
            coverageCell(c, cycleData, sum),
            sum.n ? num(sum.t) : "未知",
          ];
        }),
      "cycle-table",
    ) +
    (!brief && list.length > per
      ? '<div class="pager"><button class="smallbtn" id="prev">上一页</button>' +
        num(page + 1) +
        " / " +
        num(Math.ceil(list.length / per)) +
        '<button class="smallbtn" id="next">下一页</button></div>'
      : "")
  );
}
function cyclePriceNote() {
  return '<p class="cycle-basis">历史 API 等值按当前筛选中可归属的 Token 估算。计价覆盖率以这些 Token 为分母，缺价及同期归属待定的记录单列。混合订阅先加总各档未舍入的金额，再取到美分。</p>';
}
function detail(rows, id) {
  const c = cycleMap.get(id);
  if (!c) return "";
  const rs = rows.filter((r) => r[$("bucket").value] === id);
  const sg = (c.segments || []).map((s) => [
    esc(s.plan || "未知"),
    esc(dt(s.first_seen ?? s.start_at)),
    esc(dt(s.last_seen ?? s.end_at)),
    esc(s.first_used ?? s.min_used ?? "—") +
      " → " +
      esc(s.last_used ?? s.max_used ?? "—"),
  ]);
  const after = totals(rs.filter((r) => r["after_" + c.bucket])).t;
  return panel(
    "周期明细",
    '<p class="notes">' +
      esc(dt(c.start_at)) +
      " 至 " +
      esc(dt(c.reset_at)) +
      " · " +
      esc(c.window_minutes) +
      " 分钟 · " +
      esc(c.limit_id) +
      '</p><p class="hint">' +
      esc(c.reason) +
      "</p>" +
      (c.exhausted_at != null && rs.length
        ? '<p class="notes">首见 100% · ' +
          esc(dt(c.exhausted_at)) +
          "（上海）。当前筛选中截至该读数 " +
          num(totals(rs).t - after) +
          " Token，随后同窗观测 " +
          num(after) +
          " Token。</p>"
        : "") +
      (sg.length
        ? table(["订阅", "首次观测", "最后观测", "额度读数 %"], sg)
        : "") +
      table(
        ["模型", "订阅", "筛选后 Token", "API 等值估算（USD）"],
        [...splitBy(rs, "model")].flatMap(([model, v]) =>
          [...splitBy(v, "plan")].map(([plan, vv]) => [
            esc(model),
            esc(plan),
            num(totals(vv).t),
            costCell(vv, totals(vv)),
          ]),
        ),
      ) +
      '<button class="smallbtn" id="closeDetail">收起明细</button>',
    tr(c.completeness),
  );
}
function overview(rows) {
  const picked = cycleMap.get($("windowId").value);
  const recentComplete = !picked || isComplete(picked);
  return (
    cards(rows) +
    panel(
      recentComplete ? "最近完整周期" : "选中额度窗口",
      '<div class="cycle-list-links"><a href="#complete">查看完整周期列表 →</a></div>' +
        windowTable(rows, true, recentComplete) +
        cyclePriceNote(),
      tr($("bucket").value),
    ) +
    '<div class="grid">' +
    panel(
      "每日 Token 用量",
      '<canvas class="chart" id="trend" role="img" aria-label="每日非缓存输入、缓存和输出堆叠图，灰色底纹表示此筛选下无观测"></canvas><div class="legend"><span><i style="background:#287463"></i>非缓存输入</span><span><i style="background:#a1c6ae"></i>缓存输入</span><span><i style="background:#b6ab58"></i>输出</span><span><i style="background:#e9ebed"></i>无观测日</span></div>',
      "每日 · 上海时间",
    ).replace(
      "每日 · 上海时间",
      '<span id="chartReadout">每日 · 上海时间</span>',
    ) +
    panel("模型分布", models(rows), "按 Token 排序") +
    "</div>"
  );
}
function cycleView(rows) {
  return (
    (chosen != null ? detail(rows, chosen) : "") +
    panel(
      ["complete", "drained"].includes($("scope").value)
        ? "完整额度周期"
        : "额度窗口",
      windowTable(rows) + cyclePriceNote(),
      tr($("bucket").value) +
        " · 当前筛选 " +
        num(cycleRows(rows).list.length) +
        " 管",
    ) +
    panel(
      "订阅变化核对",
      table(
        ["变更观测时间", "窗口", "档位变化", "判断", "判定依据"],
        data.transitions
          .filter(
            (t) =>
              t.bucket === $("bucket").value &&
              ($("plan").value === "*" ||
                [$("plan").value].some(
                  (p) => p === t.lower_plan || p === t.higher_plan,
                )),
          )
          .map((t) => [
            esc(dt(t.ts)),
            esc(tr(t.bucket)),
            esc(t.lower_plan || "未知") + " → " + esc(t.higher_plan || "未知"),
            pill(t.decision),
            esc(t.reason) + evidence(t.evidence),
          ]),
      ),
      "档位切换保留原始分段",
    )
  );
}
function evidence(obj) {
  if (!obj || !Object.keys(obj).length) return "";
  const names = {
    previous_last: "旧档最后观测",
    next_first: "新档首次观测",
    previous_used: "旧档末次用量 %",
    previous_max: "旧档最高用量 %",
    next_used: "新档首次用量 %",
    previous_reset: "旧档重置锚点",
    next_reset: "新档重置锚点",
    previous_raw_reset: "旧档原始到期",
    next_raw_reset: "新档原始到期",
    window_minutes: "窗口分钟",
    shared_sessions: "跨越变动的线程",
    shared_creator: "共同创建者数",
    sample_gap_seconds: "间隔秒数",
    identity_basis: "账号判断依据",
    gap_requests: "间隔内计量记录",
    gap_tokens: "间隔内 Token",
    gap_unknown_plan_requests: "间隔内未知档位记录",
    gap_unknown_plan_tokens: "间隔内未知档位 Token",
    gap_proxy_rejections: "间隔内代理拒额",
    gap_proxy_switches: "间隔内切号",
    gap_client_limit_errors: "间隔内客户端额度错误",
    prior_other_active_meters: "其他活跃额度桶",
  };
  const stamps = new Set([
    "previous_last",
    "next_first",
    "previous_reset",
    "next_reset",
    "previous_raw_reset",
    "next_raw_reset",
  ]);
  return (
    '<details><summary>查看读数</summary><p class="notes">' +
    Object.entries(obj)
      .map(
        ([k, v]) =>
          esc(names[k] || k) +
          " · " +
          esc(
            stamps.has(k)
              ? preciseTime(v)
              : Array.isArray(v) && !v.length
                ? "无"
                : typeof v === "object"
                  ? JSON.stringify(v)
                  : v,
          ),
      )
      .join("<br>") +
    "</p></details>"
  );
}
function auditView() {
  const s = data.speed;
  return (
    panel(
      "来源与去重",
      table(
        ["保留来源", "计量记录", "去重后 Token"],
        data.sources.map((r) => [esc(r.source), num(r.n), num(r.t)]),
      ) +
        '<p class="hint">历史测速报表共 ' +
        num(s.report_rows) +
        " 条。按秒、模型和输出多重集，与代理备份及最终账本严格对齐 " +
        num(s.matched_cc_or_events) +
        " 条。独立放宽至前后 180 秒后，与账本一对一近似匹配 " +
        num(s.near_native) +
        " 条。报表没有请求编号，用于交叉核对。</p>",
    ) +
    panel(
      "ChatGPT 目录覆盖",
      '<p class="notes">两个桌面目录去重后共有 <b>' +
        num(data.chat.count) +
        "</b> 个标记为 ChatGPT 的条目，最早创建于 " +
        esc(dt(data.chat.earliest)) +
        "。其中 " +
        num(data.chat.linked_by_id) +
        " 个可按原始线程编号关联到 Token 账本。目录可能同步自云端，无法据此推算本机网页对话的用量。</p>",
    ) +
    panel(
      "恢复与复核指标",
      table(
        ["指标", "数值"],
        data.checks.map((x) => [esc(x[0]), esc(x[1])]),
      ),
    ) +
    panel(
      "旧代理日桶对账",
      table(
        ["日期", "模型", "旧桶 Token", "同时段账本", "判定", "日桶超出账本"],
        (data.bucket_checks || []).map((r) => [
          esc(r.day),
          esc(r.model),
          num(r.total),
          num(r.ledger_tokens),
          esc(
            {
              "restored-day": "无重叠，按日补回",
              "identical-aggregate": "各项一致，排除重复",
              "partial-overlap": "部分重叠，单列",
            }[r.status] || r.status,
          ),
          num(r.excess_tokens),
        ]),
      ),
    ) +
    panel(
      "账号、网络与日志缺口",
      '<label class="selector">事件分类<select id="auditKind" class="detail-select">' +
        ["all", ...new Set(data.findings.map((f) => f.kind))]
          .map(
            (k) =>
              '<option value="' +
              esc(k) +
              '" ' +
              (k === auditKind ? "selected" : "") +
              ">" +
              esc(k === "all" ? "全部" : kinds[k] || k) +
              "</option>",
          )
          .join("") +
        "</select></label>" +
        table(
          ["首次观测（上海）", "最后观测", "分类", "观测数", "证据"],
          data.findings
            .filter((f) => auditKind === "all" || f.kind === auditKind)
            .map((f) => [
              esc(dt(f.ts)),
              esc(dt(f.end_ts)),
              esc(kinds[f.kind] || f.kind),
              num(f.n),
              esc(f.detail),
            ]),
        ),
    ) +
    panel(
      "覆盖边界",
      '<ul class="notes">' +
        data.coverage.map((x) => "<li>" + esc(x) + "</li>").join("") +
        "</ul>",
    )
  );
}
function pricingView() {
  const ref = data.reference;
  const unit = (v, metric) =>
    v == null ? "—" : metric === "usd" ? money.format(v) : num(Math.round(v));
  const cmpFilter = (r) =>
    ($("plan").value === "*" || r.plan === $("plan").value) &&
    ($("model").value === "*" ||
      (r.models.length === 1 && r.models[0] === $("model").value)) &&
    r.minutes === cycleMap.get(String(r.cycle_id))?.window_minutes &&
    cycleMap.get(String(r.cycle_id))?.bucket === $("bucket").value &&
    eligible(cycleMap.get(String(r.cycle_id)));
  const actual = data.matches.filter(cmpFilter),
    near = data.context.filter(cmpFilter);
  const pair = (r) => [
    esc(r.plan) + "<br>" + esc(dt(r.start_ts)) + " — " + esc(dt(r.end_ts)),
    safeLink(r.url, r.title) +
      "<br>" +
      esc(r.peer_start) +
      " — " +
      esc(r.peer_end) +
      " UTC",
    esc(
      {
        usd: "USD · 历史标准含溢价",
        tokens: "Token",
        tokens_per_pct: "Token / 百分点",
      }[r.metric],
    ),
    unit(r.local, r.metric),
    r.peer != null
      ? unit(r.peer, r.metric)
      : unit(r.peer_low, r.metric) + " – " + unit(r.peer_high, r.metric),
    r.strict ? esc(r.ratio.toFixed(2) + " ×") : esc(r.reason),
  ];
  const latest = new Map(ref.prices.map((x) => [x.model, x]));
  const prices = ref.prices.filter(
    (r) =>
      ($("model").value === "*" || r.model === $("model").value) &&
      ($("basis").value !== "snapshot" || latest.get(r.model) === r),
  );
  const premium = $("pricingMode").value === "premium";
  const rate = (n, f, r) =>
    n == null
      ? "—"
      : premium && r.threshold != null
        ? esc(n) + " / " + esc(Number((n * f).toFixed(5)))
        : esc(n);
  return (
    panel(
      "API 单价",
      '<p class="notes">' +
        esc(ref.notes[0]) +
        (premium
          ? " 下表双值依次为基础价与长上下文价。"
          : " 下表使用统一基础价。") +
        "</p>" +
        table(
          ["模型", "生效日 (UTC)", "输入", "缓存读取", "输出", "来源"],
          prices.map((r) => [
            esc(r.model),
            esc(r.from),
            rate(r.input, 2, r),
            rate(r.cached, 2, r),
            rate(r.output, 1.5, r),
            r.sources
              .filter((x, i, all) => all.indexOf(x) === i)
              .map((url, i) =>
                safeLink(
                  url,
                  i === 0 ? "价目" : url === r.source ? "模型卡" : "公告",
                ),
              )
              .join(" · "),
          ]),
        ) +
        '<ul class="notes">' +
        ref.notes
          .slice(1)
          .map((x) => "<li>" + esc(x) + "</li>")
          .join("") +
        "</ul>",
      "USD / 百万 Token",
    ) +
    panel(
      "同期社区对照",
      actual.length
        ? table(
            ["本地周期", "社区样本", "单位", "本机", "社区", "本机 / 社区"],
            actual.map(pair),
          )
        : '<p class="hint">此筛选下没有日期、档位、额度政策及计量口径均可核实的匹配。</p>',
    ) +
    panel(
      "邻近样本与可比性",
      table(
        [
          "本地周期",
          "社区样本",
          "单位",
          "本机观测",
          "社区观测",
          "影响比较的因素",
        ],
        near.map(pair),
      ),
      "显示同档同窗口的两侧观测",
    ) +
    panel(
      "社区实测样本",
      table(
        ["实测", "订阅与时期", "单位 / 实测值", "样本条件"],
        ref.community.map((r) => [
          safeLink(r.url, r.title || r.label),
          esc(r.plan) + "<br>" + esc(r.start) + " — " + esc(r.end),
          esc(r.metric) + " · " + esc(r.value),
          esc(r.note || r.method),
        ]),
      ),
    ) +
    panel(
      "公开政策记录",
      table(
        ["生效或观测日期", "政策", "依据"],
        ref.policies.map((r) => [
          esc(field(r, "start", "from", "date", "effective")),
          esc(field(r, "title", "label", "name")) +
            "<br>" +
            esc(field(r, "note", "description", "summary") || ""),
          safeLink(r.url || r.source, "查看原文"),
        ]),
      ),
    )
  );
}
function render() {
  if (!data) return;
  if (chartObserver) chartObserver.disconnect();
  document.querySelectorAll("nav button").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === active);
    b.setAttribute("aria-current", b.dataset.tab === active ? "page" : "false");
  });
  $("kicker").textContent = tabs[active][0];
  $("title").textContent = tabs[active][1];
  $("filters").hidden = active === "audit";
  $("filters").style.display = active === "audit" ? "none" : "";
  const rows = selectedRows();
  $("view").innerHTML =
    active === "overview"
      ? overview(rows)
      : active === "cycles"
        ? cycleView(rows)
        : active === "audit"
          ? auditView()
          : pricingView();
  if (active === "overview") timeline(rows);
  if ($("auditKind"))
    $("auditKind").onchange = () => {
      auditKind = $("auditKind").value;
      render();
    };
  for (const el of document.querySelectorAll("[data-cycle]"))
    el.onclick = () => {
      chosen = el.dataset.cycle;
      active = "cycles";
      location.hash = "cycles";
      render();
      window.scrollTo(0, 0);
    };
  if ($("closeDetail"))
    $("closeDetail").onclick = () => {
      chosen = null;
      render();
    };
  if ($("prev"))
    $("prev").onclick = () => {
      page = Math.max(0, page - 1);
      render();
    };
  if ($("next"))
    $("next").onclick = () => {
      page = Math.min(
        Math.ceil(cycleRows(rows).list.length / 14) - 1,
        page + 1,
      );
      render();
    };
}
async function load() {
  let latest = $("snapshot").value === "latest";
  let resp = await fetch(latest ? "/latest.json" : "/data.json", {
    cache: "no-store",
  });
  if (latest && resp.status === 404) {
    resp = await fetch("/data.json", { cache: "no-store" });
    $("status").textContent =
      "当前显示启动快照。点击「更新至现在」可创建独立增量快照。";
  }
  if (!resp.ok) throw Error("审计快照尚未就绪");
  data = await resp.json();
  cycleMap = new Map(data.cycles.map((c) => [c.id, c]));
  select("model", [...new Set(data.rows.map((r) => r.model))]);
  select("plan", [...new Set(data.rows.map((r) => r.plan))]);
  windowOptions();
  $("dates").textContent = "统计截止 " + preciseTime(data.cutoff) + "（上海）";
  $("dates").title = new Date(data.cutoff * 1000).toISOString();
  $("footdate").textContent = "快照 " + dt(data.cutoff) + " · 本机回环访问";
  route();
}
async function refresh() {
  const btn = $("refresh"),
    latest = $("snapshot").value === "latest";
  btn.disabled = true;
  $("snapshot").disabled = true;
  $("status").textContent = latest
    ? "正在生成截至现在的增量快照。"
    : "正在增量复核，保留本次历史截止点。";
  try {
    const res = await fetch(latest ? "/api/refresh-latest" : "/api/refresh", {
      method: "POST",
      headers: { "X-Usage-Audit": "refresh" },
    });
    if (!res.ok) throw Error("更新启动失败");
    while (true) {
      await new Promise((r) => setTimeout(r, 1500));
      const s = await (
        await fetch("/api/status", { cache: "no-store" })
      ).json();
      if (s.state === "running") continue;
      if (s.state !== "done") throw Error(s.message || "更新失败");
      break;
    }
    await load();
    $("status").textContent = "增量复核完成，已载入最新快照。";
  } catch (e) {
    $("status").textContent = e.message;
  } finally {
    btn.disabled = false;
    $("snapshot").disabled = false;
  }
}
document.querySelectorAll("nav button").forEach(
  (b) =>
    (b.onclick = () => {
      location.hash = b.dataset.tab;
    }),
);
function route() {
  if (!data) return;
  const hash = location.hash.slice(1),
    match = hash.match(/^cycle\/(\d+)$/);
  if (hash === "complete") {
    active = "cycles";
    chosen = null;
    $("windowId").value = "*";
    $("scope").value = "complete";
    windowOptions();
  } else if (match && cycleMap.has(match[1])) {
    active = "cycles";
    chosen = match[1];
    $("bucket").value = cycleMap.get(chosen).bucket;
    windowOptions();
    $("windowId").value = chosen;
  } else {
    active = tabs[hash] ? hash : "overview";
  }
  page = 0;
  render();
}
window.addEventListener("hashchange", route);
for (const id of Object.keys(defaults))
  $(id).onchange = () => {
    page = 0;
    chosen = null;
    if (id === "bucket" || id === "scope") windowOptions();
    render();
  };
$("clear").onclick = () => {
  for (const [id, v] of Object.entries(defaults)) $(id).value = v;
  windowOptions();
  page = 0;
  chosen = null;
  render();
};
$("snapshot").onchange = () => {
  $("status").textContent = "";
  $("refresh").textContent =
    $("snapshot").value === "latest" ? "↻ 更新至现在" : "↻ 增量复核";
  page = 0;
  chosen = null;
  load().catch((e) => {
    $("status").textContent = e.message;
  });
};
$("refresh").onclick = refresh;
load().catch((e) => {
  $("status").textContent = e.message;
});
