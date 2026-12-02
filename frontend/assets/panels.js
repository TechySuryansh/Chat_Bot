import { $, api, button, closePanel, data, errorPanel, field, link, modelChoices, node, pane,
  report, showPanel, state, submitForm } from "./ui.js";

const categories = ["Coding", "Education", "Productivity", "Writing", "Research", "Business", "Data analysis", "Design"];

function row(name, description, controls = []) {
  const element = node("div", null, "panel-row");
  const labels = node("div");
  labels.append(node("strong", name));
  if (description) labels.append(pane(description));
  element.append(labels, ...controls);
  return element;
}

function removePrompt(title, description, action) {
  const contents = node("div", null, "panel-grid");
  contents.append(pane(description), button("Cancel", closePanel), button("Delete", async () => {
    try { await action(); }
    catch (error) { errorPanel(error); }
  }, "primary"));
  showPanel(title, contents);
}

export async function libraryPanel(actions, selecting = false) {
  if (selecting && state.temporary) return report("Temporary conversations do not use stored files.", true);
  showPanel("Library", pane("Loading library…"));
  try {
    const [files, artifacts] = await Promise.all([data("/api/files/list"), data("/api/artifacts")]);
    const contents = node("div", null, "panel-grid");
    contents.append(pane(selecting ? "Choose files to include with your next message." : "Files and artifacts in your account."));
    if (!selecting) {
      const toolbar = node("div", null, "panel-actions");
      toolbar.append(button("Upload file", () => { closePanel(); $("uploads").click(); }),
        button("New artifact", () => actions.openArtifact(), "primary"));
      contents.append(toolbar);
    }
    for (const item of files) {
      const controls = node("div", null, "library-card-actions");
      const url = "/api/files/" + item.id + "/content";
      if (selecting) {
        const attach = button("Attach", () => {
          if (state.attachments.length >= 8) return report("You can attach up to eight files.", true);
          if (state.attachments.some(existing => existing.id === item.id)) return;
          state.attachments.push(item);
          document.dispatchEvent(new Event("nexa:attachments"));
          closePanel();
        });
        attach.disabled = Boolean(item.project && item.project !== state.project?.id);
        controls.append(attach);
      } else {
        if (item.media.startsWith("image/")) {
          const preview = node("img");
          preview.src = url;
          preview.alt = item.name;
          preview.loading = "lazy";
          controls.append(preview);
        }
        controls.append(link("Download", url + "?download=true"));
        controls.append(button("Delete", () => removePrompt("Delete file?", item.name, async () => {
          await api(url, { method: "DELETE" });
          state.attachments = state.attachments.filter(existing => existing.id !== item.id);
          document.dispatchEvent(new Event("nexa:attachments"));
          libraryPanel(actions);
        })));
      }
      const project = state.projects.find(record => record.id === item.project);
      contents.append(row(item.name, Math.max(1, Math.round(item.size / 1024)) + " KB" + (project ? " · " + project.name : ""), [controls]));
    }
    if (!selecting) {
      for (const item of artifacts) {
        contents.append(row(item.name, "Artifact · " + item.language, [
          button("Open", () => actions.openArtifact(item)),
          button("Delete", () => removePrompt("Delete artifact?", item.name, async () => {
            await api("/api/artifacts/" + item.id, { method: "DELETE" });
            libraryPanel(actions);
          })),
        ]));
      }
    }
    if (!files.length && (selecting || !artifacts.length)) contents.append(pane("Your library is empty."));
    showPanel(selecting ? "Attach from library" : "Library", contents);
  } catch (error) {
    errorPanel(error);
  }
}

