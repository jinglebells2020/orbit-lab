const section = document.getElementById("equipment");
const list = document.getElementById("equipment-list");
const rows = new Map();
const eventTime = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "medium"});
const drivers = {profile: "Configured driver", discovered: "Discovered driver", "read-only": "Read-only driver"};

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  if (className) el.className = className;
  return el;
}

function addRow(id) {
  const item = node("li");
  const detail = node("details");
  const summary = node("summary");
  const name = node("span", "", "equipment-name");
  const serial = node("span", "", "equipment-serial");
  const status = node("span", "", "equipment-status");
  const info = node("div", "", "equipment-info");
  summary.append(name, serial, status);
  detail.append(summary, info);
  item.append(detail);
  list.append(item);
  const row = {item, name, serial, status, info, signature: null};
  rows.set(id, row);
  return row;
}

function updateRow(row, tool, status) {
  const signature = JSON.stringify([tool, status]);
  if (row.signature === signature) return;
  row.signature = signature;
  row.name.textContent = [tool.vendor, tool.model].filter(Boolean).join(" ") || tool.id;
  row.serial.hidden = !tool.serial || tool.serial === "0";
  row.serial.textContent = row.serial.hidden ? "" : `Serial ${tool.serial}`;
  row.status.textContent = status;
  row.status.classList.toggle("online", status === "Connected" || status === "Simulated");
  row.info.replaceChildren(node("p", drivers[tool.driver] || tool.driver));
  if (row.serial.hidden && (tool.vendor || tool.model)) row.info.append(node("p", tool.id));
  if (!tool.capabilities?.length) {
    row.info.append(node("p", "No reported capabilities."));
    return;
  }
  const readings = node("ul");
  for (const capability of tool.capabilities) {
    const label = capability.label || capability.id;
    const item = node("li", capability.unit ? `${label} (${capability.unit})` : label);
    if (capability.source) item.append(node("small", `From ${capability.source}`));
    readings.append(item);
  }
  row.info.append(node("p", "Reported capabilities"), readings);
}

export function renderEquipment(bench, connected) {
  const tools = bench.tools;
  section.hidden = !Array.isArray(tools);
  if (section.hidden) return;

  const ids = new Set();
  let online = 0;
  for (const tool of tools) {
    ids.add(tool.id);
    if (tool.online) online++;
    const status = !connected ? "Bridge offline" : !tool.online ? "Disconnected"
      : bench.hardware ? "Connected" : "Simulated";
    updateRow(rows.get(tool.id) || addRow(tool.id), tool, status);
  }
  for (const [id, row] of rows) {
    if (!ids.has(id)) {
      row.item.remove();
      rows.delete(id);
    }
  }
  document.getElementById("equipment-count").textContent = connected
    ? `${online} ${bench.hardware ? "connected" : "simulated"}` : "Bridge offline";
  document.getElementById("equipment-empty").hidden = tools.length > 0 || !connected;

  const event = bench.tool_events?.findLast(change => change.kind === "disconnected");
  const last = document.getElementById("equipment-disconnect");
  last.hidden = !event;
  if (event) {
    const time = new Date(event.at);
    const when = Number.isFinite(time.getTime()) ? ` · ${eventTime.format(time)}` : "";
    last.textContent = `Last disconnect · ${event.model || event.id}${when}`;
  }
}
