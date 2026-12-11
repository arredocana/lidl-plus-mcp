"use strict";

const openButton = document.querySelector("#open");
const statusLine = document.querySelector("#status");
const screen = document.querySelector("#screen");
let secret = location.hash.slice(1);
let socket;
let frameUrl;
const keys = new Set(["Backspace", "Delete", "Enter", "Tab", "Escape", "Home", "End",
                      "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]);
const statuses = {
  opening: "Opening accounts.lidl.com on your server…",
  sign_in: "Click the Lidl page and complete sign-in there.",
  linked: "Lidl Plus is connected. You can close this tab and return to your agent.",
  unavailable: "This link has expired or was already opened. Ask your agent for a new link.",
  expired: "The sign-in window expired. Ask your agent for a new link.",
  lidl_rejected: "Lidl refused the browser request. No account session was saved by this attempt.",
  authorization_failed: "Lidl could not complete authorization. Ask for a new link to retry.",
  browser_error: "The server browser could not complete sign-in.",
  cancelled: "The browser session ended.",
};
let finished = false;

history.replaceState(null, "", location.pathname);

function send(payload) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(payload));
}

openButton.addEventListener("click", () => {
  openButton.disabled = true;
  if (!secret) {
    statusLine.textContent = statuses.unavailable;
    return;
  }
  socket = new WebSocket(new URL("/link/socket", location.href).href.replace(/^https:/, "wss:"));
  socket.addEventListener("open", () => {
    socket.send(secret);
    secret = "";
  });
  socket.addEventListener("message", event => {
    if (typeof event.data === "string") {
      const status = JSON.parse(event.data).status;
      statusLine.textContent = statuses[status] || statuses.browser_error;
      if (status !== "sign_in" && status !== "opening") {
        finished = true;
        screen.hidden = true;
        screen.removeAttribute("src");
        if (frameUrl) URL.revokeObjectURL(frameUrl);
      }
      return;
    }
    const previous = frameUrl;
    frameUrl = URL.createObjectURL(event.data);
    screen.src = frameUrl;
    screen.hidden = false;
    if (previous) URL.revokeObjectURL(previous);
  });
  socket.addEventListener("close", () => {
    if (!finished) statusLine.textContent = statuses.cancelled;
    screen.hidden = true;
  });
});

screen.addEventListener("click", event => {
  const box = screen.getBoundingClientRect();
  screen.focus();
  send({type: "click", x: Math.floor(event.offsetX * 900 / box.width),
        y: Math.floor(event.offsetY * 750 / box.height)});
});

screen.addEventListener("wheel", event => {
  event.preventDefault();
  send({type: "scroll", value: Math.round(Math.max(-800, Math.min(800, event.deltaY)))});
}, {passive: false});

screen.addEventListener("keydown", event => {
  if (event.ctrlKey || event.metaKey) {
    if (event.key.toLowerCase() === "a") {
      event.preventDefault();
      send({type: "key", value: "ControlOrMeta+A"});
    }
    return;
  }
  if (event.altKey) return;
  if (keys.has(event.key)) {
    event.preventDefault();
    send({type: "key", value: event.key === "Tab" && event.shiftKey ? "Shift+Tab" : event.key});
  } else if (event.key.length === 1) {
    event.preventDefault();
    send({type: "text", value: event.key});
  }
});

document.addEventListener("paste", event => {
  if (document.activeElement !== screen) return;
  const value = event.clipboardData?.getData("text");
  if (value) {
    event.preventDefault();
    send({type: "text", value: value.slice(0, 512)});
  }
});