async function editCollection(kind, item, actions) {
  try {
    const form = node("form");
    const [label, name] = field("Name", { value: item?.name, required: true });
    const [aboutLabel, about] = field("Description", { type: "textarea", value: item?.description, max: 700 });
    const [instructionLabel, instructions] = field("Instructions", { type: "textarea", value: item?.instructions, max: 3000 });
    form.append(label, aboutLabel, instructionLabel);
    let configure;
    if (kind === "projects") {
      const [memoryLabel, memory] = field("Use account memory in this project", { type: "checkbox", value: item?.memory ?? true });
      form.append(memoryLabel);
      configure = () => ({ memory: memory.checked });
    } else {
      const [modelLabel, model] = field("Preferred model", { type: "select", choices: modelChoices(), value: item?.model || "auto" });
      const [categoryLabel, category] = field("Category", { type: "select", choices: categories, value: item?.category || "Productivity" });
      const [visibilityLabel, visibility] = field("Explore visibility", {
        type: "select", choices: [["private", "Your assistants"], ["unlisted", "Show in your Explore view"]],
        value: item?.visibility || "private",
      });
      const [startersLabel, starters] = field("Conversation starters, one per line", {
        type: "textarea", value: item?.starters?.join("\n") || "", max: 1000,
      });
      const tools = [];
      const files = [];
      form.append(modelLabel, categoryLabel, visibilityLabel, startersLabel);
      for (const [value, title] of [["search", "Web search"], ["research", "Research"], ["analysis", "Data analysis"]]) {
        const [wrapper, input] = field("Allow " + title, { type: "checkbox", value: item?.tools?.includes(value) });
        tools.push([value, input]);
        form.append(wrapper);
      }
      const all = await data("/api/files/list");
      const [avatarLabel, avatar] = field("Avatar from library", {
        type: "select", choices: [["", "No avatar"], ...all.filter(file => file.media.startsWith("image/")).map(file => [file.id, file.name])],
        value: item?.avatar || "",
      });
      form.append(avatarLabel);
      for (const file of all.filter(file => !file.project && !file.media.startsWith("image/")).slice(0, 16)) {
        const [wrapper, input] = field("Use " + file.name, { type: "checkbox", value: item?.files?.includes(file.id) });
        files.push([file.id, input]);
        form.append(wrapper);
      }
      configure = () => ({
        model: model.value, category: category.value, visibility: visibility.value, avatar: avatar.value || null,
        starters: starters.value.split("\n").map(line => line.trim()).filter(Boolean),
        tools: tools.filter(([, input]) => input.checked).map(([key]) => key),
        files: files.filter(([, input]) => input.checked).map(([key]) => key),
      });
    }
    submitForm(form, item ? "Save changes" : "Create", async () => {
      await data("/api/" + kind + (item ? "/" + item.id : ""), {
        method: item ? "PUT" : "POST",
        json: { name: name.value, description: about.value, instructions: instructions.value, ...configure() },
      });
      await actions.refreshSidebar();
      collectionPanel(kind, actions);
    });
    showPanel((item ? "Edit " : "Create ") + (kind === "projects" ? "project" : "assistant"), form);
  } catch (error) {
    errorPanel(error);
  }
}

export async function collectionPanel(kind, actions) {
  const title = kind === "projects" ? "Projects" : "Explore assistants";
  showPanel(title, pane("Loading…"));
  try {
    const entries = await data("/api/" + kind);
    const contents = node("div", null, "panel-grid");
    const filters = node("div", null, "panel-actions");
    const list = node("div", null, "panel-grid");
    const [categoryLabel, category] = field("Categories", { type: "select", choices: ["All categories", ...categories], value: "All categories" });
    const [visibilityLabel, visibility] = field("Explore-visible only", { type: "checkbox", value: false });
    filters.append(button(kind === "projects" ? "New project" : "Create assistant", () => editCollection(kind, null, actions), "primary"));
    if (kind === "assistants") filters.append(categoryLabel, visibilityLabel);
    function renderList() {
      list.replaceChildren();
      for (const item of entries.filter(entry => kind === "projects" || (
        (category.value === "All categories" || entry.category === category.value)
        && (!visibility.checked || entry.visibility === "unlisted")
      ))) {
        const primary = button(kind === "projects" ? "Open" : "Start chat",
          () => actions.startChat(kind === "projects" ? { project: item } : { assistant: item }));
        const edit = button("Edit", () => editCollection(kind, item, actions));
        const erase = button("Delete", () => removePrompt("Delete " + item.name + "?", kind === "projects"
          ? "Conversations and files will return to your workspace." : "Existing conversations will remain.", async () => {
          await api("/api/" + kind + "/" + item.id, { method: "DELETE" });
          await actions.refreshSidebar();
          collectionPanel(kind, actions);
        }));
        const element = row(item.name, item.description || item.category, [primary, edit, erase]);
        if (item.avatar) {
          const avatar = node("img");
          avatar.src = "/api/files/" + item.avatar + "/content";
          avatar.alt = "";
          element.prepend(avatar);
        }
        list.append(element);
      }
      if (!list.children.length) list.append(pane(kind === "projects" ? "No projects yet." : "No assistants in this category."));
    }
    category.onchange = renderList;
    visibility.onchange = renderList;
    contents.append(filters, list);
    renderList();
    showPanel(title, contents);
  } catch (error) {
    errorPanel(error);
  }
}

