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

// The endpoint and key from Script Properties. Throws a clear message when one
// is missing, or when the URL is not https:// (the key would travel in clear text).
function endpoint_() {
  var props = PropertiesService.getScriptProperties();
  var url = String(props.getProperty('AUTOMATION_URL') || '').trim();
  var key = String(props.getProperty('AUTOMATION_API_KEY') || '').trim();
  var setup = ' (Project Settings -> Script Properties; see docs/trigger-endpoint.md section 3)';
  if (!url) throw new Error('Script Property AUTOMATION_URL is not set' + setup);
  if (!/^https:\/\//i.test(url)) {
    throw new Error('AUTOMATION_URL must start with https:// so the key is never sent in clear text' + setup);
  }
  if (!key) throw new Error('Script Property AUTOMATION_API_KEY is not set' + setup);
  return { url: url, key: key };
}

// POST /run. Returns the HTTP status; never shows or logs the key.
function startRun_() {
  var ep = endpoint_();
  var res = UrlFetchApp.fetch(ep.url, {
    method: 'post',
    headers: { Authorization: 'Bearer ' + ep.key },
    muteHttpExceptions: true,
    followRedirects: false,   // a redirect would resend the key to another address
  });
  return res.getResponseCode();
}

function failureMessage_(code) {
  if (code >= 300 && code < 400) {
    return 'Trigger failed: HTTP ' + code + ' (AUTOMATION_URL redirects; set it to the final https:// address)';
  }
  return 'Trigger failed: HTTP ' + code;
}

function runBlogAutomation() {
  var msg;
  try {
    var code = startRun_();
    msg = code === 202 ? 'Blog automation started'
        : code === 409 ? 'A run is already in progress'
        : failureMessage_(code);
  } catch (err) {
    msg = err.message;
  }
  SpreadsheetApp.getActive().toast(msg);
  if (msg !== 'Blog automation started' && msg !== 'A run is already in progress') throw new Error(msg);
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
    var code;
    try {
      code = startRun_();
    } catch (err) {
      console.error('Automatic run not started: ' + err.message);
      return;
    }
    if (code === 202 || code === 409) {
      props.setProperty('LAST_AUTO_RUN_MS', String(Date.now()));
    } else {
      console.error('Automatic run failed: ' + failureMessage_(code));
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
