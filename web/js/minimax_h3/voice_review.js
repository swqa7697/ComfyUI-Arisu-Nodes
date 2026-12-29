// Only the review dialog handles analysis results. No sample, draft or upload choice enters a widget.
import { el } from '../common/dom.js';
import { workbenchRequest } from './agent_settings.js';
import { saveVoiceNote } from './voice_profile.js';

export const VOICE_STYLE = `
.delivery [hidden]{display:none!important}
.delivery .voice-list,.delivery .voice-card,.delivery .note-editor{display:grid;grid-template-columns:minmax(0,1fr);gap:8px;min-width:0}
.delivery .voice-list{padding:0;border:0;margin:0}
.delivery .voice-card{border:1px solid var(--border-color,#555);border-inline-start:3px solid var(--arisu-audio);border-radius:5px;padding:10px 12px;overflow-wrap:anywhere}
.delivery .voice-card input[type=checkbox]{width:17px;height:17px;min-height:0;flex:none;accent-color:var(--arisu-accent)}
.delivery .voice-card label:has(input[type=checkbox]){min-height:28px;cursor:pointer}
.delivery .voice-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(180px,100%),1fr));gap:6px 10px}
.delivery .voice-fields label{display:grid;gap:3px;width:100%;min-width:0}
.delivery .voice-fields input,.delivery .note-editor textarea{width:100%;min-width:0}
.delivery .note-editor textarea{line-height:1.5;resize:vertical}
.delivery .voice-card button{justify-self:start}
.delivery .delivery-choices{display:flex;flex-wrap:wrap;gap:4px 10px}
.delivery .delivery-choices label{margin:0}
.delivery .voice-preview{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--comfy-input-bg,#222);padding:8px 10px;border-radius:4px}
.delivery .voice-card:has(.note-editor:not([hidden])) .save-note{display:none}
.delivery .voice-list.dirty :is(.voice-view,.save-note,.note-editor){display:none}
.delivery .voice-card p{white-space:pre-wrap}
.delivery .review-error{max-height:14dvh;overflow:auto}
@media(pointer:coarse){.delivery .voice-card label:has(input[type=checkbox]){min-height:44px}}
`;

const reasons = {
  no_speech: 'No clear speech.',
  multiple_speakers: 'Several voices overlap.',
  masked: 'Noise obscures the voice.',
  insufficient_evidence: 'Too little speech to describe this voice.',
};
const text = (tag, textContent, className = '') => el(tag, { textContent, className });
const title = (key) => key[0].toUpperCase() + key.slice(1);
const time = (value) => Number(value.toFixed(4));
export const audioCost = (amount, currency) =>
  amount == null ? 'Cost unknown' : `Est. ${currency} ${Number(Number(amount).toPrecision(6))}`;
function source(item) {
  return el('div', { className: 'voice-card', role: 'group', ariaLabel: item.name || item.id }, [
    text('strong', [item.name, item.id].filter(Boolean).join(' · ')),
    text('p', `${time(item.start)}–${time(item.end)} s · ${time(item.seconds)} s${item.cached ? ' · Cached in this session' : ''}`),
    text('p', item.note || 'No speaker note. The writer needs a note or direction to identify the character.'),
  ]);
}

function check(name, checked, change) {
  const input = el('input', { type: 'checkbox', checked, ariaLabel: name });
  input.onchange = () => change(input.checked);
  return el('label', {}, [input, text('span', name)]);
}

