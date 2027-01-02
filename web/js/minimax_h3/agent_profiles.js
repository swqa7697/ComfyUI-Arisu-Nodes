// Shared connection editor. Only settings actions can send a credential or a destination.
import { el } from '../common/dom.js';

export const API_EFFORTS = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];

export const PROFILE_STYLE = `
.arisu-agents .tabs{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));}
.arisu-agents .tabs button{min-width:0;overflow-wrap:anywhere;}
.arisu-agents .settings-area.profiles{max-height:none;min-height:0;flex:1;overscroll-behavior:contain}
.arisu-agents .profiles :is(p,strong,span,h3){overflow-wrap:anywhere}
.arisu-agents .profiles *{min-width:0;box-sizing:border-box}
.arisu-agents .profiles .catalog{display:grid;gap:10px}
.arisu-agents .profiles article,.arisu-agents .profiles .editor-actions{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}
.arisu-agents .profiles article{border-top:1px solid var(--border-color,#444);padding-top:10px}
.arisu-agents .profiles article>div:first-child{flex:1 1 300px}
.arisu-agents .profiles .actions{margin:0}
.arisu-agents .profiles .profile-grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(195px,100%),1fr));align-items:end}
.arisu-agents .profiles .profile-grid label{display:grid;gap:4px;line-height:1.4;color:var(--fg-color,#ddd)}
.arisu-agents .profiles .profile-grid label.check{display:flex;min-height:34px;align-items:center;gap:8px}
.arisu-agents .profiles input:not([type=checkbox]){font:inherit;color:inherit;background:var(--comfy-input-bg,#222);min-height:34px;padding:5px 9px;border:1px solid var(--border-color,#555);border-radius:4px}
.arisu-agents .profiles :is(input:not([type=checkbox]),select){width:100%}
.arisu-agents .profiles :is(h3,p){margin:0}
.arisu-agents .profiles h3{font-size:14px;font-weight:600;margin-top:4px}
.arisu-agents .profiles .catalog>label:not(.check){display:grid;gap:4px}
.arisu-agents .profiles .catalog>label>span{white-space:normal}
.arisu-agents .profiles :is(input,select,button){scroll-margin-block:54px}
.arisu-agents .profiles .catalog>.editor-actions{gap:8px}
.arisu-agents .profiles .tabs{position:sticky;top:0;z-index:1;background:var(--comfy-menu-bg,#303030);padding:2px 0 8px;margin:0}
.arisu-agents .profiles .editor-actions{position:sticky;bottom:-2px;background:var(--comfy-menu-bg,#303030);padding:12px 2px 2px;border-top:1px solid var(--border-color,#444)}
.arisu-agents .profiles input[type=checkbox]{width:16px;height:16px;accent-color:var(--arisu-accent)}
.arisu-agents .profiles [hidden]{display:none!important}
.arisu-agents .profiles .address{color:var(--arisu-blue)}
@media(max-width:620px){.arisu-agents .tabs{grid-template-columns:repeat(3,minmax(0,1fr))}.arisu-agents .profiles .editor-actions{position:static}}
@media(pointer:coarse){.arisu-agents .profiles input:not([type=checkbox]){min-height:44px}}
`;

const note = (textContent, className = '') => el('p', { textContent, className });
const title = (textContent) => el('h3', { textContent });
const actions = (...children) => el('div', { className: 'actions' }, children);
const fields = (...children) => el('div', { className: 'profile-grid' }, children);
const button = (textContent, onclick, className = '') => el('button', { type: 'button', textContent, onclick, className });
const label = (name, control) => el('label', {}, [el('span', { textContent: name }), control]);
const input = (name, value = '', attrs = {}) => el('input', { ariaLabel: name, value, autoComplete: 'off', spellcheck: false, ...attrs });
const numeric = (name, value, min, max, step = 1) => input(name, value, { type: 'number', min, max, step });
function check(name, checked) {
  const control = input(name, '', { type: 'checkbox', checked: !!checked });
  return { control, field: el('label', { className: 'check' }, [control, el('span', { textContent: name })]) };
}
function select(name, options, value) {
  const picker = el(
    'select',
    { ariaLabel: name },
    options.map((item) => el('option', { value: item.id ?? item, textContent: item.label ?? item })),
  );
  picker.value = value;
  return picker;
}
function field(control) {
  return label(control.ariaLabel, control);
}
function readNumber(control) {
  return control.value === '' ? undefined : Number(control.value);
}
function priceText(pricing) {
  if (pricing?.per_minute != null) return `${pricing.currency} ${pricing.per_minute} per minute`;
  return pricing
    ? `${pricing.currency} per million tokens · input ${pricing.input_per_million} · output ${pricing.output_per_million}${pricing.effective_date ? ` · ${pricing.effective_date}` : ''}`
    : 'Cost unavailable';
}

