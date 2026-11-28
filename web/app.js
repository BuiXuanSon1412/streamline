"use strict";

// All user-provided text reaches the page through textContent (see el()), never as HTML.

const view = document.getElementById("view");
const nav = document.getElementById("nav");

let cleanups = [];
let renderId = 0; // Lets a slow response notice that the user has navigated away.

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

/* ---------- API ---------- */

const tokens = {
  get access() { return localStorage.getItem("access"); },
  get refresh() { return localStorage.getItem("refresh"); },
  save(data) {
    localStorage.setItem("access", data.access);
    if (data.refresh) localStorage.setItem("refresh", data.refresh);
  },
  clear() {
    localStorage.removeItem("access");
    localStorage.removeItem("refresh");
  },
};

// Kept in localStorage so that several tabs of one browser count as one viewer.
function viewerId() {
  let id = localStorage.getItem("viewer");
  if (!id) {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    id = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    localStorage.setItem("viewer", id);
  }
  return id;
}

function errorText(body, status) {
  const error = body && body.error;
  if (!error) return `Request failed (${status}).`;
  const details = Object.entries(error.details || {})
    .map(([field, messages]) => `${field}: ${[].concat(messages).join(" ")}`);
  return details.length ? details.join("\n") : error.message;
}

async function renewTokens() {
  if (!tokens.refresh) return false;
  const response = await fetch("/api/v1/auth/refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh: tokens.refresh }),
  });
  if (response.ok) tokens.save(await response.json());
  return response.ok;
}

async function api(path, { method = "GET", body, auth = false, retried = false } = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (auth && tokens.access) headers.Authorization = `Bearer ${tokens.access}`;
  const response = await fetch(`/api/v1/${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 401 && auth && !retried && tokens.refresh) {
    if (await renewTokens()) return api(path, { method, body, auth, retried: true });
    tokens.clear();
    renderNav();
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(errorText(data, response.status));
    error.status = response.status;
    throw error;
  }
  return data;
}

/* ---------- Shared pieces ---------- */

function form(fields, submitLabel, onSubmit) {
  const message = el("p", { className: "error" });
  message.setAttribute("role", "alert");
  const inputs = {};
  const rows = fields.map(({ name, label, ...props }) => {
    inputs[name] = el("input", { name, ...props });
    return el("label", {}, label, inputs[name]);
  });
  const button = el("button", { type: "submit" }, submitLabel);
  const node = el("form", {}, ...rows, button, message);
  node.addEventListener("submit", async (event) => {
    event.preventDefault();
    message.textContent = "";
    button.disabled = true;
    try {
      await onSubmit(Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, v.value])));
    } catch (error) {
      message.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  return node;
}

function every(milliseconds, task) {
  const timer = setInterval(() => task().catch(() => {}), milliseconds);
  cleanups.push(() => clearInterval(timer));
}

const unreadBadge = el("span", { className: "badge", hidden: true });

function showUnread(count) {
  unreadBadge.hidden = !count;
  unreadBadge.textContent = String(count);
}

async function refreshUnread() {
  if (!tokens.access) return showUnread(0);
  showUnread((await api("notifications?limit=1", { auth: true })).unread);
}

function renderNav() {
  const links = [el("a", { href: "#/" }, "Live")];
  if (tokens.access) {
    const logout = el("button", { type: "button" }, "Log out");
    logout.addEventListener("click", () => {
      tokens.clear();
      location.hash = "#/";
      render();
    });
    links.push(
      el("a", { href: "#/notifications" }, "Notifications ", unreadBadge),
      el("a", { href: "#/dashboard" }, "My channel"),
      logout);
  } else {
    links.push(el("a", { href: "#/login" }, "Log in"), el("a", { href: "#/register" }, "Register"));
  }
  nav.replaceChildren(...links);
}

/* ---------- Pages ---------- */

const people = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;

let categoryFilter = "";

async function liveList(id) {
  const list = el("div", { className: "cards" });
  const filter = el("input", {
    id: "category-filter", value: categoryFilter, maxLength: 50,
    placeholder: "Filter by category",
  });
  filter.setAttribute("aria-label", "Filter by category");
  const load = async () => {
    const wanted = categoryFilter;
    const query = new URLSearchParams({ limit: "60" });
    if (wanted) query.set("category", wanted);
    const streams = await api(`streams?${query}`);
    if (id !== renderId || wanted !== categoryFilter) return;
    if (!streams.length) {
      list.replaceChildren(el("p", { className: "muted" },
        wanted ? "Nobody is live in this category." : "Nobody is live right now."));
      return;
    }
    list.replaceChildren(...streams.map((channel) =>
      el("a", { className: "card", href: `#/c/${channel.slug}` },
        el("span", { className: "badge" }, "LIVE"),
        el("h3", {}, channel.title || channel.slug),
        el("div", { className: "muted" },
          [channel.owner, channel.category].filter(Boolean).join(" · ")),
        el("div", {}, people(channel.viewers, "viewer")))));
  };
  filter.addEventListener("input", () => {
    categoryFilter = filter.value.trim();
    load().catch(() => {});
  });
  view.replaceChildren(el("h1", {}, "Live now"), el("p", {}, filter), list);
  await load();
  every(5000, load);
}

