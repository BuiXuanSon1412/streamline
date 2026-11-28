"use strict";

// The chat panel of a channel page. Message text only ever reaches the page through
// textContent (see el() in app.js).

const CHAT_KEEP = 300; // Messages kept on the page.

function chatPanel(slug) {
  const list = el("ul", { id: "chat-messages" });
  const notice = el("p", { id: "chat-notice", className: "error" });
  notice.setAttribute("role", "alert");
  const input = el("input", {
    id: "chat-input", maxLength: 500, autocomplete: "off", disabled: true,
    placeholder: "Send a message",
  });
  input.setAttribute("aria-label", "Chat message");
  const send = el("button", { type: "submit", disabled: true }, "Send");
  const composer = tokens.access
    ? el("form", { id: "chat-form" }, input, send)
    : el("p", {}, el("a", { href: "#/login" }, "Log in"), " to chat.");
  const node = el("section", { id: "chat" }, el("h2", {}, "Chat"), list, notice, composer);

  let socket = null;
  let lastId = "";
  let lastSent = "";
  let retryDelay = 1000;
  let retryTimer = null;
  let disposed = false;
  const shown = new Set();

  const canSend = (yes) => {
    input.disabled = !yes;
    send.disabled = !yes;
  };

  const add = (message) => {
    if (shown.has(message.id)) return;
    shown.add(message.id);
    lastId = message.id;
    const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
    const row = el("li", { title: new Date(message.ts).toLocaleTimeString() },
      el("strong", {}, message.user), " ", el("span", {}, message.text));
    row.dataset.id = message.id;
    list.append(row);
    while (list.children.length > CHAT_KEEP) {
      shown.delete(list.firstChild.dataset.id);
      list.firstChild.remove();
    }
    if (atBottom) list.scrollTop = list.scrollHeight;
  };

  const onFrame = (frame) => {
    if (frame.type === "msg") {
      add(frame);
    } else if (frame.type === "notice" && frame.code === "authenticated") {
      canSend(true);
      notice.textContent = "";
    } else if (frame.type === "notice" && frame.code === "history_gap") {
      notice.textContent = "Some older messages were skipped.";
    } else if (frame.type === "error" && frame.code !== "invalid_token") {
      const wait = frame.retry_after ? ` Try again in ${frame.retry_after} s.` : "";
      notice.textContent = frame.message + wait;
      if (!input.value) input.value = lastSent; // Do not lose what was typed.
    }
  };

  const connect = () => {
    if (disposed) return;
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(`${scheme}://${location.host}/ws/chat/${encodeURIComponent(slug)}/`);
    socket.addEventListener("open", () => {
      retryDelay = 1000;
      // First frame: continue right after the newest message already on the page.
      socket.send(JSON.stringify({ type: "resume", last_id: lastId || "0-0" }));
      if (tokens.access) socket.send(JSON.stringify({ type: "auth", token: tokens.access }));
    });
    socket.addEventListener("message", (event) => onFrame(JSON.parse(event.data)));
    socket.addEventListener("close", async (event) => {
      canSend(false);
      if (disposed || event.code === 4004) return;
      if (event.code === 4001) {
        // The access token expired: renew it, or carry on as a reader.
        if (!(await renewTokens().catch(() => false))) {
          tokens.clear();
          renderNav();
          composer.replaceWith(el("p", {}, el("a", { href: "#/login" }, "Log in"), " to chat."));
        }
      } else {
        notice.textContent = "Chat disconnected. Reconnecting…";
      }
      retryTimer = setTimeout(connect, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 10000);
    });
  };

  composer.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!input.value.trim() || socket.readyState !== WebSocket.OPEN) return;
    notice.textContent = "";
    lastSent = input.value;
    socket.send(JSON.stringify({ type: "msg", text: input.value }));
    input.value = "";
  });

  api(`channels/${encodeURIComponent(slug)}/chat?limit=50`)
    .then((messages) => messages.forEach(add))
    .catch(() => {})
    .finally(connect);

  const dispose = () => {
    disposed = true;
    clearTimeout(retryTimer);
    if (socket) socket.close();
  };
  return { node, dispose };
}