function connectionForm(saved, fetchModels, audio) {
  const { auth = {}, capabilities: limits = {}, generation = {}, pricing } = saved;
  const model = input('Model ID', saved.model, { maxLength: 256, required: true });
  const base = input('Base URL', saved.base_url, { type: 'url', placeholder: 'https://…', required: true });
  const chat = input(audio ? 'Endpoint path' : 'Chat path', saved.chat_path ?? 'chat/completions', { required: true });
  const models = input('Models path', saved.models_path ?? '', { placeholder: 'Optional' });
  const mode = select(
    'Authentication',
    [
      { id: 'none', label: 'None' },
      { id: 'bearer', label: 'Bearer token' },
      { id: 'header', label: 'API key header' },
    ],
    auth.mode ?? 'none',
  );
  const header = input('Header name', auth.header ?? '', { placeholder: 'X-API-Key' });
  const credential = input('API key', '', { type: 'password', autoComplete: 'new-password' });
  const headerField = field(header);
  const keyField = field(credential);
  const destination = note('', 'address');
  const keyHint = note('');
  const discovery = el('div', { className: 'catalog' });
  if (saved.models_path && saved.ready) {
    const choices = el('div');
    const fetch = button('Fetch models', async () => {
      fetch.disabled = true;
      try {
        const models = await fetchModels();
        if (!models) return;
        const picker = select('Model suggestions', [{ id: '', label: 'Choose a model to use' }, ...models], '');
        picker.onchange = () => {
          if (picker.value) model.value = picker.value;
        };
        choices.replaceChildren(...(models.length ? [fields(field(picker))] : [note('No suggestions. Enter a model ID directly.')]));
      } finally {
        fetch.disabled = false;
      }
    });
    discovery.append(actions(fetch, note(`Saved URL · ${joinPath(saved.base_url, saved.models_path)}`)), choices);
  }
  function update() {
    destination.textContent = base.value ? `Chat destination · ${joinPath(base.value, chat.value)}` : 'Enter an HTTPS base URL.';
    const changed =
      base.value !== saved.base_url ||
      chat.value !== saved.chat_path ||
      (models.value || null) !== (saved.models_path || null) ||
      mode.value !== auth.mode ||
      (mode.value === 'header' && header.value !== auth.header);
    headerField.hidden = mode.value !== 'header';
    header.disabled = headerField.hidden;
    keyField.hidden = mode.value === 'none';
    credential.disabled = keyField.hidden;
    credential.placeholder = auth.configured && !changed ? 'Leave blank to keep the saved key' : 'Enter a new key';
    keyHint.textContent =
      auth.configured && changed
        ? 'Saving this change detaches the previous key. Enter a new key for this connection.'
        : mode.value === 'none'
          ? 'No credentials will be sent.'
          : 'Keys stay on the server. Changing a destination or authentication detaches the saved key.';
    discovery.hidden = changed;
  }
  for (const control of [base, chat, models, mode, header])
    control.oninput = () => {
      credential.value = '';
      update();
    };
  update();
  const connection = [
    fields(field(base), field(chat), ...(audio ? [] : [field(models)])),
    destination,
    fields(field(mode), headerField, keyField),
    keyHint,
  ];
  function readConnection() {
    const secret = mode.value === 'none' ? '' : credential.value;
    credential.value = '';
    return {
      profile: {
        base_url: base.value.trim(),
        chat_path: chat.value.trim(),
        model: model.value.trim(),
        auth: { mode: mode.value, ...(mode.value === 'header' && { header: header.value }) },
      },
      ...(secret && { secret }),
    };
  }
  const bytes = numeric('Request limit (bytes)', limits.max_request_bytes ?? (audio ? 67108864 : ''), 1, 67108864);
  const output = numeric(
    audio ? 'Output limit (tokens)' : 'Requested tokens',
    generation.output_tokens ?? (audio ? 2048 : ''),
    1,
    audio ? 8192 : 262144,
  );
  const tokenField = select('Token parameter', ['max_tokens', 'max_completion_tokens'], generation.max_tokens_field ?? 'max_tokens');
  const structured = select(
    'Structured output',
    [
      ...(audio ? [] : [{ id: 'fenced_json', label: 'Fenced JSON' }]),
      { id: 'json_object', label: 'JSON object' },
      { id: 'json_schema', label: 'Strict JSON Schema' },
    ],
    generation.structured_output ?? (audio ? 'json_object' : 'fenced_json'),
  );
  const timeout = numeric('Timeout (seconds)', generation.timeout_seconds ?? 120, 1, 3600);
  const stream = check('Stream responses', generation.stream);
  const currency = input('Currency', pricing?.currency, { placeholder: '3-letter code', maxLength: 3 });
  for (const control of [bytes, output, timeout]) control.required = true;
  const readGeneration = () => ({
    output_tokens: readNumber(output),
    max_tokens_field: tokenField.value,
    structured_output: structured.value,
    timeout_seconds: readNumber(timeout),
    stream: stream.control.checked,
  });
  if (audio) {
    const language = input('Language hint', saved.language ?? 'auto', { placeholder: 'auto or e.g. zh-CN' });
    const price = input('Price per minute', pricing?.per_minute, { inputMode: 'decimal' });
    return {
      content: [
        note('Use a Chat Completions endpoint that accepts WAV input and returns structured voice descriptions. Saving sends no audio.'),
        ...connection,
        fields(field(model), field(language), field(structured)),
        stream.field,
        note('Enable streaming only if the service supports it for audio. Audio Activity shows any reasoning the service shares.'),
        title('Limits'),
        fields(field(bytes), field(output), field(tokenField), field(timeout)),
        title('Pricing · optional'),
        note('Enter a rate for a cost estimate, or leave both fields blank if the cost is unknown.'),
        fields(field(currency), field(price)),
      ],
      read() {
        const data = readConnection();
        Object.assign(data.profile, {
          protocol: 'audio_chat',
          language: language.value.trim() || 'auto',
          capabilities: { max_request_bytes: readNumber(bytes) },
          generation: readGeneration(),
        });
        if (price.value || currency.value) data.profile.pricing = { currency: currency.value.toUpperCase(), per_minute: price.value };
        return data;
      },
    };
  }
  const context = numeric('Context window (tokens)', limits.context_tokens, 1, 4000000);
  const ceiling = numeric('Output limit (tokens)', limits.max_output_tokens, 1, 262144);
  const vision = check('Send images', limits.vision);
  const count = numeric('Image limit', limits.max_images || '', 1, 2048);
  const webp = check('WebP', limits.image_types?.includes('image/webp'));
  const png = check('PNG', limits.image_types?.includes('image/png'));
  const images = fields(field(count), webp.field, png.field);
  const updateVision = () => {
    images.hidden = !vision.control.checked;
    count.disabled = images.hidden;
  };
  vision.control.onchange = updateVision;
  updateVision();
  const effort = select('Reasoning effort', [{ id: '', label: 'Model default' }, ...API_EFFORTS], generation.reasoning_effort ?? '');
  const temperature = numeric('Temperature', generation.temperature ?? '', 0, 2, 'any');
  const topP = numeric('Top P', generation.top_p ?? '', 0, 1, 'any');
  const seed = numeric('Seed', generation.seed ?? '', 0, Number.MAX_SAFE_INTEGER);
  const inputPrice = input('Input per million', pricing?.input_per_million, { inputMode: 'decimal' });
  const outputPrice = input('Output per million', pricing?.output_per_million, { inputMode: 'decimal' });
  const date = input('Effective date', pricing?.effective_date ?? '', { type: 'date' });
  for (const control of [context, ceiling, count]) control.required = true;
  for (const control of [temperature, topP, seed]) control.placeholder = 'Optional';
  return {
    content: [
      ...connection,
      discovery,
      title('Model limits'),
      fields(field(model), field(context), field(ceiling), field(bytes)),
      vision.field,
      images,
      title('Generation'),
      fields(
        field(output),
        field(tokenField),
        field(effort),
        field(structured),
        field(timeout),
        field(temperature),
        field(topP),
        field(seed),
        stream.field,
      ),
      title('Pricing · optional'),
      note('Estimates use these rates. Leave them blank when cost is unavailable.'),
      fields(field(currency), field(inputPrice), field(outputPrice), field(date)),
    ],
    read() {
      const visionOn = vision.control.checked;
      const data = readConnection();
      const profile = data.profile;
      Object.assign(profile, {
        models_path: models.value.trim() || null,
        capabilities: {
          context_tokens: readNumber(context),
          max_output_tokens: readNumber(ceiling),
          max_request_bytes: readNumber(bytes),
          vision: visionOn,
          max_images: visionOn ? readNumber(count) : 0,
          image_types: visionOn ? [...(webp.control.checked ? ['image/webp'] : []), ...(png.control.checked ? ['image/png'] : [])] : [],
        },
        generation: {
          ...readGeneration(),
          reasoning_effort: effort.value || undefined,
          temperature: readNumber(temperature),
          top_p: readNumber(topP),
          seed: readNumber(seed),
        },
      });
      if ([currency, inputPrice, outputPrice, date].some((control) => control.value))
        profile.pricing = {
          currency: currency.value.toUpperCase(),
          input_per_million: inputPrice.value,
          output_per_million: outputPrice.value,
          ...(date.value && { effective_date: date.value }),
        };
      return data;
    },
  };
}

