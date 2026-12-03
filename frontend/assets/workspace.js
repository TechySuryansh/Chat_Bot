import { $, api, button, closePanel, copy, data, download, errorPanel, field, link, modelChoices, node, pane,
  report, showPanel, state, submitForm } from "./ui.js";
import { extension, rich, sourcesList } from "./rich.js";
import { collectionPanel, libraryPanel, settingsPanel } from "./panels.js";
import { liveVoicePanel } from "./live-voice.js";

const tools = {
  chat: ["Tools", "Use the conversation context"],
  search: ["Web search", "Look up this question on Bing"],
  research: ["Research", "Compare public sources across three searches"],
  analysis: ["Data analysis", "Analyze attached structured data"],
  image: ["Create image", "Generate, edit, or vary an image"],
};

const actions = { refreshSidebar, startChat, openArtifact, uploadFiles, closePanel };

function allowed() {
  return Boolean(state.csrf) && !state.busy;
}

function refreshControls() {
  for (const id of ["new-chat", "search-chats", "archive", "profile", "tool", "model", "voice", "prompt", "send", "temporary"]) {
    $(id).disabled = !allowed();
  }
  $("voice").disabled ||= !(state.liveVoice || "SpeechRecognition" in window || "webkitSpeechRecognition" in window);
  $("attach").disabled = !allowed() || state.temporary;
  $("thread-actions").disabled = !allowed() || !state.thread;
  $("stop").hidden = !state.busy || !state.controller;
  $("send").hidden = !($("stop").hidden);
  for (const target of document.querySelectorAll("[data-panel]")) target.disabled = !allowed();
  $("temporary").setAttribute("aria-pressed", String(state.temporary));
}

function setTitle(value) {
  state.title = value;
  $("title").textContent = value;
}

function drawer(open) {
  const mobile = matchMedia("(max-width: 750px)").matches;
  if (mobile) {
    $("shell").classList.toggle("drawer", open);
    $("scrim").hidden = !open;
  } else {
    $("shell").classList.toggle("collapsed", !open);
    $("scrim").hidden = true;
  }
  $("open-sidebar").setAttribute("aria-expanded", String(open));
}

function useTool(tool) {
  state.tool = tool;
  $("tool-label").textContent = tools[tool][0];
  $("tool").setAttribute("aria-pressed", String(tool !== "chat"));
}

function modelLabel() {
  $("model-label").textContent = modelChoices().find(([id]) => id === state.model)?.[1] || "Auto";
}

function followLatest(force = false) {
  const feed = $("feed");
  if (force || state.follow) feed.scrollTop = feed.scrollHeight;
}

function composerHeight() {
  const prompt = $("prompt");
  prompt.style.height = "auto";
  prompt.style.height = Math.min(prompt.scrollHeight, 208) + "px";
}

function showMessages(show) {
  $("welcome").hidden = show;
  $("messages").hidden = !show;
}

function attachmentRender() {
  const output = $("attachments");
  output.replaceChildren();
  for (const attachment of state.attachments) {
    const tag = node("div", null, "tag");
    if (attachment.media?.startsWith("image/")) {
      const image = node("img");
      image.alt = "";
      image.src = "/api/files/" + attachment.id + "/content";
      tag.append(image);
    }
    tag.append(node("span", attachment.name), button("×", () => {
      state.attachments = state.attachments.filter(item => item.id !== attachment.id);
      attachmentRender();
    }, "icon small"));
    output.append(tag);
  }
  output.hidden = !state.attachments.length;
}

function startChat({ project = null, assistant = null, temporary = false } = {}) {
  if (!allowed()) return;
  closePanel();
  state.thread = null;
  state.retry = null;
  state.project = project;
  state.assistant = assistant;
  state.model = assistant?.model || state.prefs.model || "auto";
  modelLabel();
  state.temporary = temporary;
  state.messages = [];
  state.attachments = [];
  state.follow = true;
  $("prompt").value = "";
  composerHeight();
  attachmentRender();
  useTool("chat");
  setTitle(temporary ? "Temporary conversation" : assistant?.name || project?.name || "New conversation");
  $("welcome-copy").textContent = temporary
    ? "History and personalization are off for this conversation."
    : assistant?.description || (project ? "Work with this project’s conversations and files." : "A space for questions, ideas, and getting things done.");
  renderSuggestions(assistant);
  $("messages").replaceChildren();
  showMessages(false);
  if (matchMedia("(max-width: 750px)").matches) drawer(false);
  refreshControls();
  report(temporary ? "Temporary chats are sent to your selected AI provider." : "");
  $("prompt").focus();
}

