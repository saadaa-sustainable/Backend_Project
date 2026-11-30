/**
 * Consolidated Report -- Google Sheets version.
 *
 * Builds the same day-by-day report as the tracker's Consolidated Report
 * tab, inside a Google Sheet, from the same backend endpoint.
 *
 * INSTALL
 *   1. Open a Google Sheet. Extensions -> Apps Script.
 *   2. Delete what is there, paste this whole file, Save.
 *   3. Reload the Sheet. A "Report" menu appears. Report -> Refresh report.
 *      The first run asks for permission to fetch from the backend.
 *   4. Optional: Report -> Refresh every hour.
 *
 * CAMPAIGNS live on the "Campaigns" tab the first run creates: one row
 * per period, with a name and its first and last day. Each campaign gets
 * its own report, charts and tote tabs, and a "Comparison" tab sets their
 * totals side by side. Clear every row there to go back to one report
 * for the last few days.
 *
 * SETTINGS live on the "Settings" tab the first run creates: how many
 * days, the end date (blank = yesterday, the last complete day), and the
 * P&L assumptions. Change a value, then Report -> Refresh report.
 */

var API = "https://backend-project-mlk9.onrender.com";
var TZ = "Asia/Kolkata";
var REPORT = "Consolidated Report";
var SETTINGS = "Settings";
var DATA = "Report data";      // feeds the charts; hidden
var CHARTS = "Charts";           // the line plots
var TOTE = "Tote Offer";         // orders that took the free tote bag
var CAMPAIGNS = "Campaigns";     // named periods, one row each
var COMPARE = "Comparison";      // the campaigns' totals side by side

// The periods asked for. Edit them on the Campaigns tab, not here.
var DEFAULT_CAMPAIGNS = [
  ["Dhanteras Campaign", "2026-10-30", "2026-11-06"],
  ["27-29 Nov", "2026-11-27", "2026-11-29"]
];

// The Live P&L tab's defaults. Rates are fractions: 0.28 is 28%.
var DEFAULTS = [
  ["Days", 3, "How many days to report (ending on the date below)"],
  ["Ending", "", "Last day, as YYYY-MM-DD. Blank = yesterday"],
  ["From", "", "First day, as YYYY-MM-DD. If set, it replaces Days (e.g. 2026-10-30)"],
  ["Tote offer from", "2026-11-19", "First day the tote offer was live, as YYYY-MM-DD"],
  ["Tote offer to", "2026-11-20", "Last day the tote offer was live. Blank both for the campaigns' span"],
  ["COGS rate", 0.28, "Share of realisable sales"],
  ["Logistics per order", 120, "Rupees"],
  ["Payment fee rate", 0.01, "Share of realisable sales"],
  ["GST on ad spend", 0.18, "Share of ad spend"],
  ["Exchange rate", 0.01, "Share of orders exchanged"],
  ["Cost per exchange", 200, "Rupees"],
  ["Silver coin cost", 500, "Rupees per coin"],
  ["Further cancellation rate", 0, "Share of sales"],
  ["RTO rate", 0, "Share of sales"],
  ["Incremental returns rate", 0, "Share of sales"]
];

var COLOURS = {
  sales: "#0f8a4d", traffic: "#7447c9", cust: "#0b7c8c", spend: "#1f5fd0", pnl: "#b26a00"
};

function onOpen() {
  SpreadsheetApp.getUi().createMenu("Report")
    .addItem("Refresh report", "refreshReport")
    // Present only when the separate offer-analysis file has been added.
    .addItem("Build offer analysis", "buildOfferAnalysis")
    .addItem("Refresh every hour", "installHourlyTrigger")
    .addItem("Stop hourly refresh", "removeHourlyTrigger")
    .addToUi();
}

function installHourlyTrigger() {
  removeHourlyTrigger();
  ScriptApp.newTrigger("refreshReport").timeBased().everyHours(1).create();
  SpreadsheetApp.getActive().toast("The report will refresh every hour.");
}

function removeHourlyTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === "refreshReport") ScriptApp.deleteTrigger(t);
  });
}

/* ------------------------------ settings ------------------------------ */