async function memorySettings(container) {
  const items = await data("/api/memories");
  const form = node("form");
  const [nameLabel, name] = field("Memory name", { required: true });
  const [valueLabel, value] = field("What should Nexa remember?", { type: "textarea", required: true, max: 500 });
  let selected;
  form.append(nameLabel, valueLabel);
  submitForm(form, "Save memory", async () => {
    await api("/api/memories" + (selected ? "/" + selected : ""), {
      method: selected ? "PUT" : "POST", json: { name: name.value, value: value.value },
    });
    memorySettings(container);
  });
  const list = node("div", null, "panel-grid");
  if (!items.length) list.append(pane("No approved memories."));
  for (const item of items) {
    list.append(row(item.name, item.value, [
      button("Edit", () => { selected = item.id; name.value = item.name; value.value = item.value; name.focus(); }),
      button("Delete", () => removePrompt("Delete memory?", item.name, async () => {
        await api("/api/memories/" + item.id, { method: "DELETE" });
        closePanel();
        await settingsPanel({}, null, "Memory");
      })),
    ]));
  }
  if (items.length) list.append(button("Clear all memories", () => removePrompt("Clear memory?", "Delete all of the memories you approved.", async () => {
    await api("/api/memories", { method: "DELETE" });
    closePanel();
    await settingsPanel({}, null, "Memory");
  })));
  const [switchLabel, useMemory] = field("Use approved memories in eligible conversations", { type: "checkbox", value: state.prefs.memory });
  useMemory.onchange = async () => {
    state.prefs = await data("/api/preferences", { method: "PATCH", json: { memory: useMemory.checked } });
  };
  container.replaceChildren(switchLabel, list, node("hr", null, "panel-break"), form);
}

async function usageSettings(container) {
  const usage = await data("/api/usage");
  const table = node("div", null, "panel-grid");
  table.append(row("Today", usage.daily.requests + " requests · $" + usage.daily.cost.toFixed(4) + " estimated"));
  table.append(row("Last 30 days", usage.monthly.requests + " requests · " + usage.monthly.input.toLocaleString()
    + " input tokens · " + usage.monthly.output.toLocaleString() + " output tokens · " + usage.monthly.failed + " failed"));
  for (const item of usage.recent.slice(0, 15)) {
    table.append(row(item.model, item.input + " in · " + item.output + " out · " + item.milliseconds
      + " ms · " + item.status + (item.cost == null ? " · Price unavailable" : " · $" + item.cost.toFixed(4))));
  }
  const form = node("form");
  const [label, budget] = field("Daily budget in USD (leave blank for no cap)", { type: "number", value: state.prefs.budget });
  budget.min = "0";
  budget.max = "1000";
  budget.step = "0.01";
  form.append(label);
  submitForm(form, "Save budget", async () => {
    state.prefs = await data("/api/preferences", { method: "PATCH", json: { budget: budget.value === "" ? null : Number(budget.value) } });
    report("Budget saved.");
  });
  container.replaceChildren(table, form);
}

async function providersSettings(container) {
  const list = node("div", null, "panel-grid");
  for (const provider of state.providers) {
    const detail = provider.configured ? provider.registered_models + " registered models" : "Set " + provider.credential + " on the server";
    const discover = button("Discover models", async () => {
      try {
        const models = await data("/api/models/" + provider.key + "/discover");
        const output = node("div", null, "panel-grid");
        output.append(pane("Add supported model IDs to NEXA_MODELS_JSON on the server."));
        for (const model of models) output.append(row(model, ""));
        if (!models.length) output.append(pane("This provider has no discoverable models."));
        showPanel(provider.label + " models", output);
      } catch (error) {
        errorPanel(error);
      }
    });
    discover.disabled = !provider.configured;
    list.append(row(provider.label, detail, [discover]));
  }
  container.replaceChildren(list);
}

