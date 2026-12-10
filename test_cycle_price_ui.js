// Exercise the list renderer with synthetic snapshot rows, without opening a browser.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "site/public/app.js"), "utf8");
function listFixture() {
  const controls = Object.fromEntries(
    Object.entries({
      plan: "*",
      model: "*",
      bucket: "primary",
      basis: "historical",
      pricingMode: "base",
      windowId: "*",
      scope: "complete",
    }).map(([id, value]) => [id, { value }]),
  );
  const document = {
    getElementById(id) {
      return (controls[id] ??= {});
    },
    querySelectorAll() {
      return [];
    },
  };
  const ctx = vm.createContext({
    document,
    window: { addEventListener() {} },
    fetch: () => new Promise(() => {}),
  });
  vm.runInContext(source, ctx);
  const cycle = {
    id: "1",
    bucket: "primary",
    plans: "prolite+promax",
    first_seen: 1,
    reset_at: 10,
    exhausted_at: 8,
    completeness: "complete",
    segments: [{ plan: "prolite" }, { plan: "promax" }],
    unassigned: [],
  };
  const row = {
    n: 1,
    t: 100,
    i: 100,
    c: 0,
    o: 0,
    r: 0,
    primary: "1",
    model: "listed",
    after_primary: false,
    recovered: 0,
  };
  ctx.fixture = {
    cycles: [cycle, { ...cycle, id: "2", segments: [], plans: "unknown" }],
    rows: [
      {
        ...row,
        plan: "prolite",
        cost: [
          [1.428, 1.428, 100],
          [1, 1, 100],
          [2, 2, 100],
          [1, 1, 100],
        ],
      },
      {
        ...row,
        plan: "promax",
        recovered: 100,
        recoverySources: { "archive-response": 100 },
        cost: [
          [2.506, 2.506, 100],
          [2, 2, 100],
          [4, 5, 100],
          [2, 2, 100],
        ],
      },
      {
        ...row,
        plan: "promax",
        model: "unlisted",
        cost: Array(4).fill([null, null, 0]),
      },
    ],
  };
  vm.runInContext(
    "data=fixture; cycleMap=new Map(data.cycles.map(c=>[c.id,c]));",
    ctx,
  );
  return {
    controls,
    render: () => vm.runInContext("windowTable(selectedRows())", ctx),
  };
}

test("the complete list prices the selected records and shows mixed tiers before rounding", () => {
  const { controls, render } = listFixture();
  const base = render();
  assert.match(base, /API 等值估算（USD）/);
  assert.match(base, /class="cycle-amount">\$3\.00</);
  assert.match(base, /已估小计/);
  assert.match(base, /定价 66\.67%/);
  assert.match(base, /含归档恢复 100 Token/);
  assert.match(base, /未估价 100 Token · unlisted/);
  assert.match(base, /class="cycle-amount">未知</);
  controls.pricingMode.value = "premium";
  const premium = render();
  assert.match(premium, /class="cycle-amount">\$3\.93</);
  assert.match(premium, /\$1\.4280/);
  assert.match(premium, /\$2\.5060/);
  assert.match(premium, /Standard 基础 \$3\.00/);
  controls.basis.value = "snapshot";
  assert.match(render(), /\$6\.00 – \$7\.00/);
  controls.plan.value = "prolite";
  assert.match(render(), /class="cycle-amount">\$2\.00</);
});

test("a model without a price has an unknown estimate instead of a dollar zero", () => {
  const { controls, render } = listFixture();
  controls.model.value = "unlisted";
  const result = render();
  assert.match(result, /class="cycle-amount">未估价</);
  assert.doesNotMatch(result, /\$0\.00/);
});