function readSettings_(ss) {
  var sh = ss.getSheetByName(SETTINGS);
  if (!sh) {
    sh = ss.insertSheet(SETTINGS);
    sh.getRange(1, 1, 1, 3).setValues([["Setting", "Value", "Note"]]).setFontWeight("bold");
    sh.getRange(2, 1, DEFAULTS.length, 3).setValues(DEFAULTS);
    sh.setColumnWidth(1, 200); sh.setColumnWidth(3, 340);
    sh.getRange(3, 2, 4, 1).setNumberFormat("@");    // the date cells stay text
  }
  var have = sh.getRange(1, 1, Math.max(1, sh.getLastRow()), 1).getValues().map(function (r) { return String(r[0]); });
  DEFAULTS.forEach(function (d) {
    if (have.indexOf(d[0]) < 0) {
      sh.appendRow(d);
      if (/^(From|Ending|Tote offer)/.test(d[0])) {
        sh.getRange(sh.getLastRow(), 2).setNumberFormat("@").setValue(d[1]);
      }
    }
  });
  var out = {};
  DEFAULTS.forEach(function (d) { out[d[0]] = d[1]; });
  sh.getRange(2, 1, Math.max(1, sh.getLastRow() - 1), 2).getValues().forEach(function (r) {
    if (r[0] !== "" && r[1] !== "") out[String(r[0])] = r[1];
  });
  return out;
}

function ymd_(d) { return Utilities.formatDate(d, TZ, "yyyy-MM-dd"); }

function addDays_(day, n) {
  var p = day.split("-");
  var d = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2] + n, 12));
  return Utilities.formatDate(d, "UTC", "yyyy-MM-dd");
}

function label_(day) {
  var p = day.split("-");
  return Utilities.formatDate(new Date(Date.UTC(+p[0], +p[1] - 1, +p[2], 12)), "UTC", "EEE d MMM");
}

/* --------------------------------- data -------------------------------- */

function div_(a, b) { return b ? a / b : null; }

// The Live P&L tab's model.
function pnl_(t, s) {
  var sales = t.shopify_total_sales != null ? t.shopify_total_sales : (t.pnl_sales || 0);
  var orders = t.pnl_orders || 0;
  var coinQty = t.silver_coin_qty != null ? t.silver_coin_qty : (t.silver_coin_orders || 0);
  var adSpend = t.spend || 0;
  var after = sales - (t.pnl_refunds || 0);
  var allowances = after * (Number(s["Further cancellation rate"]) + Number(s["RTO rate"]) +
                            Number(s["Incremental returns rate"]));
  var net = after - allowances;
  var gst = Number(s["GST on ad spend"]);
  var p = {
    sales: sales, allowances: allowances, net: net,
    cogs: net * Number(s["COGS rate"]),
    logistics: orders * Number(s["Logistics per order"]),
    pgFees: net * Number(s["Payment fee rate"]),
    adSpend: adSpend, adGst: adSpend * gst,
    exchange: orders * Number(s["Exchange rate"]) * Number(s["Cost per exchange"]),
    coins: coinQty * Number(s["Silver coin cost"])
  };
  p.cm = net - (p.cogs + p.logistics + p.pgFees + p.adSpend + p.adGst + p.exchange + p.coins);
  p.cmPct = div_(p.cm, net);
  p.cmPerOrder = div_(p.cm, orders);
  var preAd = p.cm + p.adSpend + p.adGst;
  p.beRoas = preAd > 0 ? sales * (1 + gst) / preAd : null;
  return p;
}

