const $ = (id) => document.getElementById(id);
const headers = { "X-Demo-Request": "1", "Content-Type": "application/json" };

// Everything is added with textContent: AI notes can repeat whatever a caller said,
// so they must never run as HTML.
function el(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function list(items) {
  const ul = el("ul");
  ul.append(...items);
  return ul;
}

function signedIn(yes) {
  $("login").hidden = yes;
  $("signed-in").hidden = !yes;
}

async function api(path, body) {
  const response = await fetch(`/api/supervisor/${path}`, body === undefined
    ? {} : { method: "POST", headers, body: JSON.stringify(body) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(data.detail || `Server error ${response.status}`),
      { status: response.status });
  }
  return data;
}

function requestLine(request) {
  const line = el("li",
    `${request.kind} ${request.ref}: ${request.amount} (${request.status.toUpperCase()})`);
  if (request.status === "pending") {
    for (const decision of ["approve", "deny"]) {
      const button = el("button", decision === "approve" ? "Approve" : "Deny");
      button.addEventListener("click", async () => {
        if (!window.confirm(`${button.textContent} ${request.amount}?`)) return;
        button.disabled = true;
        try {
          await api("decide", { request_id: request.id, decision });
          $("message").textContent = "Decision saved.";
        } catch (error) {
          $("message").textContent = error.message;
        }
        load();
      });
      line.append(button);
    }
  }
  return line;
}

function caseCard(item) {
  const card = el("section");
  card.append(el("h2", `${item.company}, case ${item.case}`));
  card.append(el("h3", "Requests (from server records)"));
  card.append(item.requests.length ? list(item.requests.map(requestLine)) : el("p", "None."));
  if (item.blocked.length) {
    card.append(el("h3", "Blocked attempts (from server records)"));
    card.append(list(item.blocked.map((b) => el("li", `${b.clause}: ${b.explanation}`))));
  }
  card.append(el("h3", "Handoff notes (written by the AI, not verified)"));
  if (!item.ai_notes.length) card.append(el("p", "None."));
  for (const note of item.ai_notes) {
    const block = el("div", "", "unverified");
    block.append(el("p", `Why: ${note.reason}`), el("p", note.summary));
    card.append(block);
  }
  return card;
}

async function load() {
  try {
    const { cases } = await api("cases");
    signedIn(true);
    $("cases").replaceChildren(
      ...(cases.length ? cases.map(caseCard) : [el("p", "Nothing to review.")]));
  } catch (error) {
    signedIn(false);
    $("cases").replaceChildren();
    $("message").textContent = error.status === 401 ? "" : error.message;
  }
}

$("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("login", { password: $("password").value });
    $("password").value = "";
    $("message").textContent = "";
    load();
  } catch (error) {
    $("message").textContent = error.message;
  }
});
$("refresh").addEventListener("click", load);
$("logout").addEventListener("click", async () => { await api("logout", {}); load(); });

load();
