"use strict";

// The chat panel of a channel page. Message text only ever reaches the page through
// textContent (see el() in app.js).

const CHAT_KEEP = 300; // Messages kept on the page.

// Message ids are "<milliseconds>-<sequence>".
function isBefore(a, b) {
  const [aTime, aSequence] = a.split("-").map(Number);
  const [bTime, bSequence] = b.split("-").map(Number);
  return aTime < bTime || (aTime === bTime && aSequence < bSequence);
}

// When a JWT runs out, in Unix seconds (0 if it cannot be read).
function expiryOf(token) {
  try {
    return JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).exp;
  } catch {
    return 0;
  }
}

const expiresSoon = (expiry) => expiry - Date.now() / 1000 < 30;

function chatPanel(slug) {
  const path = `channels/${encodeURIComponent(slug)}/chat`;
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
  const mod = moderatorTools(slug, (text) => { notice.textContent = text; });
  const node = el("div", {},
    el("section", { id: "chat" }, el("h2", {}, "Chat"), list, notice, composer),
    mod.panel);

  let socket = null;
  let lastId = "";
  let lastSent = "";
  let retryDelay = 1000;
  let retryTimer = null;
  let signedInUntil = 0; // Expiry of the token this connection was authenticated with.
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
      el("strong", {}, message.user), " ", el("span", { className: "text" }, message.text),
      mod.messageActions(message));
    row.dataset.id = message.id;
    row.dataset.user = message.user;
    list.append(row);
    while (list.children.length > CHAT_KEEP) {
      shown.delete(list.firstChild.dataset.id);
      list.firstChild.remove();
    }
    if (atBottom) list.scrollTop = list.scrollHeight;
  };

  // Deleted rows stay in `shown`, so a late copy of the message is not shown again.
  const removeRows = (matches) => {
    for (const row of [...list.children]) if (matches(row)) row.remove();
  };

  // Deletions made while disconnected are not replayed: compare with the history.
  const reconcile = async () => {
    const recent = await api(`${path}?limit=100`);
    if (!list.children.length) {
      recent.forEach(add);
      return;
    }
    const kept = new Set(recent.map((message) => message.id));
    const oldest = recent.length ? recent[0].id : "0-0";
    removeRows((row) => !kept.has(row.dataset.id) && !isBefore(row.dataset.id, oldest));
  };

  const NOTICES = {
    banned: "You are banned from this chat.",
    timed_out: "You have been timed out.",
    unbanned: "You can chat again.",
  };

  const onFrame = (frame) => {
    if (frame.type === "msg") {
      add(frame);
    } else if (frame.type === "delete") {
      removeRows((row) => row.dataset.id === frame.id);
    } else if (frame.type === "clear_user") {
      removeRows((row) => row.dataset.user === frame.user);
    } else if (frame.type === "notice" && NOTICES[frame.code]) {
      notice.textContent = NOTICES[frame.code];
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

  const authenticate = () => {
    if (!tokens.access) return;
    signedInUntil = expiryOf(tokens.access);
    socket.send(JSON.stringify({ type: "auth", token: tokens.access }));
  };

  const connect = async () => {
    await reconcile().catch(() => {});
    if (disposed) return;
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(`${scheme}://${location.host}/ws/chat/${encodeURIComponent(slug)}/`);
    socket.addEventListener("open", () => {
      // First frame: continue right after the newest message already on the page.
      socket.send(JSON.stringify({ type: "resume", last_id: lastId || "0-0" }));
      authenticate();
    });
    socket.addEventListener("message", (event) => {
      const frame = JSON.parse(event.data);
      if (frame.type !== "error") retryDelay = 1000; // The connection is doing well.
      onFrame(frame);
    });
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

  composer.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!input.value.trim() || !socket || socket.readyState !== WebSocket.OPEN) return;
    notice.textContent = "";
    lastSent = input.value;
    input.value = "";
    // The server stops accepting messages when the token runs out: renew it first.
    if (expiresSoon(signedInUntil)) {
      if (expiresSoon(expiryOf(tokens.access || ""))) await renewTokens().catch(() => false);
      authenticate();
    }
    socket.send(JSON.stringify({ type: "msg", text: lastSent }));
  });

  // The role first, so that the first messages already carry the moderator buttons.
  mod.refresh().finally(connect);

  const dispose = () => {
    disposed = true;
    clearTimeout(retryTimer);
    if (socket) socket.close();
  };
  return { node, dispose };
}