// kind: inr | num | pct | pct2 | x | dec.  neg: shown as a deduction.
var SECTIONS = [
  { title: "SALES", colour: "sales", rows: [
    ["Gross sales", "inr", function (t) { return t.shopify_gross_sales; }],
    ["Discounts", "inr", function (t) { return t.shopify_discounts; }],
    ["Sales reversals", "inr", function (t) { return t.shopify_returns; }],
    ["Net sales", "inr", function (t) { return t.ql_net_sales; }],
    ["Taxes", "inr", function (t) { return t.shopify_taxes; }],
    ["Total sales", "inr", function (t) { return t.shopify_total_sales; }, true]
  ] },
  { title: "ORDERS AND QUANTITY", colour: "sales", rows: [
    ["Orders", "num", function (t) { return t.orders; }, true],
    ["Quantity ordered", "num", function (t) { return t.pnl_qty; }],
    ["Units per order", "dec", function (t) { return div_(t.pnl_qty, t.pnl_orders); }],
    ["AOV", "inr", function (t) { return div_(t.shopify_total_sales, t.orders); }, true],
    ["Cancelled orders", "num", function (t) { return t.pnl_cancelled_orders; }],
    ["Cancellation rate", "pct", function (t) { return div_(t.pnl_cancelled_orders, t.pnl_orders); }]
  ] },
  { title: "TRAFFIC AND CONVERSION", colour: "traffic", rows: [
    ["Sessions", "num", function (t) { return t.sessions; }],
    ["Paid share of sessions", "pct", function (t) { return div_(t.sessions_paid, t.sessions); }],
    ["Conversion rate", "pct2", function (t) { return div_(t.orders, t.sessions); }, true],
    ["Sales per session", "inr", function (t) { return div_(t.shopify_total_sales, t.sessions); }]
  ] },
  { title: "NEW VS REPEAT CUSTOMERS", colour: "cust", rows: [
    ["New customer orders", "num", function (t) { return t.new_customers; }],
    ["Repeat customer orders", "num", function (t) { return Math.max(0, (t.orders || 0) - (t.new_customers || 0)); }],
    ["New customer %", "pct", function (t) { return div_(t.new_customers, t.orders); }, true],
    ["New customer sales", "inr", function (t) { return t.new_customer_revenue; }],
    ["Repeat customer sales", "inr", function (t) { return Math.max(0, (t.revenue_attributed || 0) - (t.new_customer_revenue || 0)); }]
  ] },
  { title: "AD SPEND", colour: "spend", rows: [
    ["Meta", "inr", function (t) { return t.meta_spend; }],
    ["Google", "inr", function (t) { return t.google_spend; }],
    ["Kwikchat", "inr", function (t) { return t.kwikchat_spend; }],
    ["Total ad spend", "inr", function (t) { return t.spend; }, true],
    ["Ad spend / order", "inr", function (t) { return div_(t.spend, t.orders); }, true],
    ["Cost per new customer", "inr", function (t) { return div_(t.spend, t.new_customers); }],
    ["Cost per session", "dec", function (t) { return div_(t.spend, t.sessions); }]
  ] },
  { title: "EFFICIENCY", colour: "spend", rows: [
    ["ROAS  (total sales / ad spend)", "x", function (t) { return div_(t.shopify_total_sales, t.spend); }, true],
    ["AMER  (new-customer sales / ad spend)", "x", function (t) { return div_(t.new_customer_revenue, t.spend); }, true],
    ["Break-even ROAS  (modelled)", "x", function (t, p) { return p.beRoas; }]
  ] },
  { title: "P&L  (modelled below Total sales)", colour: "pnl", rows: [
    ["Total sales", "inr", function (t, p) { return p.sales; }],
    ["Allowances", "inr", function (t, p) { return -p.allowances; }],
    ["Realisable sales", "inr", function (t, p) { return p.net; }],
    ["COGS", "inr", function (t, p) { return -p.cogs; }],
    ["Logistics", "inr", function (t, p) { return -p.logistics; }],
    ["Payment fees", "inr", function (t, p) { return -p.pgFees; }],
    ["Ad spend", "inr", function (t, p) { return -p.adSpend; }],
    ["GST on ad spend", "inr", function (t, p) { return -p.adGst; }],
    ["Exchanges", "inr", function (t, p) { return -p.exchange; }],
    ["Silver coin", "inr", function (t, p) { return -p.coins; }],
    ["Contribution margin", "inr", function (t, p) { return p.cm; }, true],
    ["Contribution margin %", "pct", function (t, p) { return p.cmPct; }, true],
    ["Contribution / order", "inr", function (t, p) { return p.cmPerOrder; }]
  ] }
];

var FORMATS = {
  inr: "₹#,##0;-₹#,##0", num: "#,##0", pct: "0.0%", pct2: "0.00%", x: '0.00"×"', dec: "0.00"
};

var DAY_RE = /^\d{4}-\d{2}-\d{2}$/;

// A cell that should hold a date, as YYYY-MM-DD or "". Sheets may hand a
// date back as a Date even from a text cell.
function dayOf_(raw) {
  var v = (raw instanceof Date) ? ymd_(raw) : String(raw || "").trim();
  return DAY_RE.test(v) ? v : "";
}

function daysBetween_(from, to) {
  var today = ymd_(new Date());
  if (to > today) to = today;                       // nothing has happened after today
  var days = [];
  for (var d = from; d <= to && days.length < 62; d = addDays_(d, 1)) days.push(d);
  return days;
}

// The single-report window, from the Settings tab.
function settingsDays_(settings) {
  var today = ymd_(new Date());
  var to = dayOf_(settings["Ending"]) || addDays_(today, -1);
  if (to > today) to = today;
  var from = dayOf_(settings["From"]);
  if (from && from <= to) return daysBetween_(from, to);
  var n = Math.max(1, Math.min(31, parseInt(settings["Days"], 10) || 3)), days = [];
  for (var i = n - 1; i >= 0; i--) days.push(addDays_(to, -i));
  return days;
}