function joinPath(base, path) {
  return `${base.replace(/\/$/, '')}/${path}`;
}

function nativeForm(saved, native) {
  const models = native?.models ?? [];
  const picker = select('Installed model', [{ id: '', label: 'Select an installed model' }, ...models], saved.model_id ?? '');
  const controls = [];
  const settings = [];
  for (const [key, spec] of Object.entries(native?.controls ?? {})) {
    const name = key[0].toUpperCase() + key.slice(1).replaceAll('_', ' ');
    const value = saved.options?.[key] ?? spec.default;
    if (typeof spec.default === 'boolean') {
      const item = check(name, value);
      controls.push(item.field);
      settings.push([key, () => item.control.checked]);
    } else {
      const control = spec.options ? select(name, spec.options, value) : numeric(name, value, spec.min, spec.max, 'any');
      controls.push(field(control));
      settings.push([key, () => (spec.options ? control.value : readNumber(control))]);
    }
  }
  return {
    content: [
      field(picker),
      note(native?.reason || 'ComfyUI loads the selected model locally. Some encoders cannot generate text or process images.'),
      fields(...controls),
    ],
    read() {
      const model = models.find((item) => item.id === picker.value);
      if (!model) throw new Error('Choose an installed model.');
      return {
        profile: {
          model_id: model.id,
          model_revision: model.revision,
          options: Object.fromEntries(settings.map(([key, value]) => [key, value()])),
        },
      };
    },
  };
}