export function uploadReview(review, retry, approve) {
  const selected = new Map();
  const estimate = el('strong', { role: 'status' });
  function update() {
    const clips = [...new Map([...selected.values()].map((item) => [item.group, item])).values()];
    const seconds = clips.reduce((total, row) => total + row.seconds, 0);
    const bytes = clips.reduce((total, row) => total + row.bytes, 0);
    const amount = clips.some((row) => row.amount == null) ? null : clips.reduce((total, row) => total + Number(row.amount), 0);
    const count = clips.length;
    approve.textContent = count ? (retry ? 'Approve audio retry' : 'Approve upload') : 'Continue without upload';
    approve.disabled = retry && count > review.remaining_retries;
    estimate.textContent = count
      ? `${count} audio call${count > 1 ? 's' : ''} · ${time(seconds)} s · ${bytes.toLocaleString()} bytes · ${audioCost(amount, clips[0].currency)}`
      : 'No uploads selected';
  }
  const rows = review.audio.map((item) => {
    const card = source(item);
    if (item.error) card.append(text('p', item.error, 'warning'));
    if (retry ? item.retryable : item.status === 'pending') {
      card.append(
        check(`Upload ${item.name || item.id}`, false, (on) => {
          if (on) selected.set(item.id, item);
          else selected.delete(item.id);
          update();
        }),
        text('p', `${item.bytes.toLocaleString()} bytes · ${audioCost(item.amount, item.currency)}`),
      );
    } else if (item.cached || item.status === 'ok' || item.status === 'unusable') {
      card.append(text('p', 'Already analyzed. Review the result in the next step.'));
    } else card.append(text('p', 'Notes only'));
    return card;
  });
  update();
  const element = el('fieldset', { className: 'voice-list' }, [
    text(
      'p',
      'Only checked clips go to this service, one request per unique selection. Unchecked clips keep their notes. This does not mute audio in Hybrid.',
    ),
    text('p', `Review writing separately · ${review.writing_model} · ${review.writing_destination}`),
    ...rows,
    ...(retry ? [text('p', `Choose up to ${review.remaining_retries} retries.`, 'warning')] : []),
  ]);
  return { element, estimate, ids: () => [...selected.keys()] };
}

export function voicePreview(item) {
  const preview = [`${item.id} · ${item.note || 'No note'}`];
  if (item.analysis) {
    for (const [key, value] of Object.entries(item.analysis.voice_profile)) preview.push(`${title(key)} · ${value}`);
    for (const [key, value] of Object.entries(item.analysis.observed_delivery ?? {})) preview.push(`Delivery · ${key} · ${value}`);
  } else preview.push(item.reason || 'Notes only');
  return text('p', preview.join('\n'), 'voice-preview');
}

function saveEditor(item, run, revision, valid, busy) {
  const open = el('button', { className: 'save-note', textContent: 'Save as voice note' });
  const input = el('textarea', { ariaLabel: 'Merged voice note', rows: 3, value: item.suggested_note });
  const confirm = el('button', { textContent: 'Confirm save' });
  const error = el('p', { role: 'alert', className: 'warning' });
  const close = el('button', { textContent: 'Cancel save' });
  const editor = el('div', { className: 'note-editor', hidden: true }, [
    text(
      'p',
      'Review the merged note. Anyone with the workflow can read it. Future writing providers, including CLI providers, receive it. This job keeps the original note.',
    ),
    input,
    error,
    el('div', { className: 'delivery-choices' }, [close, confirm]),
  ]);
  open.onclick = () => {
    editor.hidden = false;
    input.focus();
  };
  close.onclick = () => {
    editor.hidden = true;
    open.focus();
  };
  confirm.onclick = async () => {
    if (!valid() || busy() || editor.hidden || run.voiceEdits.dirty) return;
    const value = input.value;
    if (!value.trim() || [...value].length > 4096 || /[\r\n]/.test(value)) {
      error.textContent = 'Use a single line of 1–4,096 characters. Shorten the note before saving.';
      return;
    }
    busy(true);
    try {
      const result = await workbenchRequest(`/jobs/${run.job}/check-audio`, { revision, id: item.id }, run.authorization);
      if (!valid()) return;
      if (!result.accepted) throw new Error('Cannot verify the source. Copy the text instead.');
      saveVoiceNote(run, item, value);
      editor.hidden = true;
      open.textContent = 'Voice note saved';
      open.disabled = true;
    } catch (failure) {
      error.textContent = failure.message;
      input.select?.();
    } finally {
      busy(false);
    }
  };
  return [open, editor];
}

