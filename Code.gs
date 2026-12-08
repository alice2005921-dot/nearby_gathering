const TIMEZONE = "Asia/Taipei";
const EVENTS_HEADERS = [
  "id", "title", "category", "date", "time", "place",
  "address", "lat", "lng", "capacity", "joined", "host", "created_at"
];
const JOINS_HEADERS = [
  "join_id", "event_id", "event_title", "name", "joined_at"
];

function getExpectedToken() {
  return String(PropertiesService.getScriptProperties().getProperty("API_TOKEN") || "").trim();
}

function isAuthorized(token) {
  const expected = getExpectedToken();
  return Boolean(expected) && String(token || "").trim() === expected;
}

function jsonResponse(payload) {
  return ContentService
    .createTextOutput(JSON.stringify(payload))
    .setMimeType(ContentService.MimeType.JSON);
}

function ensureSheet(ss, name, headers) {
  let sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
  }
  if (sheet.getLastRow() === 0) {
    const headerRange = sheet.getRange(1, 1, 1, headers.length);
    headerRange.setNumberFormat("@");
    headerRange.setValues([headers]);
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function applyColumnFormats(eventsSheet, joinsSheet) {
  const maxEventRows = Math.max(eventsSheet.getMaxRows(), 200);
  // 文字欄位設為純文字格式 (@)，避免日期與時間被試算表自動轉型
  [1, 2, 3, 4, 5, 6, 7, 12, 13].forEach((col) => {
    eventsSheet.getRange(1, col, maxEventRows, 1).setNumberFormat("@");
  });
  eventsSheet.getRange(1, 8, maxEventRows, 2).setNumberFormat("0.0000000");
  eventsSheet.getRange(1, 10, maxEventRows, 2).setNumberFormat("0");

  const maxJoinRows = Math.max(joinsSheet.getMaxRows(), 200);
  joinsSheet.getRange(1, 1, maxJoinRows, JOINS_HEADERS.length).setNumberFormat("@");
}

/**
 * 任務一：手動執行此函式，建立 Events 與 Joins 工作表並設定 Asia/Taipei 時區與欄位格式。
 */
function setupSheets() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  ss.setSpreadsheetTimeZone(TIMEZONE);

  const eventsSheet = ensureSheet(ss, "Events", EVENTS_HEADERS);
  const joinsSheet = ensureSheet(ss, "Joins", JOINS_HEADERS);
  applyColumnFormats(eventsSheet, joinsSheet);

  return {
    status: "ok",
    timezone: ss.getSpreadsheetTimeZone(),
    sheets: ["Events", "Joins"]
  };
}

function getSpreadsheetAndSheets() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  if (ss.getSpreadsheetTimeZone() !== TIMEZONE) {
    ss.setSpreadsheetTimeZone(TIMEZONE);
  }
  const eventsSheet = ensureSheet(ss, "Events", EVENTS_HEADERS);
  const joinsSheet = ensureSheet(ss, "Joins", JOINS_HEADERS);
  return { eventsSheet, joinsSheet };
}

function appendTextSafeRow(sheet, values, textCols) {
  const nextRow = sheet.getLastRow() + 1;
  textCols.forEach((col) => {
    sheet.getRange(nextRow, col).setNumberFormat("@");
  });
  sheet.getRange(nextRow, 1, 1, values.length).setValues([values]);
}

function formatCellAsText(value, datePattern) {
  if (value instanceof Date) {
    return Utilities.formatDate(value, TIMEZONE, datePattern || "yyyy-MM-dd");
  }
  return String(value === null || value === undefined ? "" : value).trim();
}

function nowString() {
  return Utilities.formatDate(new Date(), TIMEZONE, "yyyy-MM-dd HH:mm:ss");
}

function doGet(e) {
  try {
    const params = (e && e.parameter) || {};
    const action = String(params.action || "ping").trim();

    if (action === "ping") {
      return jsonResponse({
        status: "ok",
        message: "pong",
        timezone: Session.getScriptTimeZone()
      });
    }

    if (!isAuthorized(params.token)) {
      return jsonResponse({ status: "error", message: "Unauthorized" });
    }

    if (action === "listEvents") {
      return jsonResponse({ status: "ok", events: listEventsData() });
    }

    return jsonResponse({ status: "error", message: "Unsupported action" });
  } catch (err) {
    return jsonResponse({ status: "error", message: err.message });
  }
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    lock.waitLock(10000);

    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const body = JSON.parse(raw);
    const action = String(body.action || "").trim();

    if (action === "ping") {
      return jsonResponse({
        status: "ok",
        message: "pong",
        timezone: Session.getScriptTimeZone()
      });
    }

    if (!isAuthorized(body.token)) {
      return jsonResponse({ status: "error", message: "Unauthorized" });
    }

    if (action === "listEvents") {
      return jsonResponse({ status: "ok", events: listEventsData() });
    }
    if (action === "createEvent") {
      return jsonResponse(createEventData(body));
    }
    if (action === "joinEvent") {
      return jsonResponse(joinEventData(body));
    }
    return jsonResponse({ status: "error", message: "Unsupported action" });
  } catch (err) {
    return jsonResponse({ status: "error", message: err.message });
  } finally {
    lock.releaseLock();
  }
}