export function profilesPanel(kind, status, { request, refresh, choose }) {
  const panel = el('section', { id: `arisu-agent-${kind}`, role: 'tabpanel', className: 'catalog' });
  panel.setAttribute('aria-labelledby', `arisu-tab-${kind}`);
  const audio = kind === 'audio';
  const remote = kind === 'api' || audio;
  const rows = (status.profiles ?? []).filter((item) => item.kind === kind);
  const message = note('');
  message.setAttribute('role', 'status');
  let pending;
  function cancelTest() {
    if (!pending?.controller) return;
    pending.controller.abort();
    pending = undefined;
  }
  function show(...children) {
    message.textContent = '';
    panel.replaceChildren(...children, message);
    panel.parentElement?.parentElement?.scrollTo(0, 0);
  }
  async function execute(fn, submit) {
    if (pending) return;
    const action = { controller: submit ? new AbortController() : null };
    const signal = action.controller?.signal;
    pending = action;
    if (submit) submit.disabled = true;
    message.className = '';
    message.textContent = 'Working…';
    try {
      await fn(signal);
    } catch (error) {
      if (signal?.aborted) return;
      message.className = 'error';
      message.textContent = error.message;
      message.scrollIntoView?.({ block: 'nearest' });
    } finally {
      if (submit) submit.disabled = false;
      if (pending === action) pending = undefined;
    }
  }
  function mutate(action, saved, extra = {}) {
    return execute(async () => {
      await request('/profiles', { kind, action, id: saved.id, revision: saved.revision, ...extra });
      await refresh();
    });
  }
  function testDetails(saved) {
    if (!remote) return [note(`Queue a synthetic text request on this ComfyUI server using ${saved.model}?`)];
    const { generation } = saved;
    const cost = `This call may incur charges. ${priceText(saved.pricing)}`;
    if (audio) {
      return [
        note(`Send one second of synthetic silence as a WAV file to ${saved.model}? No workflow audio or notes will be sent.`),
        note(saved.destination, 'address'),
        note(`Up to ${generation.output_tokens} output tokens · Streaming ${generation.stream ? 'on' : 'off'} · ${cost}`),
      ];
    }
    return [
      note(`Send one synthetic text request to ${saved.destination} using ${saved.model}? ${cost}`),
      note(`Up to ${generation.output_tokens} output tokens · Reasoning effort set to ${generation.reasoning_effort ?? 'Model default'}`),
    ];
  }
  function confirm(saved, remove, { options, back = list } = {}) {
    const cancel = button('Cancel', () => {
      if (!remove) cancelTest();
      back();
    });
    const submit = remove
      ? button('Delete profile', () => mutate('delete', saved, { confirm: true }), 'danger')
      : button('Run test', () => execute(runTest, submit), 'primary');
    async function runTest(signal) {
      const result = await request(
        '/action',
        {
          agent: kind,
          action: 'test',
          id: saved.id,
          revision: saved.revision,
          confirm: true,
          options,
        },
        signal,
      );
      if (signal.aborted) return;
      if (!result.success) throw new Error('The server did not confirm the test.');
      back();
      const usage = result.usage;
      const summary = result.truncated
        ? 'Connected. The reply reached the token limit. Increase Requested tokens or lower Reasoning effort.'
        : audio
          ? 'Test complete. WAV input and response format verified.'
          : 'Test complete.';
      message.textContent =
        `${saved.label} · ${summary}` +
        (usage?.prompt_tokens != null ? ` Input ${usage.prompt_tokens} · Output ${usage.completion_tokens} tokens` : '');
      message.scrollIntoView?.({ block: 'nearest' });
    }
    const details = remove
      ? [
          note(
            'Workflows that use this profile will require a new selection. ' +
              (remote ? 'Deleting the profile removes its stored key.' : 'Deleting the profile keeps the installed model.'),
          ),
        ]
      : testDetails(saved);
    show(title(`${remove ? 'Delete' : 'Test'} ${saved.label}?`), ...details, actions(cancel, submit));
    cancel.focus();
  }
  function edit(saved = {}) {
    const name = input('Display name', saved.label, {
      maxLength: 128,
      required: true,
      placeholder: remote ? 'Name this connection' : 'Name this local profile',
    });
    const form = remote
      ? connectionForm(
          saved,
          async () => {
            let models;
            await execute(async () => {
              const result = await request('/action', { agent: kind, action: 'models', id: saved.id, revision: saved.revision });
              message.textContent = '';
              models = result.models;
            });
            return models;
          },
          audio,
        )
      : nativeForm(saved, status.native);
    const editor = el('form', { className: 'catalog', autoComplete: 'off', onsubmit: (event) => event.preventDefault() });
    const save = button(
      'Save profile',
      () => {
        try {
          if (!editor.reportValidity()) return;
          const { profile, secret } = form.read();
          return mutate(saved.id ? 'edit' : 'create', saved, { profile: { ...profile, label: name.value.trim() }, secret });
        } catch (error) {
          message.textContent = error.message;
        }
      },
      'primary',
    );
    const test = button('Test model', () => {
      try {
        const { profile } = form.read();
        const model = status.native.models.find((item) => item.id === profile.model_id);
        confirm({ ...model, model: model.label }, false, {
          options: profile.options,
          back: () => {
            show(editor);
            test.focus();
          },
        });
      } catch (error) {
        message.textContent = error.message;
      }
    });
    editor.append(
      title(saved.id ? 'Edit profile' : audio ? 'Add audio profile' : remote ? 'Add API profile' : 'Add local profile'),
      field(name),
      ...form.content,
      el('div', { className: 'editor-actions' }, [button('Back', list), actions(...(remote ? [] : [test]), save)]),
    );
    show(editor);
    name.focus();
  }
  function list(focusId) {
    let focusTest;
    const add = button('Add profile', () => edit(), 'primary');
    const refreshModels = button('Refresh', () =>
      execute(async () => {
        await request('/action', { agent: kind, action: 'refresh' });
        await refresh();
      }),
    );
    const cards = rows.map((saved) => {
      const controls = [
        button('Edit', () => edit(saved)),
        button('Duplicate', () => mutate('duplicate', saved)),
        button('Delete', () => confirm(saved, true)),
      ];
      if (saved.ready) {
        const test = button('Test', () => confirm(saved, false, { back: () => list(saved.id) }));
        controls.push(test);
        if (saved.id === focusId) focusTest = test;
        if (choose) controls.push(button('Use profile', () => choose(kind, saved.id), 'review'));
      }
      const limits = saved.capabilities;
      if (!saved.revision || (remote && (!limits || !saved.auth)))
        return el('article', {}, [note(saved.error || 'Profile unavailable.', 'error')]);
      return el('article', {}, [
        el('div', {}, [
          el('strong', { textContent: `${saved.label} · ${saved.model}` }),
          ...(remote
            ? [
                note(saved.destination, 'address'),
                note(
                  audio
                    ? `Voice profile · ${saved.language} · ${saved.generation.output_tokens} output tokens · ${limits.max_request_bytes} bytes`
                    : `${limits.context_tokens} context · ${limits.max_output_tokens} output · ${limits.max_request_bytes} bytes · ${limits.vision ? `${limits.max_images} images` : 'Text only'}`,
                ),
                note(
                  priceText(saved.pricing) +
                    ' · ' +
                    (saved.auth.mode === 'none' ? 'No authentication' : saved.auth.configured ? 'Key configured' : 'Key required'),
                ),
              ]
            : []),
          note(saved.error || 'Ready', saved.ready ? '' : 'error'),
        ]),
        actions(...controls),
      ]);
    });
    show(
      actions(add, ...(!remote ? [refreshModels] : [])),
      note(
        audio
          ? 'Only the selected audio service receives approved clips. Writing models receive the notes and reviewed text. Even local writers can use a remote audio service.'
          : remote
            ? 'Configure an OpenAI-compatible Chat Completions endpoint. Nothing is sent until you fetch models, approve a test or approve generation.'
            : status.native?.reason ||
              `${status.native?.models?.length ?? 0} installed models. Save a profile to use a model in either Workbench.`,
      ),
      ...cards,
    );
    focusTest?.closest?.('article')?.after(message);
    focusTest?.focus();
  }
  list();
  return { panel, cancelTest };
}