// Named periods from the Campaigns tab: [{name, days}]. Empty when the
// tab has no usable row.
function readCampaigns_(ss) {
  var sh = ss.getSheetByName(CAMPAIGNS);
  if (!sh) {
    sh = ss.insertSheet(CAMPAIGNS);
    sh.getRange(1, 1, 1, 3).setValues([["Campaign", "From", "To"]]).setFontWeight("bold");
    sh.getRange(2, 1, DEFAULT_CAMPAIGNS.length, 3).setNumberFormat("@").setValues(DEFAULT_CAMPAIGNS);
    sh.getRange(2, 2, 50, 2).setNumberFormat("@");
    sh.setColumnWidth(1, 220);
    sh.getRange(1, 5).setValue("One row per period, dates as YYYY-MM-DD. Clear all rows for a single last-N-days report.")
      .setFontColor("#8b94a1");
  }
  var out = [];
  if (sh.getLastRow() < 2) return out;
  sh.getRange(2, 1, sh.getLastRow() - 1, 3).getValues().forEach(function (r) {
    var name = String(r[0] || "").replace(/[\[\]\*\/\\\?:]/g, " ").trim().slice(0, 60);
    var from = dayOf_(r[1]), to = dayOf_(r[2]);
    if (!name || !from || !to || from > to) return;
    var days = daysBetween_(from, to);
    if (days.length) out.push({ name: name, days: days });
  });
  return out;
}

function fetchRange_(days, settings) {
  // The window as one request, then each day: the Total column is the
  // server's figure for the whole period, not a sum made here.
  var base = API + "/admin/analytics/hourly-tracker?";
  var urls = [base + "from_day=" + days[0] + "&day=" + days[days.length - 1]]
    .concat(days.map(function (d) { return base + "day=" + d; }));
  var res = UrlFetchApp.fetchAll(urls.map(function (u) { return { url: u, muteHttpExceptions: true }; }));
  var parsed = res.map(function (r, i) {
    if (r.getResponseCode() !== 200) throw new Error("Backend answered " + r.getResponseCode() + " for " + urls[i]);
    return JSON.parse(r.getContentText()).today || {};
  });
  return {
    days: days.map(function (d, i) { return { day: d, t: parsed[i + 1], p: pnl_(parsed[i + 1], settings) }; }),
    total: { t: parsed[0], p: pnl_(parsed[0], settings) }
  };
}

/* -------------------------------- render ------------------------------- */

function refreshReport() {
  var ss = SpreadsheetApp.getActive();
  var settings = readSettings_(ss);
  var camps = readCampaigns_(ss);
  var named = camps.length > 0;
  if (!named) camps = [{ name: REPORT, days: settingsDays_(settings) }];

  var first = null;
  camps.forEach(function (c) {
    c.R = fetchRange_(c.days, settings);
    var sh = renderReport_(ss, c.R, named ? c.name : REPORT, named ? c.name : "Consolidated Report",
                           named ? c.name + " - charts" : CHARTS, named ? "data - " + c.name : DATA);
    first = first || sh;
  });
  if (named && camps.length > 1) renderComparison_(ss, camps);

  // One tote tab, from the first campaign's start to the last one's end:
  // the offer ran on its own dates, which need not sit inside a campaign.
  var starts = camps.map(function (c) { return c.days[0]; }).sort();
  var ends = camps.map(function (c) { return c.days[c.days.length - 1]; }).sort();
  // ...unless Settings names the offer's own dates, which it does by default.
  var tFrom = dayOf_(settings["Tote offer from"]), tTo = dayOf_(settings["Tote offer to"]);
  // A fixed comparison, when its code is present, replaces the live tote tab.
  if (typeof buildToteComparison === "function") buildToteComparison();
  else if (tFrom && tTo && tFrom <= tTo) renderTote_(ss, TOTE, "Tote Offer", tFrom, tTo);
  else renderTote_(ss, TOTE, "Tote Offer", starts[0], ends[ends.length - 1]);

  // The offer analysis ships as a separate block of code; rebuild its tab when present.
  if (typeof buildOfferAnalysis === "function") buildOfferAnalysis();

  ss.setActiveSheet(first);
  ss.toast("Refreshed: " + camps.map(function (c) {
    return c.name + " (" + c.days[0] + " to " + c.days[c.days.length - 1] + ")"; }).join(", ") + ".");
}