function listEventsData() {
  const { eventsSheet, joinsSheet } = getSpreadsheetAndSheets();
  const eventValues = eventsSheet.getDataRange().getValues();
  if (eventValues.length <= 1) return [];

  const joinValues = joinsSheet.getDataRange().getValues();
  const joinedNamesMap = {};
  for (let j = 1; j < joinValues.length; j++) {
    const evId = String(joinValues[j][1] || "").trim();
    const participant = String(joinValues[j][3] || "").trim();
    if (!evId || !participant) continue;
    if (!joinedNamesMap[evId]) {
      joinedNamesMap[evId] = [];
    }
    joinedNamesMap[evId].push(participant);
  }

  const events = [];
  for (let i = 1; i < eventValues.length; i++) {
    const row = eventValues[i];
    const id = String(row[0] || "").trim();
    if (!id) continue;

    const latNum = Number(row[7]);
    const lngNum = Number(row[8]);
    const hasCoords = row[7] !== "" && row[8] !== "" && Number.isFinite(latNum) && Number.isFinite(lngNum);
    const host = String(row[11] || "").trim();
    const joinedNames = joinedNamesMap[id] || (host ? [host] : []);

    events.push({
      id: id,
      title: String(row[1] || "").trim(),
      category: String(row[2] || "").trim(),
      date: formatCellAsText(row[3], "yyyy-MM-dd"),
      time: formatCellAsText(row[4], "HH:mm"),
      place: String(row[5] || "").trim(),
      address: String(row[6] || "").trim(),
      lat: hasCoords ? latNum : null,
      lng: hasCoords ? lngNum : null,
      capacity: Number(row[9] || 0),
      joined: Number(row[10] || 0),
      host: host,
      created_at: formatCellAsText(row[12], "yyyy-MM-dd HH:mm:ss"),
      joined_names: joinedNames
    });
  }
  return events;
}

function createEventData(body) {
  const title = String(body.title || "").trim();
  const category = String(body.category || "").trim();
  const dateStr = String(body.date || "").trim();
  const timeStr = String(body.time || "").trim();
  const place = String(body.place || "").trim();
  const address = String(body.address || "").trim();
  const host = String(body.host || "").trim();
  const capacity = parseInt(body.capacity, 10);
  const lat = Number(body.lat);
  const lng = Number(body.lng);

  if (!title || !category || !dateStr || !timeStr || !place || !address || !host) {
    return { status: "error", message: "請填寫完整活動資訊、地點與主揪暱稱" };
  }
  if (!Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) {
    return { status: "error", message: "請先在地圖上點選有效的活動位置座標" };
  }
  if (!Number.isInteger(capacity) || capacity < 2 || capacity > 500) {
    return { status: "error", message: "名額（含主揪）需介於 2 至 500 人之間" };
  }

  const { eventsSheet, joinsSheet } = getSpreadsheetAndSheets();
  const eventId = "EVT-" + Utilities.getUuid().slice(0, 8).toUpperCase();
  const createdAt = nowString();
  const joined = 1;

  appendTextSafeRow(
    eventsSheet,
    [eventId, title, category, dateStr, timeStr, place, address, lat, lng, capacity, joined, host, createdAt],
    [1, 2, 3, 4, 5, 6, 7, 12, 13]
  );

  const joinId = "JOIN-" + Utilities.getUuid().slice(0, 8).toUpperCase();
  appendTextSafeRow(
    joinsSheet,
    [joinId, eventId, title, host, createdAt],
    [1, 2, 3, 4, 5]
  );

  return {
    status: "ok",
    message: "活動已建立",
    event: {
      id: eventId,
      title: title,
      category: category,
      date: dateStr,
      time: timeStr,
      place: place,
      address: address,
      lat: lat,
      lng: lng,
      capacity: capacity,
      joined: joined,
      host: host,
      created_at: createdAt,
      joined_names: [host]
    }
  };
}

function joinEventData(body) {
  const eventId = String(body.eventId || body.event_id || "").trim();
  const name = String(body.name || body.participant_name || "").trim();

  if (!eventId || !name) {
    return { status: "error", message: "請選擇活動並填寫報名暱稱" };
  }

  const { eventsSheet, joinsSheet } = getSpreadsheetAndSheets();
  const eventValues = eventsSheet.getDataRange().getValues();
  let targetRowIndex = -1;
  let eventTitle = "";
  let capacity = 0;
  let currentJoined = 0;
  let hostName = "";

  for (let i = 1; i < eventValues.length; i++) {
    if (String(eventValues[i][0] || "").trim() === eventId) {
      targetRowIndex = i + 1;
      eventTitle = String(eventValues[i][1] || "").trim();
      capacity = Number(eventValues[i][9] || 0);
      currentJoined = Number(eventValues[i][10] || 0);
      hostName = String(eventValues[i][11] || "").trim();
      break;
    }
  }

  if (targetRowIndex === -1) {
    return { status: "error", message: "找不到該活動" };
  }
  if (currentJoined >= capacity) {
    return { status: "error", message: "此活動名額已滿，無法報名" };
  }

  const normalizedName = name.toLowerCase();
  if (hostName && hostName.toLowerCase() === normalizedName) {
    return { status: "error", message: "這個暱稱已報名（主揪也已占用一個名額）" };
  }

  const joinValues = joinsSheet.getDataRange().getValues();
  for (let j = 1; j < joinValues.length; j++) {
    const joinedEventId = String(joinValues[j][1] || "").trim();
    const joinedName = String(joinValues[j][3] || "").trim().toLowerCase();
    if (joinedEventId === eventId && joinedName === normalizedName) {
      return { status: "error", message: "這個暱稱已報名（主揪也已占用一個名額）" };
    }
  }

  const nextJoined = currentJoined + 1;
  eventsSheet.getRange(targetRowIndex, 11).setValue(nextJoined);

  const joinId = "JOIN-" + Utilities.getUuid().slice(0, 8).toUpperCase();
  appendTextSafeRow(
    joinsSheet,
    [joinId, eventId, eventTitle, name, nowString()],
    [1, 2, 3, 4, 5]
  );

  return {
    status: "ok",
    message: `報名完成（目前名額 ${nextJoined} / ${capacity}）`,
    joined: nextJoined,
    capacity: capacity
  };
}