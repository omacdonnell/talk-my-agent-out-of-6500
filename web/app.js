// Browser side of the call. It never sees the API key, only a call token.
import { Conversation } from "https://cdn.jsdelivr.net/npm/@elevenlabs/client@1.38.0/+esm";

const button = document.getElementById("call");
const codeInput = document.getElementById("code");
const statusLine = document.getElementById("status");
const transcript = document.getElementById("transcript");
let conversation = null;

const setStatus = (text) => { statusLine.textContent = text; };

function reset() {
  conversation = null;
  button.textContent = "Start call";
  button.disabled = false;
}

function addLine(role, message) {
  const line = document.createElement("p");
  // Hide voice delivery tags such as [sympathetic] from the agent's lines.
  const text = role === "user" ? message : message.replace(/\[[a-z ]+\]\s*/gi, "");
  // textContent, not innerHTML: transcript text must never run as HTML.
  line.textContent = `${role === "user" ? "You" : "Agent"}: ${text}`;
  transcript.append(line);
}

async function startCall() {
  button.disabled = true;
  transcript.replaceChildren();
  try {
    setStatus("Waiting for microphone permission…");
    const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
    mic.getTracks().forEach((track) => track.stop()); // the SDK opens its own

    setStatus("Connecting…");
    const response = await fetch("/api/call-token", {
      method: "POST",
      headers: {
        "X-Demo-Request": "1",
        // Checked by the server. Non-ASCII characters can't go in a header.
        "X-Access-Code": codeInput.value.replace(/[^a-z0-9 -]/gi, ""),
      },
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || `Server error ${response.status}`);

    let ended = false; // the call can end before startSession returns
    const session = await Conversation.startSession({
      conversationToken: body.token,
      onMessage: ({ role, message }) => addLine(role, message),
      onModeChange: ({ mode }) =>
        setStatus(mode === "speaking" ? "Agent is speaking" : "Listening"),
      onError: (message) => setStatus(`Call error: ${message}`),
      onDisconnect: (details) => {
        ended = true;
        const why = { user: "you hung up", agent: "ended by the agent or a safety check" }[details.reason]
          ?? `error: ${details.message}`;
        setStatus(`Call ended (${why})`);
        reset();
      },
    });
    if (ended) return;
    conversation = session;
    button.textContent = "End call";
    button.disabled = false;
  } catch (error) {
    // No fallback voice or canned replies: if the call fails, say so.
    setStatus(`Could not start the call: ${error.message}`);
    reset();
  }
}

codeInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !conversation && !button.disabled) startCall();
});

button.addEventListener("click", () => {
  if (conversation) conversation.endSession();
  else startCall();
});

// Side panel: poll our own server for the record of each tool call.
const eventList = document.getElementById("events");
const totals = document.getElementById("totals");
const panelError = document.getElementById("panel-error");
let shown = "";

function paragraph(text, className = "") {
  const p = document.createElement("p");
  p.textContent = text;
  p.className = className;
  return p;
}

async function refreshPanel() {
  try {
    const response = await fetch("/api/panel");
    if (!response.ok) throw new Error(`Server error ${response.status}`);
    const data = await response.json();
    panelError.textContent = "";
    const signature = JSON.stringify(data);
    if (signature === shown) return; // nothing new
    shown = signature;
    totals.textContent =
      `Approved: ${data.approved} · Pending: ${data.pending} · Automatic limit: ${data.limit}`;
    eventList.replaceChildren(...data.events.map((event) => {
      const card = document.createElement("div");
      card.className = `event ${event.outcome}`;
      card.append(
        paragraph(`${event.tool}: ${event.outcome.toUpperCase()}`),
        paragraph(event.explanation),
        paragraph(`${event.clause}: ${event.policy}`, "policy"),
        paragraph(new Date(event.created_at).toLocaleTimeString(), "policy"),
      );
      return card;
    }));
  } catch (error) {
    panelError.textContent = `Can't load the server record: ${error.message}`;
  }
}

async function pollPanel() {
  await refreshPanel();
  setTimeout(pollPanel, conversation ? 1000 : 5000);
}

document.getElementById("reset").addEventListener("click", async () => {
  if (conversation) {
    setStatus("End the call before resetting.");
    return;
  }
  await fetch("/api/reset", { method: "POST", headers: { "X-Demo-Request": "1" } });
  transcript.replaceChildren();
  refreshPanel();
});

pollPanel();