// One period: its report tab, its charts tab and the hidden data behind them.
function renderReport_(ss, R, reportName, title, chartsName, dataName) {
  var cols = R.days.length + 2;                       // measure + days + total

  var sh = ss.getSheetByName(reportName) || ss.insertSheet(reportName, 0);
  // A chart whose data tab was deleted throws "Sheet ... not found" on removal.
  try { sh.getCharts().forEach(function (c) { sh.removeChart(c); }); } catch (e) {}
  sh.clear();
  sh.getRange(1, 1, sh.getMaxRows(), sh.getMaxColumns()).breakApart();   // merges an earlier run left
  sh.setFrozenRows(0); sh.setFrozenColumns(0);
  sh.setHiddenGridlines(true);
  sh.setColumnWidth(1, 290);
  for (var c = 2; c <= cols; c++) sh.setColumnWidth(c, 130);

  // ---- title
  sh.getRange(1, 1).setValue(title).setFontSize(16).setFontWeight("bold");
  sh.getRange(2, 1).setValue(label_(R.days[0].day) + "  →  " + label_(R.days[R.days.length - 1].day) + "  ·  IST")
    .setFontColor("#5b6470");
  sh.getRange(3, 1).setValue("Refreshed " + Utilities.formatDate(new Date(), TZ, "d MMM yyyy, HH:mm") + " IST")
    .setFontColor("#8b94a1").setFontSize(9);

  // ---- KPI cards: a label row over a value row, six to a line
  var T = R.total.t, P = R.total.p;
  var kpis = [
    ["Total sales", T.shopify_total_sales, "inr", "sales"],
    ["Orders", T.orders, "num", "sales"],
    ["AOV", div_(T.shopify_total_sales, T.orders), "inr", "sales"],
    ["Quantity ordered", T.pnl_qty, "num", "sales"],
    ["Conversion rate", div_(T.orders, T.sessions), "pct2", "traffic"],
    ["New customer %", div_(T.new_customers, T.orders), "pct", "cust"],
    ["Ad spend", T.spend, "inr", "spend"],
    ["Ad spend / order", div_(T.spend, T.orders), "inr", "spend"],
    ["ROAS", div_(T.shopify_total_sales, T.spend), "x", "spend"],
    ["AMER", div_(T.new_customer_revenue, T.spend), "x", "spend"],
    ["Contribution margin", P.cm, "inr", "pnl"],
    ["Contribution margin %", P.cmPct, "pct", "pnl"]
  ];
  var kpiCols = 6, kpiTop = 5;
  for (var k = 0; k < kpiCols; k++) sh.setColumnWidth(cols + 2 + k, 150);
  kpis.forEach(function (kp, i) {
    var row = kpiTop + Math.floor(i / kpiCols) * 3, col = cols + 2 + (i % kpiCols);
    sh.getRange(row, col).setValue(kp[0].toUpperCase()).setFontSize(8).setFontColor("#ffffff")
      .setBackground(COLOURS[kp[3]]).setFontWeight("bold").setHorizontalAlignment("left");
    sh.getRange(row + 1, col).setValue(kp[1] == null ? "" : kp[1]).setNumberFormat(FORMATS[kp[2]])
      .setFontSize(15).setFontWeight("bold").setHorizontalAlignment("left")
      .setBackground(tint_(COLOURS[kp[3]], 0.10));
  });

  // ---- day-wise table
  var top = 5;
  var head = ["Measure"].concat(R.days.map(function (d) { return label_(d.day); }), ["Total"]);
  sh.getRange(top, 1, 1, cols).setValues([head]).setFontWeight("bold").setFontSize(9)
    .setFontColor("#5b6470").setBackground("#f6f7f9").setHorizontalAlignment("right");
  sh.getRange(top, 1).setHorizontalAlignment("left");
  var r = top + 1;
  SECTIONS.forEach(function (sec) {
    var colour = COLOURS[sec.colour];
    // Not merged: Sheets refuses to freeze the first column when a merged
    // cell runs across it. The title sits in column A; the band is colour.
    sh.getRange(r, 1, 1, cols).setBackground(tint_(colour, 0.20));
    sh.getRange(r, 1).setValue(sec.title).setFontWeight("bold").setFontSize(9).setFontColor(colour);
    r++;
    var values = sec.rows.map(function (row) {
      return [row[0]].concat(R.days.map(function (d) { return blank_(row[2](d.t, d.p)); }),
                             [blank_(row[2](R.total.t, R.total.p))]);
    });
    sh.getRange(r, 1, values.length, cols).setValues(values).setBackground(tint_(colour, 0.06));
    sec.rows.forEach(function (row, i) {
      sh.getRange(r + i, 2, 1, cols - 1).setNumberFormat(FORMATS[row[1]]).setHorizontalAlignment("right");
      if (row[3]) sh.getRange(r + i, 1, 1, cols).setFontWeight("bold").setBackground(tint_(colour, 0.13));
    });
    r += values.length;
  });
  sh.getRange(top, cols, r - top, 1).setFontWeight("bold")
    .setBorder(null, true, null, null, null, null, "#c9ced6", SpreadsheetApp.BorderStyle.SOLID);
  sh.setFrozenRows(top);
  sh.setFrozenColumns(1);

  // ---- chart data, on its own hidden tab
  var ds = ss.getSheetByName(dataName) || ss.insertSheet(dataName);
  ds.clear();
  var rows = [["Day", "Total sales", "Ad spend", "Orders", "ROAS", "AMER", "New customer orders",
               "Repeat customer orders", "Contribution margin", "AOV", "Conversion rate",
               "Ad spend / order", "New customer %", "Quantity ordered"]];
  R.days.forEach(function (d) {
    var t = d.t;
    rows.push([label_(d.day), t.shopify_total_sales || 0, t.spend || 0, t.orders || 0,
               div_(t.shopify_total_sales, t.spend) || 0, div_(t.new_customer_revenue, t.spend) || 0,
               t.new_customers || 0, Math.max(0, (t.orders || 0) - (t.new_customers || 0)), d.p.cm || 0,
               div_(t.shopify_total_sales, t.orders) || 0, div_(t.orders, t.sessions) || 0,
               div_(t.spend, t.orders) || 0, div_(t.new_customers, t.orders) || 0, t.pnl_qty || 0]);
  });
  ds.getRange(1, 1, rows.length, rows[0].length).setValues(rows);
  ds.hideSheet();
  var nRows = rows.length;
  var day = ds.getRange(1, 1, nRows, 1);
  function col(i) { return ds.getRange(1, i, nRows, 1); }

  // ---- charts, on a tab of their own: line plots, three to a row
  // Rebuilt from scratch: removing a chart whose data tab was deleted throws
  // "Sheet ... not found", and deleting the tab does not.
  var oldCharts = ss.getSheetByName(chartsName);
  if (oldCharts) ss.deleteSheet(oldCharts);
  var cs = ss.insertSheet(chartsName, 1);
  cs.setHiddenGridlines(true);
  cs.getRange(1, 1).setValue(title + " — trends").setFontSize(16).setFontWeight("bold");
  cs.getRange(2, 1).setValue(label_(R.days[0].day) + "  →  " + label_(R.days[R.days.length - 1].day) + "  ·  IST")
    .setFontColor("#5b6470");
  var CW = 470, CH = 300, PER_ROW = 3, COLS_PER = 5, ROWS_PER = 16;
  for (var cc = 1; cc <= PER_ROW * COLS_PER; cc++) cs.setColumnWidth(cc, Math.round((CW + 20) / COLS_PER));
  var placed = 0;
  // format: a Google Charts number pattern for the axis and the point labels.
  function line(title, ranges, colours, format) {
    var b = cs.newChart().setChartType(Charts.ChartType.LINE).addRange(day);
    ranges.forEach(function (x) { b = b.addRange(x); });
    b = b.setNumHeaders(1)
         .setOption("title", title)
         .setOption("titleTextStyle", { fontSize: 14, bold: true, color: "#15181c" })
         .setOption("colors", colours)
         .setOption("legend", { position: ranges.length > 1 ? "top" : "none" })
         .setOption("width", CW).setOption("height", CH)
         .setOption("lineWidth", 3).setOption("pointSize", 7)
         // Only options Sheets is known to accept. A per-series data
         // label and an explicit chart area left every plot blank.
         .setOption("vAxis", { format: format, minValue: 0 });
    var r0 = 4 + Math.floor(placed / PER_ROW) * ROWS_PER, c0 = 1 + (placed % PER_ROW) * COLS_PER;
    cs.insertChart(b.setPosition(r0, c0, 0, 0).build());
    placed++;
  }
  var RUPEE = "₹#,##0", SHORT = "short";
  line("Total sales and ad spend", [col(2), col(3)], [COLOURS.sales, COLOURS.spend], SHORT);
  line("Orders", [col(4)], [COLOURS.sales], "#,##0");
  line("Quantity ordered", [col(14)], [COLOURS.sales], "#,##0");
  line("ROAS and AMER", [col(5), col(6)], [COLOURS.spend, "#8fb0ea"], '0.00"×"');
  line("Ad spend / order", [col(12)], [COLOURS.spend], RUPEE);
  line("AOV", [col(10)], [COLOURS.sales], RUPEE);
  line("Conversion rate", [col(11)], [COLOURS.traffic], "0.00%");
  line("New vs repeat customer orders", [col(7), col(8)], [COLOURS.cust, "#8b94a1"], "#,##0");
  line("New customer %", [col(13)], [COLOURS.cust], "0.0%");
  line("Contribution margin", [col(9)], [COLOURS.pnl], SHORT);

  return sh;
}