function renderSuggestions(assistant) {
  if (!assistant) {
    $("suggestions").replaceChildren(...defaultSuggestions.map(item => item.cloneNode(true)));
  } else {
    $("suggestions").replaceChildren(...assistant.starters.map(text => {
      const element = node("button", text);
      element.type = "button";
      element.dataset.suggestion = text;
      return element;
    }));
  }
}

function groupLabel(item) {
  if (item.pinned) return "Pinned";
  const updated = new Date(item.updated);
  const now = new Date();
  if (updated.toDateString() === now.toDateString()) return "Today";
  if (now.getTime() - updated.getTime() < 7 * 86400000) return "Previous 7 days";
  return updated.toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

function renderSidebar() {
  const list = $("history");
  list.replaceChildren();
  let group = "";
  for (const item of state.history) {
    const category = groupLabel(item);
    if (category !== group) {
      list.append(node("p", category));
      group = category;
    }
    const entry = button(item.title, () => selectConversation(item), "thread");
    entry.title = item.title;
    if (item.id === state.thread) entry.setAttribute("aria-current", "true");
    list.append(entry);
  }
  if (!state.history.length) list.append(node("p", state.csrf ? "No saved conversations yet." : "Sign in to see your conversations."));
  $("project-list").replaceChildren(...(state.projects.length ? [
    node("p", "Your projects"),
    ...state.projects.slice(0, 8).map(project => button("▱ " + project.name, () => projectPanel(project), "thread")),
  ] : []));
}

async function refreshSidebar() {
  try {
    [state.history, state.projects, state.assistants] = await Promise.all([
      data("/api/conversations"), data("/api/projects"), data("/api/assistants"),
    ]);
    renderSidebar();
  } catch (error) {
    report(error.message, true);
  }
}

async function selectConversation(item) {
  if (!allowed()) return;
  closePanel();
  state.busy = true;
  refreshControls();
  report("Loading conversation…");
  try {
    const history = await data("/api/conversations/" + item.id);
    state.thread = item.id;
    state.project = state.projects.find(project => project.id === item.project) || null;
    state.assistant = state.assistants.find(assistant => assistant.id === item.assistant) || null;
    state.model = state.assistant?.model || state.prefs.model || "auto";
    modelLabel();
    state.retry = null;
    state.temporary = false;
    state.attachments = [];
    state.messages = history;
    state.follow = true;
    setTitle(item.title);
    $("messages").replaceChildren(...history.map((row, index) => renderMessage(row, index)));
    showMessages(Boolean(history.length));
    followLatest(true);
    attachmentRender();
    renderSidebar();
    report();
    if (matchMedia("(max-width: 750px)").matches) drawer(false);
  } catch (error) {
    report(error.message, true);
  } finally {
    state.busy = false;
    refreshControls();
  }
}

function messageOptions(row, index) {
  const menu = node("div", null, "options");
  menu.append(button("Copy message", () => copy(row.text).then(() => { closePanel(); report("Copied."); })));
  menu.append(button("Download text", () => download("nexa-message.md", row.text)));
  if (row.role === "assistant") {
    menu.append(button("Read aloud", () => { closePanel(); speak(row.text); }));
    menu.append(button("Continue response", () => {
      closePanel();
      $("prompt").value = "Continue your previous response from where you stopped.";
      $("composer").requestSubmit();
    }));
    if (state.thread) menu.append(button("Change model and regenerate", () => openModel(() => regenerate(index))));
  }
  if (state.thread) {
    menu.append(button("Branch into a new conversation", () => newBranch(index)));
    menu.append(button("Share this conversation", () => shareConversation()));
  }
  showPanel("Message actions", menu);
}

function renderMessage(row, index) {
  const article = node("article", null, "message " + row.role);
  const label = node("p", null, "message-label");
  if (row.role === "assistant") label.append(node("span", "✳", "mark"));
  label.append(node("span", row.role === "assistant" ? (row.model || "Nexa") : "You"));
  if (row.status === "interrupted") label.append(node("span", "· Partial reply"));
  const output = node("div", null, "message-body");
  const controls = node("div", null, "message-actions");
  article.append(label, output);
  if (row.role === "assistant") rich(output, row.text, actions);
  else output.textContent = row.text;
  if (row.sources?.length) article.append(sourcesList(row.sources));
  if (state.session) {
    controls.append(button("Copy", () => copy(row.text).then(() => report("Copied.")), "action"));
    if (row.role === "assistant" && state.thread) {
      controls.append(button("Regenerate", () => regenerate(index), "action"));
      if (row.id) {
        for (const [caption, score] of [["Like", 1], ["Dislike", -1]]) {
          const vote = button(caption, async () => {
            try {
              row.feedback = row.feedback === score ? 0 : score;
              await data("/api/messages/" + row.id + "/feedback", { method: "POST", json: { value: row.feedback } });
              for (const candidate of controls.querySelectorAll("[data-vote]")) {
                candidate.setAttribute("aria-pressed", String(Number(candidate.dataset.vote) === row.feedback));
              }
            } catch (error) {
              report(error.message, true);
            }
          }, "action");
          vote.dataset.vote = score;
          vote.setAttribute("aria-pressed", String(row.feedback === score));
          controls.append(vote);
        }
      }
    } else if (row.role === "user" && state.thread) {
      controls.append(button("Edit", () => {
        const form = node("form");
        const [wrapper, input] = field("Message", { type: "textarea", value: row.text, required: true, max: 8000 });
        form.append(wrapper);
        submitForm(form, "Resubmit in a new branch", async () => {
          await newBranch(index, true);
          $("prompt").value = input.value;
          $("composer").requestSubmit();
        });
        showPanel("Edit message", form);
      }, "action"));
    }
    controls.append(button("More", () => messageOptions(row, index), "action"));
    article.append(controls);
  }
  return article;
}

async function newBranch(index, exclude = false) {
  if (!allowed() || !state.thread) return;
  try {
    const { id } = await data("/api/conversations/" + state.thread + "/branch", {
      method: "POST", json: { through: index, exclude_selected: exclude },
    });
    await refreshSidebar();
    const item = state.history.find(entry => entry.id === id) || { id, title: "New branch", project: state.project?.id };
    await selectConversation(item);
  } catch (error) {
    report(error.message, true);
    throw error;
  }
}

async function regenerate(index) {
  const position = state.messages.slice(0, index).findLastIndex(item => item.role === "user");
  if (position < 0) return;
  const original = state.messages[position].text;
  const requestedModel = state.model;
  await newBranch(position, true);
  state.model = requestedModel;
  modelLabel();
  $("prompt").value = original;
  $("composer").requestSubmit();
}

async function readEvents(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error("The connection ended early. Retry or continue the partial response.");
      buffer += decoder.decode(value, { stream: true });
      const entries = buffer.split("\n\n");
      buffer = entries.pop();
      for (const entry of entries) {
        if (!entry.startsWith("data: ")) continue;
        const item = entry.slice(6);
        if (item === "[DONE]") return;
        onEvent(JSON.parse(item));
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function appendRow(row, placeholder) {
  state.messages.push(row);
  const element = renderMessage(row, state.messages.length - 1);
  if (placeholder) placeholder.replaceWith(element);
  else $("messages").append(element);
  return element;
}

async function send(event) {
  event.preventDefault();
  const text = $("prompt").value.trim();
  if (!allowed() || !text) return;
  const selectedTool = state.tool;
  state.busy = true;
  state.controller = new AbortController();
  refreshControls();
  $("prompt").value = "";
  composerHeight();
  report(selectedTool === "image" ? "Generating image…" : "Preparing your reply…");
  showMessages(true);
  const prior = state.messages.slice(-12).map(item => ({ role: item.role, text: item.text.slice(0, 4000) }));
  const retry = state.retry?.text === text && state.retry?.thread === state.thread ? state.retry.id : null;
  const sent = retry ? state.messages.at(-1) : { role: "user", text };
  state.retry = null;
  if (!retry) appendRow(sent);

  const reply = { role: "assistant", text: "", sources: [], model: "Nexa", status: "complete" };
  const pending = renderMessage(reply, state.messages.length);
  const body = pending.querySelector(".message-body");
  pending.querySelector(".message-actions")?.remove();
  const loading = node("div", null, "loading");
  loading.setAttribute("aria-label", "Waiting for a reply");
  loading.append(node("i"), node("i"));
  body.append(loading);
  $("messages").append(pending);
  state.follow = true;
  followLatest(true);
  let notice = "";
  let replyFrame = null;
  try {
    if (selectedTool === "image") {
      const image = await data("/api/images/generate", {
        method: "POST", signal: state.controller.signal,
        json: { prompt: text, aspect: state.aspect, source: state.attachments.find(item => item.media.startsWith("image/"))?.id || null },
      });
      reply.text = "![Generated image](/api/files/" + image.id + "/content)";
      reply.model = "Nexa Images";
    } else {
      const response = await api("/api/chat", {
        method: "POST", signal: state.controller.signal,
        json: {
          message: text, thread: state.thread, retry_message: retry, project: state.project?.id || null,
          assistant: state.assistant?.id || null, temporary: state.temporary,
          model: state.model, effort: state.effort, tool: selectedTool,
          attachments: state.attachments.map(item => item.id), history: state.temporary ? prior : [],
        },
      });
      await readEvents(response, update => {
        if (update.type === "thread") {
          if (!state.thread) setTitle(text.replace(/\s+/g, " ").slice(0, 70));
          state.thread = update.id;
          sent.id = update.message_id;
        } else if (update.type === "model") {
          reply.model = update.label;
          reply.id = update.message_id;
          pending.querySelector(".message-label span:last-child").textContent = update.label;
          notice = update.fallback ? "Used " + update.label + " after the first model failed." : "";
          report(notice || (state.effort === "high" || state.effort === "extra-high" ? "Reasoning…" : "Generating reply…"));
        } else if (update.type === "status") {
          notice = update.text;
          report(notice);
        } else if (update.type === "sources") {
          reply.sources = update.items;
          pending.append(sourcesList(update.items));
        } else if (update.type === "text") {
          reply.text += update.text;
          replyFrame ??= requestAnimationFrame(() => {
            replyFrame = null;
            rich(body, reply.text, actions, { streaming: true });
            followLatest();
          });
        } else if (update.type === "complete") {
          reply.id = update.id;
          reply.status = update.partial ? "interrupted" : "complete";
        } else if (update.type === "error") {
          throw new Error(update.text);
        }
      });
    }
    if (!reply.text) throw new Error("Nexa returned an empty reply.");
    report(notice);
    state.attachments = [];
    if (state.readVoiceReply) speak(reply.text);
  } catch (error) {
    reply.status = "interrupted";
    if (!reply.text && sent.id) state.retry = { text, id: sent.id, thread: state.thread };
    report(error.name === "AbortError" ? "Response stopped." : error.message, error.name !== "AbortError");
    $("prompt").value = reply.text ? "" : text;
    composerHeight();
  } finally {
    if (replyFrame !== null) cancelAnimationFrame(replyFrame);
    if (reply.text) appendRow(reply, pending);
    else {
      pending.remove();
      if (reply.sources.length) $("messages").append(sourcesList(reply.sources));
    }
    state.controller = null;
    state.readVoiceReply = false;
    state.busy = false;
    refreshControls();
    attachmentRender();
    followLatest();
    if (state.thread) refreshSidebar();
    $("prompt").focus({ preventScroll: true });
  }
}

async function uploadFiles(files) {
  if (!allowed() || state.temporary || !files.length) return;
  state.busy = true;
  refreshControls();
  try {
    const remaining = 8 - state.attachments.length;
    if (remaining <= 0) throw new Error("Remove an attachment before adding another.");
    for (const file of [...files].slice(0, remaining)) {
      const url = "/api/files/upload" + (state.project ? "?project=" + state.project.id : "");
      if (file.size > 8 * 1024 * 1024) throw new Error(file.name + " is larger than 8 MB.");
      const item = await new Promise((resolve, reject) => {
        const uploader = new XMLHttpRequest();
        uploader.open("POST", url);
        uploader.setRequestHeader("Content-Type", "application/octet-stream");
        uploader.setRequestHeader("X-CSRF-Token", state.csrf);
        uploader.setRequestHeader("X-Document-Name", encodeURIComponent(file.name));
        uploader.responseType = "json";
        uploader.timeout = 50_000;
        uploader.upload.onprogress = event => report(event.lengthComputable
          ? "Uploading " + file.name + " · " + Math.round(event.loaded / event.total * 100) + "%"
          : "Uploading " + file.name + "…");
        uploader.upload.onload = () => report("Reading " + file.name + "…");
        uploader.onload = () => uploader.status >= 200 && uploader.status < 300
          ? resolve(uploader.response) : reject(new Error(uploader.response?.detail || "Upload did not complete."));
        uploader.onerror = uploader.ontimeout = () => reject(new Error("Upload connection was interrupted."));
        uploader.send(file);
      });
      state.attachments.push(item);
    }
    report("Attachments ready.");
  } catch (error) {
    report(error.message, true);
  } finally {
    state.busy = false;
    refreshControls();
    attachmentRender();
    $("prompt").focus();
  }
}

function openModel(after) {
  const layout = node("div", null, "options");
  for (const item of modelChoices()) {
    const [id, title, locked] = item;
    const option = button(title, () => {
      state.model = id;
      modelLabel();
      closePanel();
      after?.();
    });
    option.disabled = Boolean(locked);
    const description = {
      auto: "Route based on the request and configured capabilities",
      instant: "Prioritize response speed",
      thinking: "Prioritize reasoning and coding",
      pro: "Prefer the strongest configured model",
    }[id] || state.models.find(model => model.key === id)?.description;
    if (description) option.append(node("small", description));
    layout.append(option);
  }
  const [label, input] = field("Reasoning effort for supported models", {
    type: "select", choices: [["low", "Low"], ["medium", "Medium"], ["high", "High"], ["extra-high", "Extra high"]], value: state.effort,
  });
  input.onchange = () => { state.effort = input.value; };
  layout.append(label);
  showPanel("Choose a model", layout);
}

function toolPanel() {
  const layout = node("div", null, "options");
  for (const [id, [text, description]] of Object.entries(tools)) {
    const item = button(id === "chat" ? "Chat" : text, () => {
      useTool(id);
      if (id !== "image") closePanel();
      else imageOptions();
    });
    item.disabled = (id === "image" && (!state.imageGeneration || state.temporary))
      || (state.assistant && ["search", "research", "analysis"].includes(id) && !state.assistant.tools.includes(id));
    item.append(node("small", item.disabled && id === "image"
      ? (state.temporary ? "Available in regular chats" : "Configure a Gemini image model")
      : id === "search" ? "Look up this question on " + (state.searchProvider || "Bing") : description));
    layout.append(item);
  }
  layout.append(button("Attach an existing library file", () => libraryPanel(actions, true)));
  showPanel("Tools", layout);
}

function imageOptions() {
  const form = node("form");
  const [label, select] = field("Aspect ratio", { type: "select", choices: ["1:1", "4:3", "3:4", "16:9", "9:16"], value: state.aspect });
  form.append(label, pane("Attach an existing image to edit it or create a variation."));
  submitForm(form, "Use image generation", async () => {
    state.aspect = select.value;
    closePanel();
    $("prompt").focus();
  });
  showPanel("Image generation", form);
}

async function shareConversation() {
  if (!state.thread) return;
  const layout = node("div", null, "panel-grid");
  layout.append(pane("Create a read-only snapshot. Anyone with the link can read its messages for seven days."));
  layout.append(button("Create shared link", async () => {
    try {
      const result = await data("/api/conversations/" + state.thread + "/share", { method: "POST" });
      const url = new URL(result.path, window.location.origin).href;
      const [label, input] = field("Share link", { value: url, max: 300 });
      input.readOnly = true;
      layout.replaceChildren(label, button("Copy link", () => copy(url).then(() => report("Share link copied."))));
    } catch (error) {
      errorPanel(error);
    }
  }, "primary"));
  layout.append(button("Revoke all links for this conversation", async () => {
    await api("/api/conversations/" + state.thread + "/share", { method: "DELETE" });
    closePanel();
    report("Shared links revoked.");
  }));
  showPanel("Share conversation", layout);
}

function threadOptions() {
  const thread = state.history.find(item => item.id === state.thread) || { id: state.thread, title: state.title };
  const layout = node("div", null, "options");
  const update = async changes => {
    try {
      await api("/api/conversations/" + thread.id, { method: "PATCH", json: changes });
      await refreshSidebar();
      closePanel();
      if (changes.archived) startChat();
      if (changes.title) setTitle(changes.title);
      if ("project" in changes) state.project = state.projects.find(item => item.id === changes.project) || null;
    } catch (error) {
      errorPanel(error);
    }
  };
  layout.append(button("Rename", () => {
    const form = node("form");
    const [label, input] = field("Conversation title", { value: thread.title, required: true, max: 90 });
    form.append(label);
    submitForm(form, "Rename", () => update({ title: input.value }));
    showPanel("Rename conversation", form);
  }));
  layout.append(button(thread.pinned ? "Unpin" : "Pin", () => update({ pinned: !thread.pinned })));
  layout.append(button("Archive", () => update({ archived: true })));
  layout.append(button("Move to project", () => {
    const form = node("form");
    const [label, select] = field("Project", {
      type: "select", choices: [["", "No project"], ...state.projects.map(item => [item.id, item.name])], value: state.project?.id || "",
    });
    form.append(label);
    submitForm(form, "Move conversation", () => update({ project: select.value || null }));
    showPanel("Move to project", form);
  }));
  layout.append(button("Share", shareConversation));
  layout.append(button("Export Markdown", () => download("nexa-conversation.md",
    "# " + state.title + "\n\n" + state.messages.map(item => "## " + item.role + "\n\n" + item.text).join("\n\n"))));
  const remove = button("Delete", () => confirmAction("Delete conversation?", "Its messages and shared links will be removed.", async () => {
    await api("/api/conversations/" + thread.id, { method: "DELETE" });
    startChat();
    await refreshSidebar();
    report("Conversation deleted.");
  }));
  remove.classList.add("danger");
  layout.append(remove);
  showPanel("Conversation actions", layout);
}

function confirmAction(title, description, action) {
  const panel = node("div", null, "panel-grid");
  panel.append(pane(description), button("Cancel", closePanel));
  panel.append(button("Confirm deletion", async () => {
    try {
      await action();
    } catch (error) {
      errorPanel(error);
    }
  }, "primary"));
  showPanel(title, panel);
}

function conversationSearch({ archived = false, project = null } = {}) {
  let timeout;
  let revision = 0;
  let cursor = 0;
  const panel = node("div", null, "panel-grid");
  const [label, input] = field("Search by title or message", { type: "search", max: 160 });
  const output = node("div", null, "panel-grid");
  const more = button("Load more", () => load(true));
  more.hidden = true;
  panel.append(label);
  if (project) panel.append(button("New conversation in " + project.name, () => startChat({ project }), "primary"));
  panel.append(output, more);
  const load = async (append = false) => {
    const current = ++revision;
    if (!append) cursor = 0;
    const params = new URLSearchParams({ q: input.value.trim(), archived: String(archived) });
    if (project) params.set("project", project.id);
    if (cursor) params.set("offset", cursor);
    try {
      const results = await data("/api/conversations?" + params);
      if (current !== revision) return;
      if (!append) output.replaceChildren();
      if (!results.length && !append) output.append(pane("No conversations found."));
      for (const item of results) {
        const row = node("div", null, "panel-row");
        row.append(button(item.title, () => selectConversation(item), "thread"));
        if (archived) row.append(button("Restore", async () => {
          await api("/api/conversations/" + item.id, { method: "PATCH", json: { archived: false } });
          await refreshSidebar();
          load();
        }));
        output.append(row);
      }
      cursor += results.length;
      more.hidden = results.length < 50;
    } catch (error) {
      if (current === revision) output.replaceChildren(pane(error.message));
    }
  };
  input.oninput = () => { clearTimeout(timeout); timeout = setTimeout(load, 220); };
  showPanel(project?.name || (archived ? "Archived conversations" : "Search conversations"), panel);
  input.focus();
  load();
}

function projectPanel(project) {
  conversationSearch({ project });
}

function speak(text) {
  if (!window.speechSynthesis) return report("Read aloud is unavailable in this browser.", true);
  if (window.speechSynthesis.speaking) {
    window.speechSynthesis.cancel();
    return;
  }
  const utterance = new SpeechSynthesisUtterance(text.slice(0, 20_000));
  const preferred = window.speechSynthesis.getVoices().find(voice => voice.voiceURI === state.prefs.voice);
  if (preferred) utterance.voice = preferred;
  window.speechSynthesis.speak(utterance);
}

function voicePanel() {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition && state.liveVoice) return liveVoicePanel();
  if (!Recognition) return report("Voice input is unavailable in this browser.", true);
  const panel = node("div", null, "panel-grid");
  const orb = node("div", null, "voice-orb");
  orb.hidden = true;
  const status = pane("Start recording to allow your browser’s speech service to transcribe.");
  const recognition = new Recognition();
  recognition.interimResults = true;
  recognition.lang = navigator.language;
  recognition.onstart = () => { orb.hidden = false; status.textContent = "Listening…"; };
  recognition.onend = () => { orb.hidden = true; };
  recognition.onerror = () => { status.textContent = "Microphone or speech recognition unavailable."; };
  let transcript = "";
  recognition.onresult = event => {
    transcript = [...event.results].map(result => result[0].transcript).join(" ");
    status.textContent = transcript || "Listening…";
  };
  $("panel").addEventListener("close", () => recognition.abort(), { once: true });
  const [voiceLabel, voiceReply] = field("Send the transcription and read the reply aloud", { type: "checkbox", value: false });
  panel.append(orb, status, voiceLabel);
  if (state.liveVoice) panel.append(button("Open real-time Gemini voice", () => {
    recognition.abort();
    liveVoicePanel();
  }));
  panel.append(button("Start recording", () => {
    try { recognition.start(); } catch { status.textContent = "Recording is already active."; }
  }, "primary"));
  panel.append(button("Stop recording", () => recognition.stop()));
  if (window.speechSynthesis?.speaking) panel.append(button("Stop spoken reply", () => window.speechSynthesis.cancel()));
  panel.append(button("Use transcription", () => {
    if (!transcript) { status.textContent = "Record a message first."; return; }
    $("prompt").value = transcript;
    composerHeight();
    closePanel();
    $("prompt").focus();
    if (voiceReply.checked) {
      state.readVoiceReply = true;
      $("composer").requestSubmit();
    }
  }));
  showPanel("Voice input", panel);
}

function openArtifact(record = { name: "Untitled artifact", language: "html", content: "" }) {
  if (!state.session) return;
  let item = record;
  $("artifact").hidden = false;
  $("shell").classList.add("with-artifact");
  $("artifact-title").textContent = item.name;
  closePanel();
  const section = $("artifact-body");
  const form = node("form", null, "form-stack");
  const [nameLabel, name] = field("Artifact name", { value: item.name, required: true });
  const [languageLabel, language] = field("Language", {
    type: "select", choices: [...new Set(["html", "css", "javascript", "typescript", "python", "json", "markdown", "text", item.language])],
    value: item.language,
  });
  const [contentLabel, content] = field("Code", { type: "textarea", value: item.content, max: 100_000, required: true });
  const bar = node("div", null, "panel-actions");
  const outcome = node("p");
  const preview = node("iframe");
  preview.title = "Sandboxed HTML preview";
  preview.setAttribute("sandbox", item.language === "javascript" ? "allow-scripts" : "");
  preview.hidden = true;
  function versionOptions() {
    if (!item.versions?.length) return;
    const [label, select] = field("Version history", {
      type: "select", choices: item.versions.map((_, index) => [String(index), "Version " + (index + 1)]),
      value: String(item.versions.length - 1),
    });
    select.onchange = () => {
      const current = item.versions[Number(select.value)];
      language.value = current.language;
      content.value = current.content;
    };
    section.prepend(label);
  }
  bar.append(button("Copy code", () => copy(content.value).then(() => report("Code copied."))));
  bar.append(button("Download", () => download("nexa-artifact." + extension(language.value), content.value)));
  bar.append(button("Live preview", () => {
    if (!item.id || !["html", "javascript"].includes(item.language)) {
      outcome.textContent = "Save an HTML or JavaScript artifact to run its preview.";
      return;
    }
    preview.src = "/api/artifacts/" + item.id + "/preview";
    preview.hidden = false;
  }));
  bar.append(button("Full screen", () => $("artifact").classList.toggle("full")));
  form.append(nameLabel, languageLabel, contentLabel, bar, outcome);
  submitForm(form, "Save version", async () => {
    item = await data("/api/artifacts" + (item.id ? "/" + item.id : ""), {
      method: item.id ? "PUT" : "POST",
      json: { name: name.value, language: language.value, content: content.value },
    });
    openArtifact(item);
    report("Artifact saved.");
  });
  section.replaceChildren(form, preview);
  versionOptions();
}

function emailPanel(action) {
  const form = node("form");
  const heading = { login: "Sign in with email", register: "Create an account", forgot: "Reset your password", reset: "Choose a new password" };
  const [emailLabel, email] = field("Email", { type: "email", max: 254, required: true });
  const [nameLabel, name] = field("Name", { required: true });
  const [passwordLabel, password] = field("Password", { type: "password", max: 256, required: true });
  if (action !== "reset") form.append(emailLabel);
  if (action === "register") form.append(nameLabel);
  if (action !== "forgot") form.append(passwordLabel);
  const outcome = submitForm(form, heading[action], async () => {
    const result = await data("/auth/email/" + action, {
      method: "POST", json: {
        email: email.value, name: name.value, password: password.value, token: resetToken || "",
      },
    });
    if (action === "forgot") {
      outcome.textContent = result.message;
      return;
    }
    closePanel();
    if (action === "reset") {
      resetToken = "";
      window.history.replaceState({}, "", "/");
      report(result.message);
      emailPanel("login");
    } else await initialize();
  });
  if (action === "login") {
    form.append(button("Create an account", () => emailPanel("register")));
    if (state.auth.password_reset) form.append(button("Forgot password?", () => emailPanel("forgot")));
  }
  showPanel(heading[action], form);
}

async function initialize() {
  try {
    state.session = await data("/auth/session");
    state.csrf = state.session.csrf;
  } catch (error) {
    state.session = null;
    state.csrf = "";
    state.auth = error.payload || {};
    $("auth").hidden = false;
    $("local-sign-in").hidden = !state.auth.local_login;
    $("google-sign-in").hidden = !state.auth.google_login;
    $("email-sign-in").hidden = !state.auth.email_login;
    report(error.status === 401 ? "Sign in to use the workspace." : error.message, error.status !== 401);
    refreshControls();
    renderSidebar();
    if (resetToken && state.auth.email_login) emailPanel("reset");
    return;
  }
  $("auth").hidden = true;
  $("suggestions").hidden = false;
  $("account-name").textContent = state.session.name;
  $("account-status").textContent = ({ local: "Local access", google: "Google account", email: "Email account" })[state.session.method] || "Signed in";
  $("avatar").textContent = Array.from(state.session.name)[0]?.toUpperCase() || "N";
  refreshControls();
  report();
  try {
    const [catalog, prefs] = await Promise.all([data("/api/models"), data("/api/preferences")]);
    state.models = catalog.models;
    state.providers = catalog.providers;
    state.imageGeneration = catalog.image_generation;
    state.liveVoice = catalog.live_voice;
    state.searchProvider = catalog.search_provider;
    state.prefs = prefs;
    state.model = prefs.model || "auto";
    document.documentElement.dataset.theme = prefs.theme || "system";
    $("footnote").textContent = "Check important details. Web search sends the current question to " + state.searchProvider + ".";
    refreshControls();
    modelLabel();
  } catch (error) {
    report(error.message, true);
  }
  await refreshSidebar();
}

async function showShare(token) {
  $("composer-area").hidden = true;
  try {
    const shared = await data("/api/share/" + encodeURIComponent(token));
    setTitle(shared.title);
    $("messages").replaceChildren(...shared.messages.map((row, index) => renderMessage(row, index)));
    showMessages(true);
  } catch (error) {
    $("welcome-copy").textContent = error.message;
  }
}

document.addEventListener("nexa:attachments", attachmentRender);
const defaultSuggestions = [...$("suggestions").children];
let resetToken = new URLSearchParams(window.location.hash.slice(1)).get("reset") || "";
if (resetToken) window.history.replaceState({}, "", "/");

$("brand").onclick = () => state.csrf ? startChat() : window.location.assign("/");
$("collapse").onclick = () => drawer(false);
$("open-sidebar").onclick = () => drawer(true);
$("scrim").onclick = () => drawer(false);
$("new-chat").onclick = () => startChat();
$("search-chats").onclick = () => conversationSearch();
$("archive").onclick = () => conversationSearch({ archived: true });
$("profile").onclick = () => settingsPanel(actions, confirmAction);
$("temporary").onclick = () => startChat({ temporary: !state.temporary });
$("thread-actions").onclick = threadOptions;
$("model").onclick = () => openModel();
$("tool").onclick = toolPanel;
$("voice").onclick = voicePanel;
$("attach").onclick = () => $("uploads").click();
$("uploads").onchange = event => { const files = [...event.currentTarget.files]; event.currentTarget.value = ""; uploadFiles(files); };
$("stop").onclick = () => state.controller?.abort();
$("composer").onsubmit = send;
$("prompt").oninput = composerHeight;
$("prompt").onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
};
$("composer").ondragover = event => { event.preventDefault(); if (allowed() && !state.temporary) $("composer").classList.add("drop"); };
$("composer").ondragleave = event => { if (!$("composer").contains(event.relatedTarget)) $("composer").classList.remove("drop"); };
$("composer").ondrop = event => {
  event.preventDefault();
  $("composer").classList.remove("drop");
  uploadFiles(event.dataTransfer.files);
};
$("prompt").onpaste = event => {
  const files = [...event.clipboardData.files].filter(file => file.type.startsWith("image/"));
  if (files.length && !state.temporary) { event.preventDefault(); uploadFiles(files); }
};
$("feed").onscroll = () => {
  const feed = $("feed");
  state.follow = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 85;
  $("scroll-latest").hidden = state.follow || !$("messages").children.length;
};
$("scroll-latest").onclick = () => { state.follow = true; followLatest(true); };
$("suggestions").onclick = event => {
  const chosen = event.target.closest("[data-suggestion]");
  if (!chosen || !allowed()) return;
  $("prompt").value = chosen.dataset.suggestion;
  if (chosen.dataset.tool) useTool(chosen.dataset.tool);
  composerHeight();
  $("prompt").focus();
};
$("local-sign-in").onsubmit = async event => {
  event.preventDefault();
  const outcome = event.target.querySelector("button");
  outcome.disabled = true;
  try {
    await api("/auth/local", { method: "POST", headers: { "Content-Type": "text/plain" }, body: $("local-code").value });
    $("local-code").value = "";
    await initialize();
    $("prompt").focus();
  } catch (error) {
    report(error.message, true);
  } finally {
    outcome.disabled = false;
  }
};
$("email-sign-in").onclick = () => emailPanel("login");
$("panel-close").onclick = closePanel;
$("artifact-close").onclick = () => {
  $("artifact").hidden = true;
  $("artifact").classList.remove("full");
  $("shell").classList.remove("with-artifact");
};
for (const menu of document.querySelectorAll("[data-panel]")) {
  menu.onclick = () => menu.dataset.panel === "library" ? libraryPanel(actions) : collectionPanel(menu.dataset.panel, actions);
}
document.onkeydown = event => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k" && allowed()) {
    event.preventDefault();
    conversationSearch();
  } else if (event.key === "Escape" && $("shell").classList.contains("drawer")) drawer(false);
};
const shared = new URLSearchParams(window.location.search).get("share");
if (shared) showShare(shared);
else initialize();
