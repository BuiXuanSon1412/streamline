"use strict";

// Moderator controls: the buttons on each message and the panel under the chat.
// The server checks every action; this only decides what to offer.

const TIMEOUT_SECONDS = 600;

function moderatorTools(slug, report) {
  const base = `channels/${encodeURIComponent(slug)}`;
  const panel = el("details", { id: "mod", hidden: true }, el("summary", {}, "Moderation"));
  const body = el("div", {});
  panel.append(body);
  let role = null;
  let exempt = new Set(); // Names that cannot be timed out: yourself and the owner.

  const call = async (path, method, payload) => {
    report("");
    try {
      await api(`${base}${path}`, { method, body: payload, auth: true });
      return true;
    } catch (error) {
      report(error.message);
      return false;
    }
  };

  const button = (label, onClick) => {
    const node = el("button", { type: "button" }, label);
    node.addEventListener("click", onClick);
    return node;
  };

  const messageActions = (message) => {
    if (!role) return null;
    const target = { username: message.user };
    const act = async (...args) => {
      if (await call(...args)) refresh();
    };
    const remove = button("Delete", () => call(`/chat/${message.id}`, "DELETE"));
    if (exempt.has(message.user)) return el("span", { className: "actions" }, remove);
    return el("span", { className: "actions" },
      remove,
      button("Timeout", () => act("/mod/timeout", "POST",
        { ...target, duration_seconds: TIMEOUT_SECONDS })),
      button("Ban", () => act("/mod/ban", "POST", target)));
  };

  const adder = (name, label, onAdd) => {
    const input = el("input", { name, required: true, autocomplete: "off" });
    input.setAttribute("aria-label", label);
    const node = el("form", { className: "adder" }, input, el("button", { type: "submit" }, label));
    node.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (await onAdd(input.value.trim())) refresh();
    });
    return node;
  };

  const listing = (id, title, items, empty) => el("section", { id },
    el("h3", {}, title),
    items.length ? el("ul", {}, ...items) : el("p", { className: "muted" }, empty));

  const entry = (text, label, onRemove) => el("li", {}, el("span", {}, text), " ",
    button(label, async () => {
      if (await onRemove()) refresh();
    }));

  const modes = (channel) => {
    const slow = el("input", {
      type: "number", name: "slow", min: 0, max: 600, value: channel.slow_mode_seconds,
    });
    const followers = el("input", {
      type: "checkbox", name: "followers", checked: channel.followers_only,
    });
    const node = el("form", { id: "mod-modes" },
      el("label", {}, "Slow mode, seconds between messages (0 = off) ", slow),
      el("label", { className: "check" }, followers, " Followers only"),
      el("button", { type: "submit" }, "Save chat modes"));
    node.addEventListener("submit", async (event) => {
      event.preventDefault();
      const saved = await call("", "PATCH",
        { slow_mode_seconds: Number(slow.value), followers_only: followers.checked });
      if (saved) report("Chat modes saved.");
    });
    return node;
  };

  const refresh = async () => {
    if (!tokens.access) return;
    let state;
    let channel;
    let me;
    try {
      [state, channel, me] = await Promise.all(
        [api(`${base}/mod`, { auth: true }), api(base), api("auth/me", { auth: true })]);
    } catch {
      return; // Not signed in any more, or offline: offer nothing new.
    }
    role = state.role;
    exempt = new Set([me.username, channel.owner]);
    panel.hidden = !role;
    if (!role) return;

    const terms = state.banned_terms.map((row) => entry(row.term, "Remove",
      () => call(`/mod/terms/${row.id}`, "DELETE")));
    const bans = state.bans.map((ban) => entry(
      ban.until ? `${ban.username} (until ${new Date(ban.until).toLocaleTimeString()})`
        : `${ban.username} (banned)`,
      "Unban", () => call("/mod/unban", "POST", { username: ban.username })));
    const parts = [
      modes(channel),
      listing("mod-bans", "Banned or timed out", bans, "Nobody."),
      listing("mod-terms", "Blocked terms", terms, "None."),
      adder("term", "Block term", (term) => call("/mod/terms", "POST", { term })),
    ];
    if (role !== "moderator") {
      const people = state.moderators.map((name) => entry(name, "Remove",
        () => call(`/mod/moderators/${encodeURIComponent(name)}`, "DELETE")));
      parts.push(
        listing("mod-people", "Moderators", people, "None yet."),
        adder("username", "Add moderator",
          (username) => call("/mod/moderators", "POST", { username })));
    }
    body.replaceChildren(...parts);
  };

  panel.addEventListener("toggle", () => {
    if (panel.open) refresh(); // Others may have changed things meanwhile.
  });

  return { panel, refresh, messageActions, isModerator: () => Boolean(role) };
}