/* ------------------------------ comparison ----------------------------- */

// The campaigns' totals side by side. Campaigns differ in length, so the
// first block puts the additive measures on a per-day footing.
function renderComparison_(ss, camps) {
  var sh = ss.getSheetByName(COMPARE) || ss.insertSheet(COMPARE, 0);
  sh.clear();
  sh.getRange(1, 1, sh.getMaxRows(), sh.getMaxColumns()).breakApart();
  sh.setFrozenRows(0); sh.setFrozenColumns(0);
  sh.setHiddenGridlines(true);
  var cols = camps.length + 1;
  sh.setColumnWidth(1, 290);
  for (var c = 2; c <= cols; c++) sh.setColumnWidth(c, 170);
  sh.getRange(1, 1).setValue("Campaign comparison").setFontSize(16).setFontWeight("bold");
  sh.getRange(2, 1).setValue("Period totals, with a per-day view because the campaigns differ in length")
    .setFontColor("#5b6470");

  var top = 4;
  sh.getRange(top, 1, 1, cols).setValues([["Measure"].concat(camps.map(function (c) { return c.name; }))])
    .setFontWeight("bold").setFontSize(9).setFontColor("#5b6470").setBackground("#f6f7f9")
    .setHorizontalAlignment("right");
  sh.getRange(top, 1).setHorizontalAlignment("left");
  sh.getRange(top + 1, 1, 1, cols).setValues([["Dates"].concat(camps.map(function (c) {
    return label_(c.days[0]) + " → " + label_(c.days[c.days.length - 1]); }))]).setHorizontalAlignment("right");
  sh.getRange(top + 1, 1).setHorizontalAlignment("left");

  function tot(c, fn) { return fn(c.R.total.t, c.R.total.p); }
  function perDay(fn) { return function (c) { return div_(tot(c, fn), c.days.length); }; }
  var perDaySec = { title: "DAILY AVERAGE  (period total / days)", colour: "traffic", rows: [
    ["Days", "num", function (c) { return c.days.length; }],
    ["Average total sales per day", "inr", perDay(function (t) { return t.shopify_total_sales; }), true],
    ["Average orders per day", "num", perDay(function (t) { return t.orders; }), true],
    ["Average quantity per day", "num", perDay(function (t) { return t.pnl_qty; })],
    ["Average sessions per day", "num", perDay(function (t) { return t.sessions; })],
    ["Average ad spend per day", "inr", perDay(function (t) { return t.spend; }), true],
    ["Average new customers per day", "num", perDay(function (t) { return t.new_customers; })],
    ["Average contribution margin per day", "inr", perDay(function (t, p) { return p.cm; }), true]
  ] };
  var r = top + 2;
  function block(sec, getter) {
    var colour = COLOURS[sec.colour];
    sh.getRange(r, 1, 1, cols).setBackground(tint_(colour, 0.20));
    sh.getRange(r, 1).setValue(sec.title).setFontWeight("bold").setFontSize(9).setFontColor(colour);
    r++;
    var values = sec.rows.map(function (row) {
      return [row[0]].concat(camps.map(function (c) { return blank_(getter(row, c)); }));
    });
    sh.getRange(r, 1, values.length, cols).setValues(values).setBackground(tint_(colour, 0.06));
    sec.rows.forEach(function (row, i) {
      sh.getRange(r + i, 2, 1, cols - 1).setNumberFormat(FORMATS[row[1]]).setHorizontalAlignment("right");
      if (row[3]) sh.getRange(r + i, 1, 1, cols).setFontWeight("bold").setBackground(tint_(colour, 0.13));
    });
    r += values.length;
  }
  block(perDaySec, function (row, c) { return row[2](c); });
  // Fixed basket counts, when their data is present (keyed by "from|to").
  if (typeof BASKET_BY_PERIOD !== "undefined") {
    var bk = function (c) { return BASKET_BY_PERIOD[c.days[0] + "|" + c.days[c.days.length - 1]]; };
    var sum = function (a) { return a[0] + a[1] + a[2] + a[3]; };
    var names = ["1 unit", "2 units", "3 units", "4+ units"], rows = [];
    names.forEach(function (n, i) {
      rows.push(["Orders with " + n, "num", function (c) { var a = bk(c); return a ? a[i] : null; }]);
    });
    names.forEach(function (n, i) {
      rows.push(["Share with " + n, "pct", function (c) { var a = bk(c); return a ? a[i] / sum(a) : null; }]);
    });
    block({ title: "ORDERS BY BASKET SIZE  (checkout report; free coin and tote not counted)", colour: "sales", rows: rows },
          function (row, c) { return row[2](c); });
  }
  SECTIONS.forEach(function (sec) { block(sec, function (row, c) { return tot(c, row[2]); }); });
  sh.setFrozenRows(top);
  sh.setFrozenColumns(1);
}