export async function settingsPanel(actions, confirmAction, initial = "General") {
  const outer = node("div", null, "panel-grid");
  const labels = ["General", "Appearance", "Instructions", "Memory", "AI models", "Voice", "Data controls", "Connected services", "Security", "Usage"];
  const nav = node("div", null, "pill-list");
  const content = node("div", null, "panel-grid");
  outer.append(nav, content);
  const activate = async section => {
    for (const option of nav.children) option.setAttribute("aria-pressed", String(option.textContent === section));
    content.replaceChildren();
    try {
      if (section === "Memory") return await memorySettings(content);
      if (section === "Usage") return await usageSettings(content);
      if (section === "AI models") return await providersSettings(content);
      if (section === "Connected services") {
        content.append(row(state.searchProvider || "Bing", "Opt-in web search and research"), row("Google sign-in",
          state.session.method === "google" ? "Connected to this account" : "Available when a Web OAuth client is configured"),
        row("Image generation", state.imageGeneration ? "Gemini image model configured" : "Configure NEXA_GEMINI_IMAGE_MODEL"));
        return;
      }
      if (section === "Data controls") {
        content.append(
          pane("Export the conversations available in your workspace or manage individual files through Library."),
          button("Export workspace history", async () => {
            const pages = await Promise.all([false, true].flatMap(archived => [0, 50].map(offset =>
              data("/api/conversations?archived=" + archived + "&offset=" + offset))));
            const items = pages.flat();
            const output = await Promise.all(items.map(async item => ({ ...item, messages: await data("/api/conversations/" + item.id) })));
            const { download } = await import("./ui.js");
            download("nexa-history.json", JSON.stringify(output, null, 2));
          }),
        );
        return;
      }
      if (section === "Security") {
        const remove = async () => {
          await api("/api/account", { method: "DELETE" });
          window.location.replace("/");
        };
        const message = "This removes your chats, projects, files, memory, usage, and shared links.";
        content.append(
          pane("This workspace uses " + state.session.method + " authentication."),
          button("Sign out", async () => { await api("/auth/logout", { method: "POST" }); window.location.replace("/"); }),
          button("Delete account data", () => confirmAction
            ? confirmAction("Delete account data?", message, remove)
            : removePrompt("Delete account data?", message, remove), "plain danger"),
        );
        return;
      }
      const prefs = state.prefs;
      const form = node("form");
      let setting, input;
      if (section === "Appearance") {
        setting = "theme";
        const [label, select] = field("Theme", { type: "select", choices: [["system", "System"], ["light", "Light"], ["dark", "Dark"]], value: prefs.theme });
        form.append(label);
        input = select;
      } else if (section === "Instructions") {
        setting = "instructions";
        const [label, textarea] = field("How should Nexa respond?", { type: "textarea", value: prefs.instructions, max: 3000 });
        form.append(label);
        input = textarea;
      } else if (section === "Voice") {
        setting = "voice";
        const choices = [["", "System default"], ...(window.speechSynthesis?.getVoices() || []).map(voice => [voice.voiceURI, voice.name])];
        const [label, select] = field("Read-aloud voice", { type: "select", choices, value: prefs.voice });
        form.append(label, pane(state.liveVoice ? "Gemini Live is enabled for real-time voice."
          : "Browser voice is available on supported devices. Set NEXA_GEMINI_LIVE_MODEL for real-time voice."));
        input = select;
      } else {
        setting = "model";
        const [label, select] = field("Default model", { type: "select", choices: modelChoices(), value: prefs.model });
        form.append(row(state.session.name, "Nexa workspace"), label);
        input = select;
      }
      const outcome = submitForm(form, "Save", async () => {
        state.prefs = await data("/api/preferences", { method: "PATCH", json: { [setting]: input.value } });
        if (setting === "theme") document.documentElement.dataset.theme = state.prefs.theme;
        if (setting === "model") {
          state.model = state.prefs.model;
          $("model-label").textContent = modelChoices().find(([key]) => key === state.model)?.[1] || "Auto";
        }
        outcome.textContent = "Saved.";
      });
      content.append(form);
    } catch (error) {
      content.replaceChildren(pane(error.message));
    }
  };
  for (const label of labels) nav.append(button(label, () => activate(label)));
  showPanel("Settings", outer);
  await activate(initial);
}
