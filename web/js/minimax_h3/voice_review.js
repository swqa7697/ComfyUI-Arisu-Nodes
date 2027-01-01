// Only an explicit save copies reviewed analysis into the workflow.
import { el } from '../common/dom.js';
import { workbenchRequest } from './agent_settings.js';
import { saveReviewedVoice, voiceLabel, voiceSummary } from './voice_profile.js';

export const VOICE_STYLE = `
.delivery [hidden]{display:none!important}
.delivery .voice-list,.delivery .voice-card{display:grid;grid-template-columns:minmax(0,1fr);gap:8px;min-width:0}
.delivery .voice-list{padding:0;border:0;margin:0}
.delivery .voice-card{border:1px solid var(--border-color,#555);border-inline-start:3px solid var(--arisu-audio);border-radius:5px;padding:10px 12px;overflow-wrap:anywhere}
.delivery .voice-card input[type=checkbox]{width:17px;height:17px;min-height:0;flex:none;accent-color:var(--arisu-accent)}
.delivery .voice-card label:has(input[type=checkbox]){min-height:28px;cursor:pointer}
.delivery .voice-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(160px,100%),1fr));gap:6px 10px}
.delivery .voice-fields.speaking-style{grid-template-columns:repeat(auto-fit,minmax(min(200px,100%),1fr))}
.delivery .voice-fields strong{grid-column:1/-1}
.delivery .voice-fields label{display:grid;gap:3px;width:100%;min-width:0}
.delivery .voice-fields input{width:100%;min-width:0}
.delivery .voice-card button{justify-self:start}
.delivery .delivery-choices{display:flex;flex-wrap:wrap;gap:4px 10px}
.delivery .delivery-choices label{margin:0}
.delivery .save-actions p{margin-top:5px;color:var(--descrip-text,#bbb);font-size:12px}
.delivery .voice-card .warning:empty{display:none}
.delivery .voice-preview{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--comfy-input-bg,#222);padding:8px 10px;border-radius:4px}
.delivery .voice-list.dirty :is(.voice-view,.save-actions){display:none}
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
const time = (value) => Number(value.toFixed(4));
export const audioCost = (amount, currency) =>
  amount == null ? 'Cost unknown' : `Est. ${currency} ${Number(Number(amount).toPrecision(6))}`;
function source(item) {
  return el('div', { className: 'voice-card', role: 'group', ariaLabel: item.name || item.id }, [
    text('strong', [item.group && `Clip ${item.group}`, item.name, item.id].filter(Boolean).join(' · ')),
    text(
      'p',
      `${time(item.start)}–${time(item.end)} s · ${time(item.seconds)} s${item.saved ? ' · From saved analysis' : item.cached ? ' · Cached in this session' : ''}`,
    ),
    text('p', item.note || 'No speaker note. The writer needs a note or direction to identify the character.'),
  ]);
}

function check(name, checked, change) {
  const input = el('input', { type: 'checkbox', checked, ariaLabel: name });
  input.onchange = () => change(input.checked);
  return el('label', {}, [input, text('span', name)]);
}

export function uploadReview(run, review, retry, approve) {
  const eligible = (item) => (retry ? item.retryable : item.status === 'pending');
  // Initialize once per review. References to the same selection share one retry.
  if (!run.selectedUploads) {
    run.selectedUploads = new Map();
    const groups = new Set();
    for (const item of review.audio) {
      if (!eligible(item)) continue;
      if (retry && groups.size >= review.remaining_retries && !groups.has(item.group)) continue;
      groups.add(item.group);
      run.selectedUploads.set(item.id, item);
    }
  }
  const selected = run.selectedUploads;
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
    if (eligible(item)) {
      card.append(
        check(`Upload ${item.name || item.id}`, selected.has(item.id), (on) => {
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
      'Only checked clips go to this service, one request per unique selection. Unchecked clips keep their notes and matching saved results. Hybrid audio is unchanged.',
    ),
    ...rows,
    ...(retry ? [text('p', `Up to ${review.remaining_retries} retries remain for this analysis.`, 'warning')] : []),
  ]);
  return { element, estimate, ids: () => [...selected.keys()] };
}

export function voicePreview(item) {
  const preview = [`${item.id} · ${item.note || 'No note'}`];
  if (item.analysis) preview.push(...voiceSummary(item.analysis));
  else preview.push(item.reason || 'Notes only');
  return text('p', preview.join('\n'), 'voice-preview');
}

function saveAnalysis(item, run, revision, valid, busy) {
  const save = el('button', { textContent: 'Save analysis result' });
  const error = el('p', { role: 'alert', className: 'warning' });
  save.onclick = async () => {
    if (!valid() || busy() || run.voiceEdits.dirty) return;
    error.textContent = '';
    busy(true);
    try {
      const check = await workbenchRequest(`/jobs/${run.job}/check-audio`, { revision, id: item.id }, run.authorization);
      if (!valid()) return;
      if (!check.accepted) throw new Error('Cannot verify the source. Start a new review.');
      // Different clip selections on the same Director asset have distinct job IDs.
      saveReviewedVoice(run, { ...item, id: item.original_id ?? item.id }, check.result);
      save.textContent = 'Analysis saved';
      save.disabled = true;
    } catch (failure) {
      error.textContent = failure.message;
    } finally {
      busy(false);
    }
  };
  return el('div', { className: 'save-actions' }, [
    save,
    text(
      'p',
      'Saves voice, style and all sample delivery observations separately from your note. Anyone with the workflow can read them. Choose delivery details when writing.',
    ),
    error,
  ]);
}

function traitFields(name, values, changed, className = 'voice-fields') {
  const fields = el('div', { className, role: 'group', ariaLabel: name }, [text('strong', name)]);
  for (const [key, phrase] of Object.entries(values)) {
    const caption = voiceLabel(key);
    const input = el('input', { ariaLabel: caption, value: phrase ?? '', placeholder: 'Unspecified', maxLength: 120 });
    input.oninput = () => {
      values[key] = input.value.trim() || null;
      changed();
    };
    fields.append(el('label', {}, [text('span', caption), input]));
  }
  return fields;
}

export function voiceReview(run, review, valid, approve, refresh) {
  const standalone = review.stage === 'audio_result';
  const usable = review.audio.filter((row) => row.status === 'ok');
  run.voiceEdits ??= {
    edits: usable.map(({ id, selected, voice_profile, speaking_style, delivery_keys }) => ({
      id,
      selected,
      voice_profile: { ...voice_profile },
      speaking_style: { ...speaking_style },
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
        : 'Check the speaker and clear uncertain traits. An accent alone does not establish a dialect.' +
            (standalone ? '' : ' Clear both groups to use the note alone.'),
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
    const traits = el('fieldset', { className: 'voice-list', disabled: !edit.selected }, [
      traitFields('Voice qualities', edit.voice_profile, changed),
      traitFields('Speaking style', edit.speaking_style, changed, 'voice-fields speaking-style'),
    ]);
    if (standalone) {
      card.append(traits);
      const [delivery] = voiceSummary({ observed_delivery: item.observed_delivery });
      if (delivery) card.append(text('p', delivery, 'voice-preview'));
      if (item.analysis) card.append(saveAnalysis(item, run, review.revision, valid, busy));
      continue;
    }
    const options = el('div', { className: 'delivery-choices' });
    for (const [key, value] of Object.entries(item.observed_delivery)) {
      if (!value) continue;
      options.append(
        check(`${voiceLabel(key)} · ${value}`, edit.delivery_keys.includes(key), (on) => {
          edit.delivery_keys = on ? [...edit.delivery_keys, key] : edit.delivery_keys.filter((entry) => entry !== key);
          changed();
        }),
      );
    }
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
    if (item.analysis) card.append(saveAnalysis(item, run, review.revision, valid, busy));
  }
  busy(false);
  return { element, update };
}