async function notificationsPage(id) {
  if (!tokens.access) {
    location.hash = "#/login";
    return;
  }
  const list = el("div", { className: "cards single" });
  const markRead = async (body) => {
    const result = await api("notifications/read", { method: "POST", body, auth: true });
    showUnread(result.unread);
  };
  const load = async () => {
    const data = await api("notifications", { auth: true });
    if (id !== renderId) return;
    showUnread(data.unread);
    if (!data.results.length) {
      list.replaceChildren(el("p", { className: "muted" },
        "Nothing yet. Follow a channel to hear when it goes live."));
      return;
    }
    list.replaceChildren(...data.results.map((item) => {
      const link = el("a", {
        className: item.read_at ? "card muted" : "card unread",
        href: `#/c/${item.channel}`,
      },
        el("strong", {}, `${item.channel_title || item.channel} went live`),
        el("div", { className: "muted" }, new Date(item.created_at).toLocaleString()));
      link.addEventListener("click", () => {
        if (!item.read_at) markRead({ ids: [item.id] }).catch(() => {});
      });
      return link;
    }));
  };
  const all = el("button", { type: "button", id: "read-all" }, "Mark all as read");
  all.addEventListener("click", () => markRead({}).then(load).catch(() => {}));
  view.replaceChildren(el("h1", {}, "Notifications"), el("p", {}, all), list);
  await load();
  every(5000, load);
}

function login() {
  view.replaceChildren(el("h1", {}, "Log in"), form(
    [
      { name: "username", label: "Username", required: true, autocomplete: "username" },
      { name: "password", label: "Password", type: "password", required: true,
        autocomplete: "current-password" },
    ],
    "Log in",
    async (values) => {
      tokens.save(await api("auth/token", { method: "POST", body: values }));
      renderNav();
      location.hash = "#/dashboard";
    }));
}

function register() {
  view.replaceChildren(el("h1", {}, "Register"), form(
    [
      { name: "username", label: "Username", required: true, autocomplete: "username" },
      { name: "password", label: "Password (at least 8 characters)", type: "password",
        required: true, autocomplete: "new-password" },
    ],
    "Create account",
    async (values) => {
      await api("auth/register", { method: "POST", body: values });
      tokens.save(await api("auth/token", { method: "POST", body: values }));
      renderNav();
      location.hash = "#/dashboard";
    }));
}

// The key is only ever held in this DOM node; leaving the page discards it.
function keyPanel(key) {
  const server = `rtmp://${location.hostname}:1935/ingest`;
  return el("div", { className: "secret" },
    el("strong", {}, "Your stream key. It is shown only once, so copy it now."),
    el("p", {}, el("code", { id: "stream-key" }, key)),
    el("p", {}, "OBS: server ", el("code", {}, server), ", stream key as above."),
    el("p", {}, "Test broadcaster: ", el("code", {}, `make broadcast STREAM_KEY=${key}`)));
}

async function dashboard(id) {
  if (!tokens.access) {
    location.hash = "#/login";
    return;
  }
  const me = await api("auth/me", { auth: true });
  if (id !== renderId) return;

  if (!me.channel) {
    view.replaceChildren(el("h1", {}, "Create your channel"), form(
      [
        { name: "slug", required: true, pattern: "[a-z0-9][a-z0-9\\-]{2,29}",
          label: "Channel name, used in your link (lowercase letters, digits, hyphens)" },
        { name: "title", label: "Title", maxLength: 140 },
        { name: "category", label: "Category", maxLength: 50 },
      ],
      "Create channel",
      async (values) => {
        const created = await api("channels", { method: "POST", body: values, auth: true });
        await showChannelSettings(created.slug, keyPanel(created.stream_key), renderId);
      }));
    return;
  }
  await showChannelSettings(me.channel, null, id);
}

