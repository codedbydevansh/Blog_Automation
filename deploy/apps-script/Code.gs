// Blog automation: Google Sheets side (TK-1465).
//
// Paste this whole file into Extensions -> Apps Script -> Code.gs. Setup and
// Script Properties are described in docs/trigger-endpoint.md section 3.
//
// - Blog automation -> Run now          starts a run straight away.
// - Blog automation -> Turn on automatic runs
//     installs an "On change" trigger: when a row is added or edited and a
//     complete request is waiting (status blank, NEW, READY or RETRY), the
//     sheet calls POST /run. The server processes each row once, so an extra
//     call is harmless; calls are still spaced at least a minute apart.
//
// Changes the agent writes itself (through the Sheets API) never fire the
// trigger, so the agent's own updates cannot start runs in a loop.

// Columns of the main sheet (1 = A). Must match MAIN_COLUMNS in src/sheets_client.py.
var COL = { topic: 1, audience: 2, tone: 3, status: 4, keywords: 13, website: 14 };
var REQUIRED = ['topic', 'audience', 'tone', 'keywords', 'website'];
var WAITING_STATUSES = ['', 'NEW', 'PENDING', 'READY', 'RETRY'];
var MIN_MS_BETWEEN_AUTO_RUNS = 60 * 1000;
var HANDLER = 'onSheetChange';

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('Blog automation')
    .addItem('Run now', 'runBlogAutomation')
    .addSeparator()
    .addItem('Turn on automatic runs', 'installAutoRun')
    .addItem('Turn off automatic runs', 'removeAutoRun')
    .addToUi();
}

// POST /run. Returns the HTTP status; never shows or logs the key.
function startRun_() {
  var props = PropertiesService.getScriptProperties();
  var res = UrlFetchApp.fetch(props.getProperty('AUTOMATION_URL'), {
    method: 'post',
    headers: { Authorization: 'Bearer ' + props.getProperty('AUTOMATION_API_KEY') },
    muteHttpExceptions: true,
  });
  return res.getResponseCode();
}

function runBlogAutomation() {
  var code = startRun_();
  var msg = code === 202 ? 'Blog automation started'
          : code === 409 ? 'A run is already in progress'
          : 'Trigger failed: HTTP ' + code;
  SpreadsheetApp.getActive().toast(msg);
  if (code !== 202 && code !== 409) throw new Error(msg);
}

function mainSheet_() {
  var name = PropertiesService.getScriptProperties().getProperty('MAIN_SHEET_NAME') || 'Sheet1';
  return SpreadsheetApp.getActive().getSheetByName(name);
}

// True when at least one row is a complete request the agent has not started.
function hasWaitingRow_(sheet) {
  if (!sheet) return false;
  var last = sheet.getLastRow();
  if (last < 2) return false;
  var rows = sheet.getRange(2, 1, last - 1, COL.website).getValues();
  return rows.some(function (r) {
    var complete = REQUIRED.every(function (k) { return String(r[COL[k] - 1]).trim() !== ''; });
    var status = String(r[COL.status - 1]).trim().toUpperCase();
    return complete && WAITING_STATUSES.indexOf(status) !== -1;
  });
}

function onSheetChange(e) {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(5000)) return;          // another change is being handled
  try {
    if (!hasWaitingRow_(mainSheet_())) return;
    var props = PropertiesService.getScriptProperties();
    var last = Number(props.getProperty('LAST_AUTO_RUN_MS') || 0);
    // A run started less than a minute ago: the server's scheduler (every 5 min) picks up the rest.
    if (Date.now() - last < MIN_MS_BETWEEN_AUTO_RUNS) return;
    var code = startRun_();
    if (code === 202 || code === 409) {
      props.setProperty('LAST_AUTO_RUN_MS', String(Date.now()));
    } else {
      console.error('Automatic run failed: HTTP ' + code);
    }
  } finally {
    lock.releaseLock();
  }
}

function installAutoRun() {
  removeAutoRun_();
  ScriptApp.newTrigger(HANDLER).forSpreadsheet(SpreadsheetApp.getActive()).onChange().create();
  SpreadsheetApp.getActive().toast('Automatic runs are on: new complete rows start a run.');
}

function removeAutoRun_() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === HANDLER) ScriptApp.deleteTrigger(t);
  });
}

function removeAutoRun() {
  removeAutoRun_();
  SpreadsheetApp.getActive().toast('Automatic runs are off. "Run now" still works.');
}
