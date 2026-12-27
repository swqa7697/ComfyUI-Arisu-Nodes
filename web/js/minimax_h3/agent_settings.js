// One agent-management surface shared by ComfyUI Settings and the node's Setup button.
import { api } from '../../../../scripts/api.js';
import { app } from '../../../../scripts/app.js';
import { closeOnBackdropClick, el } from '../common/dom.js';
import { ACTIVITY_STYLE, createActivity } from './agent_activity.js';
import { PROFILE_STYLE, profilesPanel } from './agent_profiles.js';

const ROUTE = '/arisu/workbench';
let pending;
let cached;
let checked = 0;
let active;
let shortcut;
const SHORTCUT_SETTING = 'Arisu.PromptWorkbench.ShowAgentsShortcut';

function showShortcut(visible) {
  if (!shortcut) return;
  // Register with the group so later toolbar rebuilds retain the shortcut.
  const group = app.menu.actionsGroup;
  if (visible) {
    if (!group.buttons.includes(shortcut)) group.append(shortcut);
  } else group.remove(shortcut);
}

const STYLE = `
.arisu-agents{width:min(1000px,96vw);max-height:92vh;padding:0;border:1px solid var(--border-color,#444);border-radius:10px;box-sizing:border-box;box-shadow:0 24px 64px #0009;
 background:var(--comfy-menu-bg,#303030);color:var(--fg-color,#ddd);font:13px/1.5 Arial,system-ui,sans-serif;}
.arisu-agents.management{height:92vh;}
.arisu-agents[open]{display:flex;flex-direction:column;overflow:hidden;}
.arisu-agents::backdrop{background:#0009;backdrop-filter:blur(3px);}.arisu-agents header,.arisu-agents footer{display:flex;align-items:center;gap:12px;padding:14px 18px;flex-shrink:0;border-bottom:1px solid var(--border-color,#444);}
.arisu-agents header strong{flex:1;font-size:16px;}.arisu-agents .content{padding:12px 18px 18px;overflow:auto;min-height:0;scrollbar-width:thin;}
.arisu-agents section{padding:12px;margin:0;border:1px solid var(--border-color,#444);border-radius:6px;}.arisu-agents h3{margin:0 0 8px;}
.arisu-agents p{margin:6px 0;color:var(--descrip-text,#aaa);}
.arisu-agents button,.arisu-agents select{font:inherit;color:inherit;background:var(--comfy-input-bg,#222);border:1px solid var(--border-color,#555);
 border-radius:5px;min-height:34px;padding:5px 10px;cursor:pointer;}.arisu-agents button:enabled:hover{border-color:var(--arisu-blue);}
.arisu-agents button:disabled{opacity:.45;cursor:default;}.arisu-agents :focus-visible{outline:2px solid var(--arisu-blue);outline-offset:2px;}
.arisu-agents select{min-width:0;max-width:100%;}
.arisu-agents select:focus{outline:none;border-color:var(--arisu-blue);box-shadow:inset 0 0 0 1px var(--arisu-blue);}
.arisu-agents .fields label{flex:1 1 150px;min-width:0;align-items:stretch;flex-direction:column;gap:4px;}
.arisu-agents .actions,.arisu-agents .fields{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;}
.arisu-agents label{display:flex;align-items:center;gap:8px;}.arisu-agents pre{white-space:pre-wrap;overflow-wrap:anywhere;
 background:var(--comfy-input-bg,#222);padding:12px;max-height:240px;overflow:auto;font:11px/1.6 monospace;}
.arisu-agents.management>.content{display:flex;flex-direction:column;flex:1;gap:10px;overflow:hidden;}
.arisu-agents .settings-area{flex-shrink:0;max-height:48vh;overflow:auto;padding:2px;scrollbar-width:thin;}
.arisu-agents .tabs{display:flex;gap:6px;margin-bottom:8px;}.arisu-agents .tabs button{flex:1;}
.arisu-agents .tabs button[aria-selected="true"]{border-color:var(--arisu-blue);background:color-mix(in srgb,var(--comfy-input-bg,#222) 85%,var(--arisu-blue));}
.arisu-agents .error:empty{display:none;}
.arisu-agents .error{color:var(--error-text,#efaaaa);}.arisu-agents .danger{border-color:#bd6c6c;}
@media(pointer:coarse){.arisu-agents button,.arisu-agents select{min-height:44px;}}
`;