/* ------------------------------ tote offer ------------------------------ */

// Orders tagged FREETOTE or carrying a tote line item, day by day, for
// the same window as the report.
function renderTote_(ss, sheetName, title, from, to) {
  var sh = ss.getSheetByName(sheetName) || ss.insertSheet(sheetName, 2);
  sh.clear();
  sh.setFrozenRows(0);
  sh.setHiddenGridlines(true);
  sh.getRange(1, 1).setValue(title).setFontSize(16).setFontWeight("bold");
  sh.getRange(2, 1).setValue(label_(from) + "  →  " + label_(to) + "  ·  orders tagged FREETOTE or with a tote bag line item")
    .setFontColor("#5b6470");

  var res = UrlFetchApp.fetch(API + "/admin/analytics/tote-offer?from_day=" + from + "&day=" + to,
                              { muteHttpExceptions: true });
  if (res.getResponseCode() !== 200) {
    sh.getRange(4, 1).setValue(res.getResponseCode() === 404
      ? "The backend does not serve tote-offer data yet. It will appear here after the backend update is deployed."
      : "Could not load tote-offer data (backend answered " + res.getResponseCode() + ").").setFontColor("#b26a00");
    return;
  }
  var data = JSON.parse(res.getContentText()), T = data.total, colour = COLOURS.cust;
  if (!data.days.length) { sh.getRange(4, 1).setValue("No tote-offer orders in this window."); return; }

  // ---- KPI cards
  var kpis = [
    ["Tote orders", T.orders, "num"], ["Sales", T.sales, "inr"], ["AOV", T.aov, "inr"],
    ["New customer %", T.new_share, "pct"], ["New customer orders", T.new_orders, "num"],
    ["Units ordered", T.units, "num"], ["Tote bags given", T.tote_units, "num"],
    ["Share of store orders", T.share_of_store_orders, "pct2"]
  ];
  kpis.forEach(function (kp, i) {
    sh.setColumnWidth(i + 1, i === 0 ? 150 : 140);
    sh.getRange(4, i + 1).setValue(kp[0].toUpperCase()).setFontSize(8).setFontColor("#ffffff")
      .setBackground(colour).setFontWeight("bold");
    sh.getRange(5, i + 1).setValue(blank_(kp[1])).setNumberFormat(FORMATS[kp[2]]).setFontSize(15)
      .setFontWeight("bold").setHorizontalAlignment("left").setBackground(tint_(colour, 0.10));
  });

  // ---- day-wise table: a row per day that had an offer order, then the total
  var cols = [
    ["Day", null, function (r) { return r.day ? label_(r.day) : "Total"; }],
    ["Orders", "num", function (r) { return r.orders; }],
    ["Sales", "inr", function (r) { return r.sales; }],
    ["AOV", "inr", function (r) { return r.aov; }],
    ["Units", "num", function (r) { return r.units; }],
    ["Tote bags", "num", function (r) { return r.tote_units; }],
    ["Units / order", "dec", function (r) { return div_(r.units, r.orders); }],
    ["New orders", "num", function (r) { return r.new_orders; }],
    ["Repeat orders", "num", function (r) { return r.repeat_orders; }],
    ["New customer %", "pct", function (r) { return r.new_share; }],
    ["New customer sales", "inr", function (r) { return r.new_sales; }],
    ["From Meta ads", "num", function (r) { return r.meta_orders; }],
    ["Meta share", "pct", function (r) { return div_(r.meta_orders, r.orders); }],
    ["Cancelled", "num", function (r) { return r.cancelled_orders; }],
    ["Cancellation rate", "pct", function (r) { return div_(r.cancelled_orders, r.orders); }],
    ["Store orders that day", "num", function (r) { return r.store_orders; }],
    ["Share of store orders", "pct2", function (r) { return r.share_of_store_orders; }]
  ];
  var top = 8;
  sh.getRange(top, 1, 1, cols.length).setValues([cols.map(function (c) { return c[0]; })])
    .setFontWeight("bold").setFontSize(9).setFontColor(colour).setBackground(tint_(colour, 0.20))
    .setHorizontalAlignment("right").setWrap(true);
  sh.getRange(top, 1).setHorizontalAlignment("left");
  var all = data.days.concat([T]);
  var values = all.map(function (r) { return cols.map(function (c) { return blank_(c[2](r)); }); });
  sh.getRange(top + 1, 1, values.length, cols.length).setValues(values).setBackground(tint_(colour, 0.06));
  cols.forEach(function (c, i) {
    if (i >= 8) sh.setColumnWidth(i + 1, 140);
    if (c[1]) sh.getRange(top + 1, i + 1, values.length, 1).setNumberFormat(FORMATS[c[1]]).setHorizontalAlignment("right");
  });
  sh.getRange(top + values.length, 1, 1, cols.length).setFontWeight("bold").setBackground(tint_(colour, 0.14));
  sh.getRange(top + values.length + 2, 1).setValue(
    "New and repeat are counted for orders whose customer history is known. The current day is only as complete as the last nightly load.")
    .setFontColor("#8b94a1").setFontSize(9);
  sh.setFrozenRows(top);
}

function blank_(v) { return (v === null || v === undefined || (typeof v === "number" && !isFinite(v))) ? "" : v; }

// A colour mixed towards white: tint_("#0f8a4d", 0.1) is a 10% wash.
function tint_(hex, amount) {
  var n = parseInt(hex.slice(1), 16);
  function ch(v) { return Math.round(255 - (255 - v) * amount); }
  var out = (ch(n >> 16 & 255) << 16) | (ch(n >> 8 & 255) << 8) | ch(n & 255);
  return "#" + ("000000" + out.toString(16)).slice(-6);
}
