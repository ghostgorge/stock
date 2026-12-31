// 连到已经打开的软件窗口逐页点击。用法：node check_ui.js empty|demo|real
const { chromium } = require("playwright-core");
const mode = process.argv[2];
const PAGES = ["今日看板", "选股", "热点概念", "政策与公告", "自选与持仓", "回测", "推演复盘", "跟踪账本", "学习中心", "设置"];
const fail = (x) => { console.log("失败：" + x); process.exit(1); };
setTimeout(() => fail("超过 3 分钟"), 180e3);

(async () => {
  let b;
  for (let i = 0; !b; i++) {
    try { b = await chromium.connectOverCDP("http://127.0.0.1:9333"); } catch (e) { if (i > 60) fail("窗口没有打开：" + e.message); await new Promise((r) => setTimeout(r, 1000)); }
  }
  let p;
  for (let i = 0; !p; i++) {  // 窗口先出现，网页稍后才建好
    p = b.contexts().flatMap((c) => c.pages()).find((x) => x.url().startsWith("http://127.0.0.1"));
    if (!p) { if (i > 80) fail("窗口里没有软件页面"); await new Promise((r) => setTimeout(r, 500)); }
  }
  p.setDefaultTimeout(40e3);
  const bad = [];
  p.on("pageerror", (e) => bad.push(e.message));
  await p.waitForSelector(".welcome form, nav.side");
  if (await p.$(".welcome form")) {
    if (!(await p.innerText(".welcome")).includes("不构成任何投资建议")) fail("向导里没有免责声明");
    if (!(await p.isDisabled(".welcome .main-btn"))) fail("没有勾选也能开始");
    await p.waitForTimeout(5000);  // 等后台把状态读完，像真人一样过一会儿才填
    await p.click(".welcome .check input");
    if (process.argv[3]) await p.fill("#w-dir", process.argv[3]);  // 换一个位置放数据
    await p.click(mode === "real" ? ".welcome .main-btn" : '.welcome button[name="later"]');
  } else if (mode !== "real") fail("首次打开没有出现向导");
  await p.waitForSelector("nav.side");
  if (!(await p.innerText("nav.side .foot")).includes("不构成投资建议")) fail("侧栏没有免责声明");
  for (const name of PAGES) {
    await p.click(`nav.side button:text-is("${name}")`);
    await p.waitForFunction(() => !document.querySelector(".scroll .spin") && document.querySelector(".scroll h1")?.innerText);
    const n = (await p.innerText(".scroll")).length;
    const err = await p.$$eval(".note.bad, .toast", (x) => x.map((e) => e.innerText).join("；"));
    console.log(name, n, "字", err);
    if (err && !(mode === "empty" && err.includes("还没有数据"))) fail(name + "：" + err);
  }
  if (mode === "empty") {
    await p.click('nav.side button:text-is("今日看板")');
    await p.waitForSelector(".steps .main-btn");
    if (process.argv[3]) {
      await p.click('nav.side button:text-is("设置")');
      await p.waitForFunction((x) => document.querySelector(".scroll").innerText.includes(x), process.argv[3]);
      console.log("数据位置已换到", process.argv[3]);
    }
  } else {
    await p.click('nav.side button:text-is("选股")');
    await p.click(".scroll table .stock");
    await p.waitForFunction(() => document.querySelectorAll(".scroll canvas").length >= 3);
    console.log("个股诊断", await p.innerText(".scroll h1"));
    if (mode === "demo") {  // 记一笔早就到期的持仓，之后由命令行检查有没有弹出通知
      await p.click('nav.side button:text-is("自选与持仓")');
      await p.click('text=记一笔持仓');
      const f = p.locator("form.form").first();
      await f.locator('input[type="text"]').first().fill("600003");
      await f.locator('input[type="number"]').nth(0).fill("1000");
      await f.locator('input[type="number"]').nth(1).fill("10");
      await f.locator('input[type="date"]').fill("2020-01-02");
      await f.locator("button.main-btn").click();
      await p.waitForSelector(".tag.bad:text-is('卖出')");
      console.log("持仓", (await p.innerText(".scroll table tbody tr")).replace(/\s+/g, " "));
    }
  }
  if (bad.length) fail(bad.join("；"));
  console.log(mode, "窗口检查通过");
  process.exit(0);
})().catch((e) => fail(e.message));