/** Shared status requests prevent every Workbench node from launching its own Docker probes. */
export async function agentStatus(force = false) {
  if (!force && cached && Date.now() - checked < 3000) return cached;
  if (!pending) {
    pending = api
      .fetchApi(`${ROUTE}/status`)
      .then(async (response) => {
        if (!response.ok) throw new Error('Unable to read agent status');
        cached = await response.json();
        checked = Date.now();
        return cached;
      })
      .finally(() => {
        pending = null;
      });
  }
  return pending;
}

/** Post a fixed structured action, with consistent error handling. */
export async function workbenchRequest(path, value, owner) {
  const response = await api.fetchApi(ROUTE + path, {
    method: 'POST',
    keepalive: path === '/release',
    headers: { 'Content-Type': 'application/json', ...(owner && { 'X-Arisu-Owner': owner }) },
    body: JSON.stringify(value),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(data.error ?? 'Workbench request failed'), { status: response.status });
  checked = 0;
  return data;
}

async function confirmRemoval(agent, parent) {
  const dialog = el('dialog', { className: 'arisu-agents' });
  let confirmed = false;
  dialog.append(
    el('style', { textContent: STYLE }),
    el('header', {}, [el('strong', { textContent: `Remove ${agent}?` })]),
    el('div', { className: 'content' }, [
      el('p', { textContent: 'This deletes this agent’s images and saved login. You will need to build and sign in again.' }),
      el('div', { className: 'actions' }, [
        el('button', { textContent: 'Cancel', onclick: () => dialog.close() }),
        el('button', {
          textContent: 'Remove Completely',
          className: 'danger',
          onclick: () => {
            confirmed = true;
            dialog.close();
          },
        }),
      ]),
    ]),
  );
  closeOnBackdropClick(dialog);
  return new Promise((resolve) => {
    dialog.onclose = () => {
      dialog.remove();
      resolve(confirmed);
    };
    parent.append(dialog);
    dialog.showModal();
  });
}

/** Open the same management dialog from Settings or any Workbench node. */
export function openAgentSettings(selected = 'codex', parent = document.body, options = {}) {
  if (active) {
    active.focus();
    return;
  }
  const dialog = el('dialog', { className: 'arisu-agents management', ariaLabel: 'Prompt Workbench Agents' });
  active = dialog;
  const content = el('div', { className: 'content' });
  const error = el('p', { className: 'error', role: 'status', ariaLive: 'polite' });
  const activity = createActivity();
  const categories = ['codex', 'grok', 'api', 'native'];
  if (!categories.includes(selected)) selected = 'api';
  const direct = () => selected === 'api' || selected === 'native';
  const infoLine = el('p');
  const area = el('div');
  let latest;
  let refreshing = false;
  let closed = false;
  let timer;
  let busy = false;
  let signature = '';
  const sections = el('div');
  const tabs = el('div', { className: 'tabs', role: 'tablist', ariaLabel: 'Agents' });
  const tabButtons = categories.map((agent, index) => {
    const button = el('button', {
      id: `arisu-tab-${agent}`,
      role: 'tab',
      textContent: ['Codex', 'Grok Build', 'API Profiles', 'Local Models'][index],
      onclick: () => select(agent),
      onkeydown: (event) => {
        const next =
          event.key === 'Home'
            ? 0
            : event.key === 'End'
              ? categories.length - 1
              : event.key === 'ArrowLeft'
                ? (index + categories.length - 1) % categories.length
                : event.key === 'ArrowRight'
                  ? (index + 1) % categories.length
                  : null;
        if (next === null) return;
        event.preventDefault();
        select(categories[next]);
        tabButtons[next].focus();
      },
    });
    button.setAttribute('aria-controls', `arisu-agent-${agent}`);
    return button;
  });
  tabs.append(...tabButtons);
  function select(agent) {
    if (direct() && selected === agent) return;
    selected = agent;
    signature = '';
    error.textContent = '';
    activity.reset();
    draw();
    if (!direct()) void refresh();
  }
  function draw() {
    tabButtons.forEach((button, index) => {
      const chosen = selected === categories[index];
      button.setAttribute('aria-selected', String(chosen));
      button.tabIndex = chosen ? 0 : -1;
    });
    const profiles = direct();
    area.className = profiles ? 'settings-area profiles' : 'settings-area';
    infoLine.textContent =
      'Shared by trusted users of this ComfyUI instance.' +
      (profiles ? ' Profiles are shared by Prompt and Director.' : ' Login uses a browser device code shown in the logs below.');
    activity.element.style.display = profiles ? 'none' : '';
    if (!latest) return;
    if (!profiles) {
      sections.replaceChildren(card(selected, latest.agents?.[selected], latest.docker, latest.operation));
      return;
    }
    const category = selected;
    sections.replaceChildren(
      profilesPanel(selected, latest, {
        request: workbenchRequest,
        refresh: async () => {
          latest = await agentStatus(true);
          if (!closed && category === selected) {
            draw();
            tabButtons[categories.indexOf(selected)].focus();
          }
        },
        selection: options.selection,
        choose:
          options.choose &&
          ((kind, id, settings) => {
            dialog.close();
            options.choose(kind, id, settings, latest);
          }),
      }),
    );
  }
  async function action(agent, operation, extra = {}) {
    if (operation === 'remove' && !(await confirmRemoval(agent === 'codex' ? 'Codex' : 'Grok Build', dialog))) return;
    busy = true;
    error.textContent = '';
    try {
      await workbenchRequest('/action', { agent, action: operation, confirm: operation === 'remove', ...extra });
    } catch (failure) {
      error.textContent = failure.message;
    } finally {
      busy = false;
      signature = '';
      await refresh(true);
    }
  }
  function card(agent, status, docker, operation) {
    const info = status ?? {};
    const title = agent === 'codex' ? 'Codex' : 'Grok Build';
    const model = el(
      'select',
      { ariaLabel: `${title} Model` },
      (info.models ?? []).map((item) => el('option', { value: item.id, textContent: item.name })),
    );
    model.value = info.selection?.model ?? '';
    const effort = el('select', { ariaLabel: `${title} Effort` });
    const contextWindow = agent === 'grok' ? el('select', { ariaLabel: 'Grok Build Context Window' }) : null;
    const locked = busy || operation?.state === 'running';
    function updateModelOptions() {
      const selectedModel = info.models?.find((item) => item.id === model.value);
      const supported = selectedModel?.efforts ?? [];
      effort.replaceChildren(
        ...(supported.length ? supported : ['']).map((value) =>
          el('option', { value, textContent: value ? value[0].toUpperCase() + value.slice(1) : 'Provider Default' }),
        ),
      );
      effort.value = supported.includes(info.selection?.effort)
        ? info.selection.effort
        : supported.includes('medium')
          ? 'medium'
          : (supported[0] ?? '');
      effort.disabled = !supported.length || locked;
      if (contextWindow) {
        const sizes = selectedModel?.context_windows ?? [];
        const defaultSize = selectedModel?.default_context_window;
        const saved = info.selection?.model === model.value ? info.selection.context_window : null;
        contextWindow.replaceChildren(
          el('option', {
            value: '',
            textContent: defaultSize ? `Model default (${defaultSize.toLocaleString('en-US')})` : 'Model default',
          }),
          ...sizes.map((size) => el('option', { value: String(size), textContent: size.toLocaleString('en-US') })),
        );
        contextWindow.value = sizes.includes(saved) ? String(saved) : '';
        contextWindow.disabled = locked || (!contextWindow.value && !sizes.some((size) => size !== defaultSize));
      }
    }
    function configure() {
      const preferences = { model: model.value, effort: effort.value };
      if (contextWindow) preferences.context_window = contextWindow.value ? Number(contextWindow.value) : null;
      model.disabled = true;
      effort.disabled = true;
      if (contextWindow) contextWindow.disabled = true;
      void action(agent, 'configure', preferences);
    }
    updateModelOptions();
    model.onchange = () => {
      updateModelOptions();
      configure();
    };
    effort.onchange = configure;
    if (contextWindow) contextWindow.onchange = configure;
    model.disabled = !info.models?.length || locked;
    const state =
      info.error ||
      (!docker
        ? 'Docker is unavailable to ComfyUI.'
        : !info.installed
          ? 'Build the image to begin.'
          : !info.policy_ready
            ? 'Update required: Workbench policy is incompatible.'
            : !info.authenticated
              ? 'Sign in to enable generation.'
              : !info.ready
                ? 'No supported models available.'
                : 'Ready');
    const buttons = [
      ['Build Image', 'build', info.installed],
      ['Update CLI', 'update', !info.installed],
      ['Login', 'login', !info.installed || info.update_required],
      ['Logout', 'logout', !info.authenticated || info.update_required],
      ['Remove Completely', 'remove', !info.installed],
    ].map(([label, operationName, disabled]) =>
      el('button', {
        textContent: label,
        className: operationName === 'remove' ? 'danger' : 'arisu-action',
        disabled: !docker || busy || disabled || operation?.state === 'running',
        onclick: () => void action(agent, operationName),
      }),
    );
    const panel = el('section', { id: `arisu-agent-${agent}`, role: 'tabpanel' }, [
      el('p', { role: 'status', className: info.error ? 'error' : '', textContent: state + (info.version ? ` · ${info.version}` : '') }),
      el('div', { className: 'actions' }, buttons),
      el('div', { className: 'fields' }, [
        el('label', {}, [el('span', { textContent: 'Model' }), model]),
        ...(contextWindow ? [el('label', {}, [el('span', { textContent: 'Context window (tokens)' }), contextWindow])] : []),
        el('label', {}, [el('span', { textContent: 'Effort' }), effort]),
      ]),
    ]);
    panel.setAttribute('aria-labelledby', `arisu-tab-${agent}`);
    return panel;
  }
  async function refresh(force = false) {
    if (refreshing || closed) return;
    const startTab = selected;
    refreshing = true;
    try {
      const status = await agentStatus(force);
      if (closed) return;
      latest = status;
      const next = JSON.stringify(status);
      if (next !== signature && (!direct() || !sections.lastChild || startTab === selected)) {
        signature = next;
        draw();
      }
      if (direct()) return;
      const more = await activity.read({ agent: selected });
      if (more && !closed) setTimeout(() => void refresh(), 0);
      if (status.operation?.error) error.textContent = status.operation.error;
    } catch (failure) {
      if (!closed) error.textContent = failure.message;
    } finally {
      refreshing = false;
    }
  }
  area.append(tabs, sections);
  content.append(infoLine, error, area, activity.element);
  dialog.addEventListener('keydown', (event) => event.stopPropagation());
  dialog.append(
    el('style', { textContent: STYLE + ACTIVITY_STYLE + PROFILE_STYLE }),
    el('header', {}, [
      el('strong', { textContent: 'Prompt Workbench · Agents' }),
      el('button', { textContent: 'Close', onclick: () => dialog.close() }),
    ]),
    content,
  );
  closeOnBackdropClick(dialog);
  dialog.onclose = () => {
    closed = true;
    clearInterval(timer);
    activity.reset();
    dialog.remove();
    active = null;
  };
  parent.append(dialog);
  dialog.showModal();
  draw();
  void refresh(true);
  timer = setInterval(() => {
    if (!direct()) void refresh();
  }, 2000);
}

app.registerExtension({
  name: 'Arisu.MiniMaxH3.AgentSettings',
  setup() {
    shortcut = el(
      'button',
      {
        className: 'comfy-btn arisu-agents-shortcut',
        title: 'Manage Prompt Workbench Agents',
        ariaLabel: 'Manage Agents',
        type: 'button',
        onclick: () => openAgentSettings(),
      },
      [
        el('img', { src: new URL('../../assets/icon.svg', import.meta.url).href, alt: '', width: 16, height: 16 }),
        el('span', { textContent: 'Agents' }),
      ],
    );
    document.body.append(
      el('style', {
        textContent: `
      .arisu-agents-shortcut{display:inline-flex;align-items:center;justify-content:center;gap:6px;white-space:nowrap;
        box-sizing:border-box;height:32px;min-height:0;flex-shrink:0;margin:0;padding:0 10px;border:0;border-radius:8px;
        background:var(--secondary-background,var(--comfy-input-bg,#222));color:var(--base-foreground,var(--input-text,#ddd));
        font:inherit;font-size:14px;font-weight:500;line-height:20px;cursor:pointer;transition:background-color 120ms ease;}
      .arisu-agents-shortcut img{display:block;width:16px;height:16px;flex-shrink:0;}
      .arisu-agents-shortcut:focus-visible{outline:1px solid color-mix(in srgb,var(--base-foreground,var(--fg-color,#ddd)) 40%,transparent);outline-offset:-1px;}
      @media(prefers-reduced-motion:reduce){.arisu-agents-shortcut{transition:none;}}
    `,
      }),
    );
    showShortcut(app.extensionManager.setting.get(SHORTCUT_SETTING) === true);
  },
  settings: [
    {
      id: 'Arisu.PromptWorkbench.Agents',
      name: 'Prompt Workbench Agents',
      category: ['Arisu Nodes', 'Prompt Workbench', 'Agents'],
      type: () => {
        // Keep native modals inside Settings so its outside-click handler sees them as descendants.
        const container = el('div', { className: 'arisu-settings-entry' });
        container.append(
          el('button', {
            className: 'comfy-btn',
            textContent: 'Manage Agents…',
            onclick: () => openAgentSettings('codex', container),
          }),
        );
        return container;
      },
    },
    {
      id: SHORTCUT_SETTING,
      name: 'Show Agents Shortcut',
      category: ['Arisu Nodes', 'Prompt Workbench', 'Show Agents Shortcut'],
      type: 'boolean',
      defaultValue: false,
      tooltip: 'Show an Agents button in the ComfyUI menu to open agent management.',
      onChange: (value) => showShortcut(value === true),
    },
  ],
});

/** Use one opaque selection in both Workbenches. Labels never participate in routing. */
export function agentPicker(status, kind, id, nativeChoice, selectAgent, { inheritLabel, inherited } = {}) {
  const choices = ['codex', 'grok'].map((key) => ({
    ...status?.agents?.[key],
    id: '',
    kind: key,
    label: key === 'codex' ? 'Codex' : 'Grok Build',
    ready: !!status?.docker && !!status.agents?.[key]?.ready,
  }));
  for (const row of status?.profiles ?? []) choices.push({ ...row, label: (row.kind === 'api' ? 'API · ' : 'Local · ') + row.label });
  for (const model of status?.native?.models ?? [])
    choices.push({
      ...model,
      kind: 'native',
      label: `Installed · ${model.label}`,
      direct: true,
      ready: !status.native.reason,
      error: status.native.reason,
    });
  const current = choices.find((item) => item.kind === kind && item.id === id) ?? {
    kind,
    id,
    label: `Unavailable · ${id || kind}`,
    ready: false,
    error: kind === 'api' && !id ? 'Choose an API profile.' : 'Select an available agent or model.',
  };
  if (!choices.includes(current)) choices.push(current);
  if (current.direct && nativeChoice?.revision && current.revision !== nativeChoice.revision) {
    current.ready = false;
    current.error = 'Installed model changed. Choose it again in Local Models.';
  }
  const key = (item) => (item.id ? `${item.kind}:${item.id}` : item.kind);
  const picker = el('select', { ariaLabel: 'Agent', title: current.label }, [
    ...(inheritLabel ? [el('option', { value: '', textContent: inheritLabel })] : []),
    ...choices.map((item) => el('option', { value: key(item), textContent: item.label })),
    el('option', { value: 'manage-api', textContent: 'API Profiles…' }),
    el('option', { value: 'manage-native', textContent: 'Local Models…' }),
  ]);
  const settings = (selected = kind) =>
    openAgentSettings(selected, document.body, {
      selection: current.direct ? { model_id: id, options: nativeChoice?.options } : undefined,
      choose: selectAgent,
    });
  picker.value = inherited ? '' : key(current);
  picker.onchange = () => {
    if (inheritLabel && !picker.value) return selectAgent('', '');
    const next = choices.find((item) => key(item) === picker.value);
    if (next) selectAgent(next.kind, next.id);
    else {
      const selected = picker.value === 'manage-native' ? 'native' : 'api';
      picker.value = inherited ? '' : key(current);
      settings(selected);
    }
  };
  const options = { agent: kind };
  if (kind === 'api' || kind === 'native') {
    options.selection_id = id;
    options.revision = current.revision;
    if (current.direct) options.native_options = { ...nativeChoice?.options };
  }
  return { picker, settings, current, options };
}

export function saveNativeOptions(node, id, settings, status, property = 'arisuNative') {
  const model = status?.native?.models?.find((item) => item.id === id);
  if (model) {
    node.properties ??= {};
    node.properties[property] = { revision: model.revision, options: settings ?? {} };
  } else if (node.properties) delete node.properties[property];
}