export function voiceReview(run, review, valid, approve, refresh) {
  const usable = review.audio.filter((row) => row.status === 'ok');
  run.voiceEdits ??= {
    edits: usable.map(({ id, selected, voice_profile, delivery_keys }) => ({
      id,
      selected,
      voice_profile: { ...voice_profile },
      delivery_keys: [...delivery_keys],
    })),
    dirty: false,
  };
  const draft = run.voiceEdits;
  const update = el('button', { textContent: 'Update preview', className: 'primary' });
  const element = el('fieldset', { className: 'voice-list' }, [
    text('h3', 'Voice references'),
    text(
      'p',
      !review.audio.length
        ? 'No eligible standalone audio. This request uses notes only.'
        : 'Check the speaker and edit or clear any uncertain traits. Keep one primary sample if voices conflict. Clearing every trait uses only the note.',
    ),
  ]);
  function busy(value) {
    if (value === undefined) return element.disabled;
    element.disabled = value;
    approve.disabled = value || draft.dirty;
    update.disabled = value;
    update.hidden = !draft.dirty;
    element.className = draft.dirty ? 'voice-list dirty' : 'voice-list';
  }
  function changed() {
    draft.dirty = true;
    busy(false);
  }
  update.onclick = async () => {
    if (!valid() || busy() || !draft.dirty) return;
    busy(true);
    try {
      await refresh(draft.edits);
    } finally {
      busy(false);
    }
  };
  for (const item of review.audio) {
    const card = source(item);
    element.append(card);
    if (item.status !== 'ok') {
      const reason = reasons[item.reason];
      card.append(
        text('p', reason ? `${reason} Try a shorter selection or another clip. Using notes only.` : item.error || 'Notes only', 'warning'),
      );
      continue;
    }
    const edit = draft.edits.find((row) => row.id === item.id);
    const fields = el('div', { className: 'voice-fields' });
    for (const [key, phrase] of Object.entries(edit.voice_profile)) {
      const input = el('input', { ariaLabel: title(key), value: phrase ?? '', placeholder: 'Unspecified', maxLength: 120 });
      input.oninput = () => {
        edit.voice_profile[key] = input.value.trim() || null;
        changed();
      };
      fields.append(el('label', {}, [text('span', title(key)), input]));
    }
    const options = el('div', { className: 'delivery-choices' });
    for (const [key, value] of Object.entries(item.observed_delivery)) {
      if (!value) continue;
      options.append(
        check(`${title(key)} · ${value}`, edit.delivery_keys.includes(key), (on) => {
          edit.delivery_keys = on ? [...edit.delivery_keys, key] : edit.delivery_keys.filter((entry) => entry !== key);
          changed();
        }),
      );
    }
    const traits = el('fieldset', { className: 'voice-list', disabled: !edit.selected }, [fields]);
    if (options.children.length) {
      const delivery = el('fieldset', { className: 'voice-list', disabled: !edit.delivery_keys.length }, [options]);
      traits.append(
        check('Use sample delivery', !delivery.disabled, (on) => {
          delivery.disabled = !on;
          if (!on) {
            edit.delivery_keys = [];
            for (const choice of options.children) choice.children[0].checked = false;
          }
          changed();
        }),
        delivery,
      );
    }
    card.append(
      check('Use voice profile', edit.selected, (on) => {
        edit.selected = on;
        traits.disabled = !on;
        changed();
      }),
      traits,
      el('div', { className: 'voice-view' }, [text('strong', 'Writing preview'), voicePreview(item)]),
    );
    if (item.suggested_note) card.append(...saveEditor(item, run, review.revision, valid, busy));
  }
  busy(false);
  return { element, update };
}