async function showChannelSettings(slug, secret, id) {
  const channel = await api(`channels/${slug}`);
  if (id !== renderId) return;
  const secretSlot = el("div", {}, secret);
  const saved = el("p", { className: "muted" });

  const settings = form(
    [
      { name: "title", label: "Title", value: channel.title, maxLength: 140 },
      { name: "category", label: "Category", value: channel.category, maxLength: 50 },
    ],
    "Save",
    async (values) => {
      await api(`channels/${slug}`, { method: "PATCH", body: values, auth: true });
      saved.textContent = "Saved.";
    });

  const rotate = el("button", { type: "button" }, "Generate a new stream key");
  rotate.addEventListener("click", async () => {
    if (!confirm("The old key stops working and a running broadcast is disconnected.")) return;
    try {
      const result = await api(`channels/${slug}/stream-key/rotate`,
        { method: "POST", auth: true });
      secretSlot.replaceChildren(keyPanel(result.stream_key));
    } catch (error) {
      secretSlot.replaceChildren(el("p", { className: "error" }, error.message));
    }
  });

  view.replaceChildren(
    el("h1", {}, `Channel ${slug}`),
    el("p", {}, el("a", { href: `#/c/${slug}` }, "Open the public page")),
    secretSlot, settings, saved, rotate);
}

async function channelPage(id, slug) {
  const title = el("h1", {});
  const details = el("p", { className: "muted" });
  const status = el("p", { id: "status" });
  const audience = el("p", { id: "audience" });
  const followButton = el("button", { type: "button", id: "follow", hidden: true });
  const video = el("video", { controls: true, muted: true, autoplay: true, playsInline: true });
  let player = null;
  let playing = null;

  const stop = () => {
    if (player) player.destroy();
    player = null;
    playing = null;
    video.removeAttribute("src");
    video.load();
  };
  cleanups.push(stop);

  const play = (url) => {
    if (playing === url) return;
    stop();
    playing = url;
    if (window.Hls && Hls.isSupported()) {
      player = new Hls();
      player.on(Hls.Events.ERROR, (_event, data) => {
        // The playlist can lag a few seconds behind "live": start over on the next poll.
        if (data.fatal) stop();
      });
      player.loadSource(url);
      player.attachMedia(video);
    } else {
      video.src = url;
    }
    video.play().catch(() => {});
  };

  const path = `channels/${encodeURIComponent(slug)}`;
  let following = false;
  let isLive = false;
  let viewers = 0;
  let followers = 0;
  const showAudience = () => {
    audience.textContent = [
      isLive ? people(viewers, "viewer") : "", people(followers, "follower"),
    ].filter(Boolean).join(" · ");
  };
  const showFollowState = (state) => {
    following = state.following;
    followers = state.follower_count;
    followButton.textContent = following ? "Unfollow" : "Follow";
    followButton.hidden = false;
    showAudience();
  };
  followButton.addEventListener("click", async () => {
    followButton.disabled = true;
    try {
      showFollowState(await api(`${path}/follow`,
        { method: following ? "DELETE" : "POST", auth: true }));
    } catch (error) {
      status.textContent = error.message;
    } finally {
      followButton.disabled = false;
    }
  });
  const heartbeat = async () => {
    if (!isLive) return;
    const result = await api(`${path}/heartbeat`,
      { method: "POST", body: { session_id: viewerId() }, auth: Boolean(tokens.access) });
    viewers = result.viewers;
    showAudience();
  };

  const load = async () => {
    const channel = await api(path);
    if (id !== renderId) return;
    const wentLive = channel.is_live && !isLive;
    isLive = channel.is_live;
    viewers = channel.viewers;
    followers = channel.follower_count;
    showAudience();
    if (wentLive) heartbeat().catch(() => {});
    title.textContent = channel.title || channel.slug;
    details.textContent = [channel.owner, channel.category].filter(Boolean).join(" · ");
    status.textContent = channel.is_live ? "Live" : "Offline. This page updates by itself.";
    if (channel.is_live) play(channel.playback_url);
    else stop();
  };

  const chat = chatPanel(slug);
  cleanups.push(chat.dispose);
  view.replaceChildren(el("div", { className: "stage" },
    el("div", {}, title, details, video, status, audience, followButton),
    chat.node));
  await load();
  every(3000, load);
  every(15000, heartbeat);
  if (tokens.access) {
    const me = await api("auth/me", { auth: true });
    if (id === renderId && me.channel !== slug) {
      showFollowState(await api(`${path}/follow`, { auth: true }));
    }
  }
}

/* ---------- Router ---------- */

async function render() {
  cleanups.forEach((cleanup) => cleanup());
  cleanups = [];
  const id = ++renderId;
  renderNav();
  refreshUnread().catch(() => {});
  const [, page, argument] = location.hash.split("/");
  try {
    if (!page) await liveList(id);
    else if (page === "login") login();
    else if (page === "register") register();
    else if (page === "dashboard") await dashboard(id);
    else if (page === "notifications") await notificationsPage(id);
    else if (page === "c" && argument) await channelPage(id, argument);
    else view.replaceChildren(el("p", {}, "Page not found."));
  } catch (error) {
    if (id === renderId) view.replaceChildren(el("p", { className: "error" }, error.message));
  }
}

setInterval(() => refreshUnread().catch(() => {}), 10000);
window.addEventListener("hashchange", render);
render();
