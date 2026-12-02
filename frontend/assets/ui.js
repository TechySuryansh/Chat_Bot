export const $ = id => document.getElementById(id);

export const state = {
  csrf: "", session: null, thread: null, title: "New conversation", project: null, assistant: null,
  temporary: false, tool: "chat", model: "auto", effort: "medium", aspect: "1:1", attachments: [],
  messages: [], history: [], projects: [], assistants: [], models: [], providers: [],
  prefs: {}, imageGeneration: false, busy: false, auth: {}, controller: null, follow: true,
};

export function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

export function button(label, click, className = "plain") {
  const element = node("button", label, className);
  element.type = "button";
  element.addEventListener("click", click);
  return element;
}

export function link(label, href, className = "plain") {
  const element = node("a", label, className);
  element.href = href;
  return element;
}

export function report(message = "", error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}

export function showPanel(title, content) {
  $("panel-title").textContent = title;
  $("panel-body").replaceChildren(content);
  if (!$("panel").open) $("panel").showModal();
}

export function closePanel() {
  $("panel").close();
}

export function pane(text) {
  return node("p", text);
}

export function safeURL(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

export async function api(path, options = {}) {
  const { json, headers, ...rest } = options;
  const response = await fetch(path, {
    ...rest,
    headers: {
      ...(state.csrf ? { "X-CSRF-Token": state.csrf } : {}),
      ...(json !== undefined ? { "Content-Type": "application/json" } : {}),
      ...headers,
    },
    ...(json !== undefined ? { body: JSON.stringify(json) } : {}),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    const error = new Error(typeof payload.detail === "string" ? payload.detail : "The request could not be completed.");
    error.status = response.status;
    error.payload = payload;
    throw error;
  }
  return response;
}

export async function data(path, options) {
  return (await api(path, options)).json();
}

export function field(label, { type = "text", value = "", choices = [], placeholder = "", required = false, max = 100 } = {}) {
  const wrapper = node("label", label);
  let input;
  if (type === "select") {
    input = node("select");
    for (const entry of choices) {
      const [choice, title, disabled] = Array.isArray(entry) ? entry : [entry, entry, false];
      const option = node("option", title);
      option.value = choice;
      option.disabled = Boolean(disabled);
      input.append(option);
    }
  } else if (type === "textarea") {
    input = node("textarea");
    input.maxLength = max;
  } else {
    input = node("input");
    input.type = type;
    input.maxLength = max;
  }
  if (type === "checkbox") {
    input.checked = value;
    wrapper.className = "check";
    wrapper.prepend(input);
  } else {
    input.required = required;
    input.value = value ?? "";
    input.placeholder = placeholder;
    wrapper.append(input);
  }
  return [wrapper, input];
}

export function submitForm(form, label, action) {
  const submit = node("button", label, "primary");
  const outcome = node("p", "", "form-outcome");
  outcome.setAttribute("role", "status");
  form.append(submit, outcome);
  form.onsubmit = async event => {
    event.preventDefault();
    submit.disabled = true;
    try {
      await action();
    } catch (error) {
      outcome.textContent = error.message;
      outcome.classList.add("danger");
    } finally {
      submit.disabled = false;
    }
  };
  return outcome;
}

export function download(name, content) {
  const url = URL.createObjectURL(new Blob([content], { type: "text/plain;charset=utf-8" }));
  const anchor = link("", url);
  anchor.download = name;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function copy(content) {
  await navigator.clipboard.writeText(content);
}

export function modelChoices() {
  return [
    ["auto", "Auto"], ["instant", "Instant"], ["thinking", "Thinking"], ["pro", "Pro"],
    ...state.models.map(model => [model.key, model.label + (model.configured ? "" : " · Configure provider"), !model.configured]),
  ];
}

export function errorPanel(error) {
  const text = pane(error.message);
  text.classList.add("danger");
  $("panel-body").replaceChildren(text);
}
